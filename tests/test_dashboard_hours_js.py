# -*- coding: utf-8 -*-
"""
Дашборд, таблица под графиком часов (static/js/dashboard/dashboard.js) — в
настоящем браузере: доли смены по каждому механику.

Сами числа считает сервер (tests/test_dashboard_hours.py); здесь то, что
делает только JS страницы:

- при подключённом uAttend у таблицы две колонки долей — «Actual ÷ uAttend»
  и «Invoiced ÷ uAttend», значения в том же виде, что в итогах над таблицей;
- строка без часов uAttend показывает прочерк, а не 0%;
- сортировка по колонке долей — по числу («100.5%» как текст встал бы перед
  «69.8%»), прочерки — внизу в обе стороны;
- выбранная сортировка переживает перерисовку строк (смена периода, повторная
  загрузка блока) и следующий заход на страницу; клик по заголовку сортирует
  ровно один раз, сколько бы раз строки ни перерисовывались;
- без uAttend колонок долей нет.

Ответ блока mechanic-hours подменяется в браузере (page.route): сценарий не
зависит от данных базы и от интеграции. CDN закрыт, как в остальных
браузерных тестах. Нужен Playwright с Chromium; без них тесты пропускаются.
"""
from __future__ import annotations

import json
import threading

import pytest
from pymongo import MongoClient

from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, TEST_MASTER, TEST_MONGO_URI

sync_api = pytest.importorskip("playwright.sync_api")

_ROWS = [
    {"name": "Arsen", "actual": 146.98, "invoiced": 132.77, "uattend": 163.0,
     "utilization_percent": 90.17, "invoiced_vs_uattend_percent": 81.45},
    {"name": "Ivan", "actual": 167.16, "invoiced": 144.49, "uattend": 166.33,
     "utilization_percent": 100.5, "invoiced_vs_uattend_percent": 86.87},
    {"name": "Yurii", "actual": 15.4, "invoiced": 113.12, "uattend": 162.07,
     "utilization_percent": 9.5, "invoiced_vs_uattend_percent": 69.8},
    {"name": "Clock Only", "actual": None, "invoiced": None, "uattend": 40.0,
     "utilization_percent": 0.0, "invoiced_vs_uattend_percent": 0.0},
    {"name": "Unassigned labor", "actual": None, "invoiced": 7.61, "uattend": None,
     "utilization_percent": None, "invoiced_vs_uattend_percent": None},
]


def _payload(connected):
    rows = [dict(row) for row in _ROWS]
    if not connected:
        for row in rows:
            row["uattend"] = None
            row["utilization_percent"] = None
            row["invoiced_vs_uattend_percent"] = None
    return {
        "ok": True,
        "data": {
            "mechanic_hours_rows": [],
            "hours_chart": {
                "bucket": "day",
                "labels": ["2026-12-01", "2026-12-02"],
                "actual": [150.0, 179.54],
                "invoiced": [200.0, 197.99],
                "uattend": [300.0, 231.4] if connected else None,
                "uattend_connected": connected,
                "uattend_error": None,
                "window_note": "",
                "summary": {
                    "actual_total": 329.54,
                    "invoiced_total": 397.99,
                    "uattend_total": 531.4 if connected else None,
                    "efficiency_percent": 120.77,
                    "utilization_percent": 62.01 if connected else None,
                    "invoiced_vs_uattend_percent": 74.89 if connected else None,
                },
                "rows": rows,
            },
        },
    }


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


@pytest.fixture(autouse=True)
def _no_saved_table_prefs(seed):
    """Клик по заголовку запоминается за пользователем (flex tables) и на
    следующем заходе применяется сам — между тестами настройки чистим."""
    client = MongoClient(TEST_MONGO_URI, serverSelectionTimeoutMS=3000)
    client[TEST_MASTER].user_table_prefs.delete_many({})
    yield
    client[TEST_MASTER].user_table_prefs.delete_many({})
    client.close()


@pytest.fixture()
def open_dashboard(browser, live_server):
    """Открывает дашборд с подменённым ответом блока часов."""
    contexts = []

    def opener(connected):
        context = browser.new_context(viewport={"width": 1366, "height": 850})
        contexts.append(context)

        def handle(route):
            url = route.request.url
            if "/dashboard/api/metrics/mechanic-hours" in url:
                route.fulfill(status=200, content_type="application/json", body=json.dumps(_payload(connected)))
            elif url.startswith(live_server):
                route.continue_()
            else:
                route.abort()

        context.route("**/*", handle)
        pg = context.new_page()
        pg.js_errors = []
        pg.on("pageerror", lambda exc: pg.js_errors.append(str(exc)))
        pg.goto(live_server + "/")
        pg.fill("#login_email", OWNER_EMAIL)
        pg.fill("#login_password", OWNER_PASSWORD)
        pg.click("#loginForm button[type=submit]")
        pg.wait_for_selector(".app-sidebar-link")
        pg.goto(live_server + "/dashboard")
        pg.wait_for_function("document.querySelectorAll('#dashHoursRowsBody tr').length === %d" % len(_ROWS))
        return pg

    yield opener
    for context in contexts:
        context.close()


_TABLE_JS = """
() => {
  var table = document.querySelector('#dashHoursRowsWrap table');
  var visible = function (el) { return getComputedStyle(el).display !== 'none'; };
  return {
    headers: Array.from(table.tHead.rows[0].cells).filter(visible)
      .map(function (th) { return th.childNodes[0].textContent.trim(); }),
    rows: Array.from(table.tBodies[0].rows).map(function (tr) {
      return Array.from(tr.cells).filter(visible).map(function (td) { return td.textContent.trim(); });
    }),
  };
}
"""


def _sort_by(pg, header):
    pg.evaluate(
        """(header) => {
          var ths = Array.from(document.querySelectorAll('#dashHoursRowsWrap table thead th'));
          ths.filter(function (th) { return th.childNodes[0].textContent.trim() === header; })[0].click();
        }""",
        header,
    )


def test_each_mechanic_gets_the_two_shift_shares(open_dashboard):
    page = open_dashboard(True)
    table = page.evaluate(_TABLE_JS)

    assert table["headers"] == ["Mechanic", "Actual h", "Invoiced h", "uAttend h", "Actual ÷ uAttend", "Invoiced ÷ uAttend"]
    rows = {row[0]: row[1:] for row in table["rows"]}
    assert rows["Arsen"] == ["146.98", "132.77", "163.00", "90.2%", "81.5%"]
    assert rows["Ivan"] == ["167.16", "144.49", "166.33", "100.5%", "86.9%"]
    # Был на смене, но ни таймеров, ни проданных часов — честный ноль
    assert rows["Clock Only"] == ["—", "—", "40.00", "0.0%", "0.0%"]
    # Часов uAttend у строки нет — доли считать не от чего
    assert rows["Unassigned labor"] == ["—", "7.61", "—", "—", "—"]

    # Итоги над таблицей остались общими
    totals = page.inner_text("#dashHoursTotalsBox")
    assert "Actual ÷ uAttend: 62.0%" in totals
    assert "Invoiced ÷ uAttend: 74.9%" in totals
    assert page.js_errors == []


def _names(pg):
    return [row[0] for row in pg.evaluate(_TABLE_JS)["rows"]]


def _header_state(pg, header):
    return pg.evaluate(
        """(header) => {
          var th = Array.from(document.querySelectorAll('#dashHoursRowsWrap table thead th'))
            .filter(function (el) { return el.childNodes[0].textContent.trim() === header; })[0];
          return { dir: th.getAttribute('data-sort-dir'), arrows: th.querySelectorAll('.sort-indicator').length,
                   arrow: th.querySelector('.sort-indicator').textContent.trim() };
        }""",
        header,
    )


def _redraw(pg):
    """Блок часов загружается заново, как при смене периода: строки таблицы
    приходят новые и в порядке сервера."""
    pg.evaluate(
        """() => {
          document.querySelectorAll('#dashHoursRowsBody tr').forEach(function (tr) { tr.setAttribute('data-old', '1'); });
          window.roobicoInitDashboardMetrics();
        }"""
    )
    pg.wait_for_function(
        "!document.querySelector('#dashHoursRowsBody tr[data-old]')"
        " && document.querySelectorAll('#dashHoursRowsBody tr').length === %d" % len(_ROWS)
    )


def test_share_columns_sort_by_number(open_dashboard):
    page = open_dashboard(True)

    _sort_by(page, "Actual ÷ uAttend")
    assert _names(page) == ["Clock Only", "Yurii", "Arsen", "Ivan", "Unassigned labor"]

    _sort_by(page, "Invoiced ÷ uAttend")
    assert _names(page) == ["Clock Only", "Yurii", "Arsen", "Ivan", "Unassigned labor"]
    _sort_by(page, "Invoiced ÷ uAttend")   # второй клик — по убыванию
    # строке без часов uAttend сравнивать нечем — она внизу и при «от большего»
    assert _names(page) == ["Ivan", "Arsen", "Yurii", "Clock Only", "Unassigned labor"]
    assert page.js_errors == []


def test_hours_columns_keep_dashes_at_the_bottom_too(open_dashboard):
    page = open_dashboard(True)

    _sort_by(page, "Actual h")
    assert _names(page) == ["Yurii", "Arsen", "Ivan", "Clock Only", "Unassigned labor"]
    _sort_by(page, "Actual h")
    assert _names(page) == ["Ivan", "Arsen", "Yurii", "Clock Only", "Unassigned labor"]
    _sort_by(page, "uAttend h")
    _sort_by(page, "uAttend h")
    assert _names(page) == ["Ivan", "Arsen", "Yurii", "Clock Only", "Unassigned labor"]
    assert page.js_errors == []


def test_sort_survives_redraws_and_a_click_sorts_once(open_dashboard):
    """TableSort.refresh зовут после каждой перерисовки строк. Раньше каждый
    вызов вешал на заголовок ещё один обработчик: при чётном их числе клик
    сортировал по возрастанию и тут же обратно, а строки после перерисовки
    вставали в порядке сервера при стрелке «отсортировано»."""
    page = open_dashboard(True)
    ascending = ["Yurii", "Arsen", "Ivan", "Clock Only", "Unassigned labor"]
    descending = ["Ivan", "Arsen", "Yurii", "Clock Only", "Unassigned labor"]
    assert _header_state(page, "Actual h") == {"dir": None, "arrows": 1, "arrow": ""}

    _sort_by(page, "Actual h")
    assert _names(page) == ascending
    for _ in range(2):
        _redraw(page)
        assert _names(page) == ascending
        assert _header_state(page, "Actual h") == {"dir": "asc", "arrows": 1, "arrow": "▲"}

    _sort_by(page, "Actual h")
    assert _names(page) == descending
    _redraw(page)
    assert _names(page) == descending
    assert _header_state(page, "Actual h") == {"dir": "desc", "arrows": 1, "arrow": "▼"}

    # после трёх перерисовок клик по-прежнему переключает ровно один раз
    _sort_by(page, "Actual h")
    assert _names(page) == ascending
    _sort_by(page, "Mechanic")
    assert _names(page) == ["Arsen", "Clock Only", "Ivan", "Unassigned labor", "Yurii"]
    assert _header_state(page, "Actual h") == {"dir": None, "arrows": 1, "arrow": ""}
    assert page.js_errors == []


def test_chosen_sort_is_back_on_the_next_visit(open_dashboard, live_server):
    """Сортировку запоминает flex tables и на следующем заходе «нажимает»
    заголовок сам — в тот момент строк ещё нет, они приходят позже."""
    page = open_dashboard(True)
    with page.expect_response(lambda r: "/api/table-prefs" in r.url and r.status == 200):
        _sort_by(page, "Actual ÷ uAttend")
        _sort_by(page, "Actual ÷ uAttend")
    assert _names(page) == ["Ivan", "Arsen", "Yurii", "Clock Only", "Unassigned labor"]

    page.goto(live_server + "/dashboard")
    page.wait_for_function("document.querySelectorAll('#dashHoursRowsBody tr').length === %d" % len(_ROWS))
    assert _names(page) == ["Ivan", "Arsen", "Yurii", "Clock Only", "Unassigned labor"]
    assert _header_state(page, "Actual ÷ uAttend") == {"dir": "desc", "arrows": 1, "arrow": "▼"}
    assert page.js_errors == []


def test_no_share_columns_without_uattend(open_dashboard):
    page = open_dashboard(False)
    table = page.evaluate(_TABLE_JS)

    assert table["headers"] == ["Mechanic", "Actual h", "Invoiced h"]
    assert all(len(row) == 3 for row in table["rows"]), table["rows"]
    assert "÷ uAttend" not in page.inner_text("#dashHoursTotalsBox")
    assert page.js_errors == []
