# -*- coding: utf-8 -*-
"""
Группы клиентов и PDF из списка WO — в настоящем браузере.

Серверную часть закрывает tests/test_customer_groups.py; здесь то, что делает
только JS страницы:

- фильтр «Groups» (public.js): Apply / Clear переносят галочки в скрытые поля
  и отправляют форму — список подменяется без перезагрузки страницы, живой
  поиск поверх фильтра продолжает работать;
- окно Customer Groups (customers.js): добавить, отказ на дубль, переименовать,
  удалить с подтверждением, после закрытия страница перечитывается;
- кнопка PDF в строке списка (work_orders.js): файл сохраняется, страница WO и
  вкладка с PDF не открываются; отказ сервера показывается сообщением.

CDN в тестах закрыт (как в test_soft_navigation_js): без Bootstrap и
SweetAlert сообщения приложения идут через alert / confirm — их тест и
ловит; события модального окна (show.bs.modal / hidden.bs.modal), которые
обычно шлёт Bootstrap, тест отправляет сам.

Нужен Playwright с Chromium; без них тесты пропускаются.
"""
from __future__ import annotations

import threading

import pytest

from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD
from tests.test_customer_groups import (  # noqa: F401 — фикстуры данных
    PREFIX,
    clean,
    grouped,
    grouped_wos,
    mongo,
)

sync_api = pytest.importorskip("playwright.sync_api")

_ROWS_JS = """
() => Array.from(document.querySelectorAll('.app-main-col table tbody tr'))
  .map(function (tr) { return tr.textContent; })
"""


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
def page(browser, live_server):
    context = browser.new_context(viewport={"width": 1366, "height": 850}, accept_downloads=True)
    context.route(
        "**/*",
        lambda route: route.continue_() if route.request.url.startswith(live_server) else route.abort(),
    )
    pg = context.new_page()
    pg.base = live_server
    pg.js_errors = []
    pg.dialogs = []
    pg.on("pageerror", lambda exc: pg.js_errors.append(str(exc)))

    def on_dialog(dialog):
        pg.dialogs.append(dialog.message)
        dialog.accept()

    pg.on("dialog", on_dialog)

    pg.goto(live_server + "/")
    pg.fill("#login_email", OWNER_EMAIL)
    pg.fill("#login_password", OWNER_PASSWORD)
    pg.click("#loginForm button[type=submit]")
    pg.wait_for_selector(".app-sidebar-link")
    yield pg
    context.close()


def _customer_names(pg):
    """Клиенты модуля, которые сейчас в таблице."""
    names = set()
    for text in pg.evaluate(_ROWS_JS):
        for name in ("Alpha", "Bravo", "Charlie", "Delta", "Echo"):
            if PREFIX + name in text:
                names.add(name)
    return names


def _tick(pg, value, checked=True):
    pg.evaluate(
        """([value, checked]) => {
          var box = document.querySelector('.app-main-col [data-group-filter] [data-group-option][value="' + value + '"]');
          box.checked = checked;
        }""",
        [value, checked],
    )


def _dom_click(pg, selector):
    """Клик самим элементом: без Bootstrap-стилей меню не «раскрыто», а
    обработчики страницы всё равно обязаны сработать."""
    pg.evaluate("(sel) => document.querySelector(sel).click()", selector)


def _wait_dialog(pg, text):
    """Ждём сообщение приложения (alert / confirm), в котором есть text."""
    for _ in range(50):
        if any(text.lower() in message.lower() for message in pg.dialogs):
            return
        pg.wait_for_timeout(100)
    raise AssertionError("no message with %r; shown: %r" % (text, pg.dialogs))


def _query(pg):
    """Поиск и фильтр групп в адресе страницы (status — свой фильтр формы,
    он в адресе всегда)."""
    params = pg.evaluate("() => Object.fromEntries(new URLSearchParams(window.location.search))")
    return {k: v for k, v in params.items() if k in ("q", "groups", "groups_mode") and v != ""}


def _wait_names(pg, expected):
    pg.wait_for_function(
        """([prefix, expected]) => {
          var rows = Array.from(document.querySelectorAll('.app-main-col table tbody tr'))
            .map(function (tr) { return tr.textContent; });
          var seen = ['Alpha', 'Bravo', 'Charlie', 'Delta', 'Echo'].filter(function (n) {
            return rows.some(function (t) { return t.indexOf(prefix + n) !== -1; });
          });
          return seen.sort().join(',') === expected.slice().sort().join(',');
        }""",
        arg=[PREFIX, sorted(expected)],
    )


# ───────────────────────── фильтр «Groups» ─────────────────────────


def test_group_filter_applies_without_reloading_the_page(page, grouped):
    fleet = str(grouped["fleet"]["_id"])
    page.goto(page.base + "/customers")
    page.wait_for_selector(".app-main-col [data-group-filter]")
    page.evaluate("() => { window.__sameDocument = true; }")
    assert _customer_names(page) == {"Alpha", "Bravo", "Charlie", "Delta", "Echo"}
    assert page.inner_text(".app-main-col .group-filter-toggle").strip() == "Groups"

    # показать только Fleet
    _tick(page, fleet)
    _dom_click(page, ".app-main-col [data-group-apply]")
    _wait_names(page, {"Alpha", "Bravo"})
    assert _query(page) == {"groups": fleet, "groups_mode": "only"}
    assert page.inner_text(".app-main-col .group-filter-toggle").strip() == "Groups: Fleet"
    assert "is-active" in page.get_attribute(".app-main-col .group-filter-toggle", "class")
    assert page.evaluate("() => window.__sameDocument") is True, "the filter reloaded the whole page"

    # живой поиск работает поверх фильтра и не теряет его
    page.fill('.app-main-col form[method="get"] input[name="q"]', "bravo")
    _wait_names(page, {"Bravo"})
    assert _query(page) == {"q": "bravo", "groups": fleet, "groups_mode": "only"}
    page.fill('.app-main-col form[method="get"] input[name="q"]', "")
    _wait_names(page, {"Alpha", "Bravo"})

    # скрыть Fleet и клиентов без группы
    # режим «все, кроме отмеченных» — кнопка, видная сразу (не скрытый селект)
    assert page.inner_text(".app-main-col [data-group-mode-hint]").strip() == \
        "Only customers of the ticked groups are shown."
    _dom_click(page, '.app-main-col [data-group-mode-option="exclude"]')
    assert page.inner_text(".app-main-col [data-group-mode-hint]").strip() == \
        "Everyone is shown except the ticked groups."
    assert "active" in page.get_attribute('.app-main-col [data-group-mode-option="exclude"]', "class")
    assert "active" not in page.get_attribute('.app-main-col [data-group-mode-option="only"]', "class")
    assert _query(page) == {"groups": fleet, "groups_mode": "only"}, "the mode button must not submit by itself"
    _tick(page, "none")
    _dom_click(page, ".app-main-col [data-group-apply]")
    _wait_names(page, {"Charlie"})
    assert _query(page) == {"groups": fleet + ",none", "groups_mode": "exclude"}
    assert page.inner_text(".app-main-col .group-filter-toggle").strip() == "Groups: all but Fleet, No group"

    # Clear снимает фильтр и убирает его из адреса
    _dom_click(page, ".app-main-col [data-group-clear]")
    _wait_names(page, {"Alpha", "Bravo", "Charlie", "Delta", "Echo"})
    assert _query(page) == {}
    assert page.inner_text(".app-main-col .group-filter-toggle").strip() == "Groups"
    assert page.evaluate("() => window.__sameDocument") is True
    assert page.js_errors == []


def test_group_filter_on_the_work_orders_list(page, grouped_wos):
    fleet = str(grouped_wos["fleet"]["_id"])
    page.goto(page.base + "/work_orders")
    page.wait_for_selector("#content-work-orders [data-group-filter]")

    def numbers():
        return {
            int(n) for n in page.evaluate(
                "() => Array.from(document.querySelectorAll('#content-work-orders table tbody .badge.text-bg-secondary'))"
                ".map(function (b) { return b.textContent.trim(); })")
            if n.isdigit() and 910000 < int(n) < 910100
        }

    assert numbers() == {910001, 910002, 910003, 910004}

    page.evaluate(
        """(value) => {
          var root = document.querySelector('#content-work-orders [data-group-filter]');
          root.querySelector('[data-group-mode-option="exclude"]').click();
          root.querySelector('[data-group-option][value="' + value + '"]').checked = true;
          root.querySelector('[data-group-apply]').click();
        }""",
        fleet,
    )
    page.wait_for_function("() => new URLSearchParams(window.location.search).get('groups_mode') === 'exclude'")
    page.wait_for_selector("#content-work-orders .group-filter-toggle.is-active")
    assert numbers() == {910003, 910004}
    assert page.inner_text("#content-work-orders .group-filter-toggle").strip() == "Groups: all but Fleet"
    assert page.js_errors == []


# ───────────────────────── окно Customer Groups ─────────────────────────


def _open_groups_window(pg):
    pg.evaluate(
        "() => document.getElementById('customerGroupsModal')"
        ".dispatchEvent(new Event('show.bs.modal', { bubbles: true }))")
    pg.wait_for_selector("#customerGroupsBody tr", state="attached")


def _group_rows(pg):
    return pg.evaluate(
        """() => Array.from(document.querySelectorAll('#customerGroupsBody tr')).map(function (tr) {
          return [tr.getAttribute('data-group-name'), Number(tr.getAttribute('data-group-customers'))];
        })""")


def test_groups_window_adds_renames_and_deletes(page, grouped):
    db = grouped["db"]
    page.goto(page.base + "/customers")
    page.wait_for_selector("#customerGroupsModal", state="attached")
    _open_groups_window(page)
    assert _group_rows(page) == [["Dealers", 1], ["Fleet", 2]]

    # добавить
    page.evaluate("() => { document.getElementById('customerGroupAddInput').value = '  Brokers '; }")
    _dom_click(page, "#customerGroupAddBtn")
    page.wait_for_selector('#customerGroupsBody tr[data-group-name="Brokers"]', state="attached")
    _wait_dialog(page, 'Group "Brokers" added.')
    assert db.customer_groups.count_documents({"name": "Brokers"}) == 1

    # дубль без учёта регистра — отказ с понятным текстом, второй группы нет
    page.evaluate("() => { document.getElementById('customerGroupAddInput').value = 'fleet'; }")
    _dom_click(page, "#customerGroupAddBtn")
    _wait_dialog(page, 'Group "Fleet" already exists.')
    assert db.customer_groups.count_documents({"name_key": "fleet"}) == 1

    # переименовать
    _dom_click(page, '#customerGroupsBody tr[data-group-name="Dealers"] .js-group-rename')
    page.evaluate(
        "() => { document.querySelector('#customerGroupsBody .js-group-rename-input').value = 'Resellers'; }")
    _dom_click(page, "#customerGroupsBody .js-group-rename-save")
    page.wait_for_selector('#customerGroupsBody tr[data-group-name="Resellers"]', state="attached")
    assert db.customer_groups.find_one({"_id": grouped["dealers"]["_id"]})["name"] == "Resellers"
    assert db.customers.find_one({"_id": grouped["customers"]["Charlie"]["_id"]})["group_id"] == grouped["dealers"]["_id"]

    # удалить: подтверждение говорит, сколько клиентов останется без группы
    _dom_click(page, '#customerGroupsBody tr[data-group-name="Fleet"] .js-group-delete')
    page.wait_for_selector('#customerGroupsBody tr[data-group-name="Fleet"]', state="detached")
    _wait_dialog(page, "2 customers stay in the list, just without a group.")
    assert db.customer_groups.count_documents({"_id": grouped["fleet"]["_id"]}) == 0
    for name in ("Alpha", "Bravo"):
        assert db.customers.find_one({"_id": grouped["customers"][name]["_id"]})["group_id"] is None

    # после закрытия окна страница перечитывается: бейджи и фильтр уже новые
    with page.expect_navigation():
        page.evaluate(
            "() => document.getElementById('customerGroupsModal')"
            ".dispatchEvent(new Event('hidden.bs.modal', { bubbles: true }))")
    page.wait_for_selector(".app-main-col [data-group-filter]")
    rows = page.evaluate(_ROWS_JS)
    charlie = next(t for t in rows if PREFIX + "Charlie" in t)
    alpha = next(t for t in rows if PREFIX + "Alpha" in t)
    assert "Resellers" in charlie and "Fleet" not in alpha
    assert page.js_errors == []


def test_new_group_field_shows_only_for_new_group(page, grouped):
    page.goto(page.base + "/customers")
    page.wait_for_selector("#customerCreateGroup", state="attached")

    def hidden():
        return page.evaluate(
            "() => document.querySelector('#addCustomerModal [data-customer-group-new], "
            "form [data-customer-group-new]').classList.contains('d-none')")

    assert hidden() is True
    page.select_option("#customerCreateGroup", "__new__", force=True)
    assert hidden() is False
    page.select_option("#customerCreateGroup", str(grouped["fleet"]["_id"]), force=True)
    assert hidden() is True
    assert page.js_errors == []


# ───────────────────────── PDF из списка ─────────────────────────


def test_list_pdf_button_saves_the_file_and_stays_on_the_list(page, grouped_wos, tmp_path):
    db = grouped_wos["db"]
    page.goto(page.base + "/work_orders")
    alpha = grouped_wos["wos"]["alpha"]
    selector = '#content-work-orders a.js-download-wo-pdf[href*="%s"]' % alpha["_id"]
    page.wait_for_selector(selector, state="attached")

    with page.expect_download() as info:
        _dom_click(page, selector)
    download = info.value
    assert download.suggested_filename == "WorkOrder-910001.pdf"
    target = tmp_path / download.suggested_filename
    download.save_as(str(target))
    assert target.read_bytes()[:5] == b"%PDF-"
    assert page.url.split("?")[0] == page.base + "/work_orders", "the list was left"
    assert len(page.context.pages) == 1, "a PDF tab was opened"

    # смета — с вкладки Estimates, тем же способом
    _dom_click(page, "#tab-estimates")
    estimate = grouped_wos["wos"]["alpha_estimate"]
    est_selector = 'a.js-download-wo-pdf[href*="%s"]' % estimate["_id"]
    page.wait_for_selector(est_selector, state="attached")
    with page.expect_download() as info:
        _dom_click(page, est_selector)
    assert info.value.suggested_filename == "Estimate-910005.pdf"

    # WO удалили, пока список был открыт: сообщение, а не чужая страница
    charlie = grouped_wos["wos"]["charlie"]
    db.work_order_payments.delete_many({"work_order_id": charlie["_id"]})
    db.work_orders.delete_one({"_id": charlie["_id"]})
    page.dialogs.clear()
    _dom_click(page, '#content-work-orders a.js-download-wo-pdf[href*="%s"]' % charlie["_id"])
    _wait_dialog(page, "not found")
    assert page.url.split("?")[0] == page.base + "/work_orders"
    assert page.js_errors == []
