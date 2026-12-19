# -*- coding: utf-8 -*-
"""
Мягкая подмена контента (app/static/js/public.js): живой поиск списков и
переходы по сайдбару — по поведению, в настоящем браузере.

Закреплены отказы «ввожу в поиске — ничего не происходит, помогает только
перезагрузка страницы»:

- ответ на предыдущий поиск пришёл, пока человек допечатывал (debounce ещё
  тикал): подпись «что показано» бралась из живого текста поля, допечатанное
  считалось уже найденным, и запрос по нему не уходил;
- смена одного #hash (вкладки) приводила к popstate и повторной загрузке
  всей страницы, а опоздавший ответ навигации затирал результат поиска;
- страница со скриптами в блоке extra_scripts (вне .app-main-col — Education,
  Import/Export) после перехода по сайдбару оставалась без обработчиков;
- привязка форм поиска после перехода читала адрес ПРЕДЫДУЩЕЙ страницы: её
  фильтр дат считался выбранным вручную, и поиск искал только в этом периоде.

И отказ «после деплоя на странице новые колонки, а ячейки пустые»: вкладка,
открытая до обновления, при переходе по сайдбару получала новую разметку под
старые скрипты. Версия статики в ответе другая — переход идёт полной загрузкой.

Ответы сервера придерживаются внутри страницы (обёртка над window.fetch) и
отпускаются тестом в нужный момент, поэтому сценарии не зависят от скорости
машины. Внешние адреса (CDN) блокируются — тест не ходит в интернет. Тесты
пропускаются, если нет Playwright или Chromium.
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone

import pytest
from pymongo import MongoClient

from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, SHOP_A_DB, TEST_MONGO_URI, login

sync_api = pytest.importorskip("playwright.sync_api")

# Ответы, подходящие под window.__holdMatch(url), остаются «в пути», пока тест
# не вызовет window.__releaseAll(). Отмена запроса (AbortController) работает
# как у настоящего fetch.
_HOLD_JS = r"""
(function () {
  var orig = window.fetch;
  window.__held = [];
  window.__holdMatch = null;
  window.fetch = function (input, init) {
    var url = typeof input === "string" ? input : ((input && input.url) || "");
    var p = orig.apply(this, arguments);
    if (!window.__holdMatch || !window.__holdMatch(url)) return p;
    return p.then(function (resp) {
      return new Promise(function (resolve, reject) {
        var entry = { url: url, done: false };
        entry.release = function () { if (!entry.done) { entry.done = true; resolve(resp); } };
        var signal = init && init.signal;
        if (signal) {
          signal.addEventListener("abort", function () {
            entry.done = true;
            reject(new DOMException("Aborted", "AbortError"));
          });
        }
        window.__held.push(entry);
      });
    });
  };
  window.__releaseAll = function () {
    window.__held.forEach(function (e) { e.release(); });
  };
})();
"""

_Q_INPUT = '.app-main-col form[method="get"] input[name="q"]'
_URL_Q = "(new URLSearchParams(window.location.search).get('q') || '')"


@pytest.fixture(scope="module")
def customers(app, seed):
    client = MongoClient(TEST_MONGO_URI, serverSelectionTimeoutMS=3000)
    db = client[SHOP_A_DB]
    now = datetime.now(timezone.utc)
    ids = db.customers.insert_many([
        {
            "shop_id": seed["shop_a"]["_id"], "tenant_id": seed["tenant_a"]["_id"],
            "company_name": name, "is_active": True, "created_at": now, "contacts": [],
        }
        for name in ("SOFTNAV Alpha Freight", "SOFTNAV Beta Hauling", "Unrelated Carrier")
    ]).inserted_ids
    yield ids
    db.customers.delete_many({"_id": {"$in": ids}})
    client.close()


@pytest.fixture(scope="module")
def live_server(app, seed):
    from werkzeug.serving import make_server

    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield "http://127.0.0.1:%d" % server.server_port
    server.shutdown()
    thread.join(timeout=5)


@pytest.fixture(scope="module")
def browser():
    try:
        playwright = sync_api.sync_playwright().start()
    except Exception as exc:  # noqa: BLE001 — нет драйвера: тест пропускаем
        pytest.skip("Playwright is not usable: %s" % exc)
    try:
        chromium = playwright.chromium.launch(headless=True)
    except Exception as exc:  # noqa: BLE001 — Chromium не установлен
        playwright.stop()
        pytest.skip("Chromium is not installed: %s" % exc)
    yield chromium
    chromium.close()
    playwright.stop()


@pytest.fixture()
def page(browser, live_server, customers):
    context = browser.new_context(viewport={"width": 1366, "height": 850})
    context.add_init_script(_HOLD_JS)
    # Только свой сервер: Bootstrap/SweetAlert с CDN для этих сценариев не нужны.
    context.route(
        "**/*",
        lambda route: route.continue_() if route.request.url.startswith(live_server) else route.abort(),
    )
    pg = context.new_page()
    pg.base = live_server
    pg.js_errors = []
    pg.on("pageerror", lambda exc: pg.js_errors.append(str(exc)))

    pg.goto(live_server + "/")
    pg.fill("#login_email", OWNER_EMAIL)
    pg.fill("#login_password", OWNER_PASSWORD)
    pg.click("#loginForm button[type=submit]")
    pg.wait_for_selector(".app-sidebar-link")
    yield pg
    context.close()


def _page_requests(pg, path_prefix):
    """Запросы HTML-страницы (полная загрузка и мягкая подмена) по префиксу."""
    seen = []

    def on_request(request):
        if request.resource_type not in ("document", "fetch", "xhr"):
            return
        path = request.url[len(pg.base):]
        if path.startswith(path_prefix) and "/api/" not in path:
            seen.append((request.resource_type, path))

    pg.on("request", on_request)
    return seen


def _open(pg, path):
    pg.goto(pg.base + path)
    pg.wait_for_selector(".app-main-col")


def _sidebar(pg, href_prefix):
    link = pg.locator('a.app-sidebar-link[href^="%s"]' % href_prefix)
    if link.count() == 0:
        pytest.skip("no sidebar link for %s" % href_prefix)
    return link.first


def test_text_typed_while_a_response_arrives_is_searched(page):
    """Ответ на «SOFT» приходит, пока допечатывают «NAV» — поиск по
    «SOFTNAV» обязан уйти (раньше молча проглатывался)."""
    _open(page, "/customers")
    requests = _page_requests(page, "/customers")
    page.evaluate("window.__holdMatch = function (u) { return /[?&]q=SOFT(&|$)/.test(u); }")

    page.click(_Q_INPUT)
    page.keyboard.type("SOFT")
    page.wait_for_function("window.__held.length === 1")   # ответ на «SOFT» получен, но придержан
    page.keyboard.type("NAV")                              # debounce 250 мс тикает
    page.evaluate("window.__releaseAll()")                 # ...и тут применяется ответ на «SOFT»

    page.wait_for_function(_URL_Q + " === 'SOFTNAV'", timeout=5000)
    page.wait_for_function(
        "document.querySelectorAll('.app-main-col table tbody tr').length === 2", timeout=5000
    )
    assert page.input_value(_Q_INPUT) == "SOFTNAV"
    assert page.evaluate("document.activeElement && document.activeElement.name") == "q"
    assert [path for _kind, path in requests if "q=SOFTNAV" in path], requests
    assert page.js_errors == []


def test_returning_to_the_shown_text_does_not_leave_a_stale_request(page):
    """Допечатали и стёрли обратно к показанному — список и поле совпадают,
    лишний ответ не применяется."""
    _open(page, "/customers?q=SOFTNAV")
    page.evaluate("window.__holdMatch = function (u) { return /[?&]q=SOFTNAVX(&|$)/.test(u); }")

    page.click(_Q_INPUT)
    page.keyboard.press("End")
    page.keyboard.type("X")
    page.wait_for_function("window.__held.length === 1")
    page.keyboard.press("Backspace")
    page.wait_for_timeout(450)                             # debounce отработал
    page.evaluate("window.__releaseAll()")
    page.wait_for_timeout(300)

    assert page.input_value(_Q_INPUT) == "SOFTNAV"
    assert page.evaluate(_URL_Q) == "SOFTNAV"
    assert page.locator(".app-main-col table tbody tr").count() == 2
    assert not page.evaluate("document.body.classList.contains('is-search-loading')")


def test_enter_runs_the_search_again(page):
    """Enter — явная просьба искать: запрос уходит, даже если текст не менялся."""
    _open(page, "/customers?q=SOFTNAV")
    requests = _page_requests(page, "/customers")
    page.click(_Q_INPUT)
    page.keyboard.press("Enter")
    page.wait_for_timeout(600)
    assert [kind for kind, _path in requests] == ["fetch"], requests
    assert page.locator(".app-main-col table tbody tr").count() == 2


def test_hash_only_change_does_not_reload_the_content(page):
    """Смена одного #hash (так вкладки запоминают себя) шлёт popstate —
    страница не должна перезапрашиваться."""
    _open(page, "/customers")
    requests = _page_requests(page, "/customers")
    page.evaluate("window.location.hash = '#some-tab'")
    page.evaluate("window.location.hash = '#other-tab'")
    page.wait_for_timeout(500)
    assert requests == []


def test_late_navigation_response_does_not_overwrite_a_search(page):
    """Кликнули пункт сайдбара, а потом стали искать на текущей странице:
    действует последнее действие, опоздавший ответ навигации не применяется."""
    _open(page, "/customers")
    page.evaluate("window.__holdMatch = function (u) { return /\\/vendors/.test(u); }")

    _sidebar(page, "/vendors").click()
    page.wait_for_function("window.__held.length === 1")   # ответ навигации придержан
    page.click(_Q_INPUT)
    page.keyboard.type("SOFTNAV")
    page.wait_for_function(_URL_Q + " === 'SOFTNAV'", timeout=5000)
    page.evaluate("window.__releaseAll()")
    page.wait_for_timeout(400)

    assert page.evaluate("window.location.pathname") == "/customers"
    assert page.input_value(_Q_INPUT) == "SOFTNAV"
    assert page.locator(".app-main-col table tbody tr").count() == 2


def test_sidebar_click_wins_over_a_pending_search_debounce(page):
    """Напечатали символ и сразу ушли по сайдбару: отложенный поиск старой
    страницы не должен отменить переход."""
    _open(page, "/customers")
    page.click(_Q_INPUT)
    page.keyboard.type("S")
    _sidebar(page, "/vendors").click()
    page.wait_for_function("window.location.pathname.indexOf('/vendors') === 0", timeout=5000)
    page.wait_for_timeout(500)
    assert page.evaluate("window.location.pathname").startswith("/vendors")
    assert page.evaluate(_URL_Q) == ""


def test_date_filter_of_the_previous_page_is_not_inherited(page):
    """После перехода формы поиска привязываются по адресу НОВОЙ страницы:
    фильтр дат предыдущей не считается выбранным вручную."""
    _open(page, "/work_orders?tab=work_orders&date_preset=last_month&date_from=2026-11-01&date_to=2026-11-30")
    _sidebar(page, "/parts").click()
    page.wait_for_function("window.location.pathname.indexOf('/parts') === 0", timeout=5000)
    page.wait_for_selector(_Q_INPUT, state="attached")
    touched = page.evaluate(
        "Array.prototype.map.call(document.querySelectorAll('.app-main-col form[method=\"get\"]'),"
        " function (f) { return !!f._dateUserTouched; })"
    )
    assert touched and not any(touched), touched


def test_page_with_its_own_scripts_is_opened_by_a_full_load(page):
    """Education держит скрипт в extra_scripts: после клика в сайдбаре поиск
    уроков обязан работать (раньше поле молчало до перезагрузки)."""
    _open(page, "/customers")
    requests = _page_requests(page, "/education")
    _sidebar(page, "/education").click()
    page.wait_for_selector("#eduSearch")
    page.wait_for_function("document.readyState === 'complete'")

    page.click("#eduSearch")
    page.keyboard.type("work")
    page.wait_for_function(
        "!document.getElementById('eduSearchResults').classList.contains('d-none')", timeout=3000
    )
    assert ("document", "/education/") in requests, requests

    # Второй раз — сразу обычной загрузкой, без холостого fetch.
    _sidebar(page, "/customers").click()
    page.wait_for_function("window.location.pathname === '/customers'", timeout=5000)
    del requests[:]
    _sidebar(page, "/education").click()
    page.wait_for_selector("#eduSearch")
    page.wait_for_function("document.readyState === 'complete'")
    assert [kind for kind, _path in requests] == ["document"], requests


def test_back_to_a_page_outside_the_sidebar_is_a_full_load(page):
    """«Назад» на страницу вне сайдбара (карточка, настройки) — полная
    загрузка: такие страницы не рассчитаны на мягкую подмену."""
    _open(page, "/settings/users")
    _sidebar(page, "/customers").click()
    page.wait_for_function("window.location.pathname === '/customers'", timeout=5000)
    requests = _page_requests(page, "/settings/users")
    page.go_back()
    page.wait_for_function("window.location.pathname === '/settings/users'", timeout=5000)
    page.wait_for_function("document.readyState === 'complete'")
    assert requests and requests[0][0] == "document", requests


_ASSET_VERSION_JS = """
(function () {
  var script = document.querySelector('script[src*="/js/public.js"]');
  var match = /[?&]v=([^&#]+)/.exec(script.getAttribute('src'));
  return match ? match[1] : '';
})()
"""


def _deploy_new_version(pg):
    """С этого момента сервер «обновлён»: все страницы приходят с другой
    версией статики (?v=...), как после деплоя. Вкладка остаётся прежней."""
    version = pg.evaluate(_ASSET_VERSION_JS)
    assert version

    def handle(route):
        request = route.request
        if not request.url.startswith(pg.base):
            return route.abort()
        path = request.url[len(pg.base):]
        if request.resource_type not in ("document", "fetch", "xhr") or "/static/" in path or "/api/" in path:
            return route.continue_()
        response = route.fetch()
        if "text/html" not in response.headers.get("content-type", ""):
            return route.fulfill(response=response)
        return route.fulfill(response=response, body=response.text().replace("?v=" + version, "?v=newsha1"))

    pg.context.route("**/*", handle)


def _kinds(requests, path):
    return [kind for kind, seen in requests if seen.split("?")[0].rstrip("/") == path]


def test_tab_opened_before_an_update_opens_the_next_page_by_a_full_load(page):
    """Сервер обновили, пока вкладка была открыта: его страницы рассчитаны на
    новые скрипты, а во вкладке работают старые. Клик в сайдбаре обязан
    загрузить страницу целиком — мягкая подмена оставила бы новую разметку
    на старом JS (на дашборде так появились пустые новые колонки)."""
    _open(page, "/customers")
    _deploy_new_version(page)
    page.evaluate("window.__sameTab = 1")
    requests = _page_requests(page, "/vendors")

    _sidebar(page, "/vendors").click()
    page.wait_for_function(
        "window.location.pathname.indexOf('/vendors') === 0 && !window.__sameTab", timeout=8000
    )
    page.wait_for_function("document.readyState === 'complete'")
    assert _kinds(requests, "/vendors") == ["fetch", "document"], requests
    assert page.evaluate(_ASSET_VERSION_JS) == "newsha1"

    # Версии снова совпадают: переходы опять мягкие, и /vendors не «запомнен»
    # как страница, которую можно открыть только целиком.
    page.evaluate("window.__sameTab = 1")
    _sidebar(page, "/customers").click()
    page.wait_for_function("window.location.pathname === '/customers'", timeout=5000)
    del requests[:]
    _sidebar(page, "/vendors").click()
    page.wait_for_function("window.location.pathname.indexOf('/vendors') === 0", timeout=5000)
    page.wait_for_function("!document.body.classList.contains('is-search-loading')")
    assert page.evaluate("window.__sameTab") == 1
    assert _kinds(requests, "/vendors") == ["fetch"], requests
    assert page.js_errors == []


def test_back_in_a_tab_opened_before_an_update_is_a_full_load_too(page):
    _open(page, "/customers")
    _sidebar(page, "/vendors").click()
    page.wait_for_function("window.location.pathname.indexOf('/vendors') === 0", timeout=5000)
    page.wait_for_function("!document.body.classList.contains('is-search-loading')")
    _deploy_new_version(page)
    page.evaluate("window.__sameTab = 1")

    page.go_back()
    page.wait_for_function("window.location.pathname === '/customers' && !window.__sameTab", timeout=8000)
    page.wait_for_function("document.readyState === 'complete'")
    assert page.evaluate(_ASSET_VERSION_JS) == "newsha1"
    assert page.js_errors == []


def test_search_in_a_tab_opened_before_an_update_is_not_interrupted(page):
    """Живой поиск страницу не меняет: перезагрузка посреди набора съела бы
    буквы и фокус. Свежие скрипты придут со следующим переходом."""
    _open(page, "/customers")
    _deploy_new_version(page)
    page.evaluate("window.__sameTab = 1")

    page.click(_Q_INPUT)
    page.keyboard.type("SOFTNAV")
    page.wait_for_function(_URL_Q + " === 'SOFTNAV'", timeout=8000)
    page.wait_for_function("!document.body.classList.contains('is-search-loading')")
    assert page.evaluate("window.__sameTab") == 1
    assert page.evaluate("document.activeElement && document.activeElement.name") == "q"
    assert "SOFTNAV Alpha Freight" in page.inner_text(".app-main-col")
    assert page.js_errors == []


def test_body_flag_marks_pages_with_extra_scripts(client):
    """Флаг, по которому public.js отличает страницы со своими скриптами."""
    assert login(client).status_code == 302
    education = client.get("/education/", follow_redirects=True).get_data(as_text=True)
    assert 'data-page-scripts="1"' in education
    imports = client.get("/import-export/", follow_redirects=True).get_data(as_text=True)
    assert 'data-page-scripts="1"' in imports
    plain = client.get("/customers", follow_redirects=True).get_data(as_text=True)
    assert "data-page-scripts" not in plain
