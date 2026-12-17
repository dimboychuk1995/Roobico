# -*- coding: utf-8 -*-
"""
Клиентский портал в настоящем браузере (static/js/customer_portal.js).

Серверную часть закрывает tests/test_customer_portal_search.py; здесь —
поведение страницы:

- поиск ищет в открытой вкладке по мере набора, запрос сохраняется при
  переходе между вкладками, «Clear search» его снимает;
- ответ на устаревший запрос не подменяет более новый результат;
- «Show more» догружает тот же найденный список;
- Unit # клиент правит на месте: карандаш → поле → Enter / Save; клик по
  карандашу не включает фильтр по юниту; отказ сервера показан сообщением.

CDN закрыт (как в test_soft_navigation_js): без Bootstrap вкладки тест
переключает сам (класс active + событие shown.bs.tab), а сообщения
приложения приходят через alert.

Нужен Playwright с Chromium; без них тесты пропускаются.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from bson import ObjectId

from tests.test_customer_portal_search import VIN_B, portal  # noqa: F401 — фикстура данных
from tests.test_soft_navigation_js import _HOLD_JS

pytest.importorskip("playwright.sync_api")

from tests.test_customer_groups_js import browser, live_server  # noqa: E402,F401 — фикстуры браузера

WO_ROWS = "#tab-pane-work-orders [data-portal-rows] tr"


@pytest.fixture()
def page(browser, live_server, portal):  # noqa: F811
    context = browser.new_context(viewport={"width": 1366, "height": 850})
    context.add_init_script(_HOLD_JS)
    context.route(
        "**/*",
        lambda route: route.continue_() if route.request.url.startswith(live_server) else route.abort(),
    )
    pg = context.new_page()
    pg.base = live_server
    pg.js_errors = []
    pg.dialogs = []
    pg.tab_requests = []
    pg.on("pageerror", lambda exc: pg.js_errors.append(str(exc)))
    pg.on("request", lambda r: pg.tab_requests.append(r.url) if "/tab/" in r.url else None)

    def on_dialog(dialog):
        pg.dialogs.append(dialog.message)
        dialog.accept()

    pg.on("dialog", on_dialog)
    pg.goto(live_server + "/portal/" + portal["token"])
    pg.wait_for_selector(WO_ROWS)
    yield pg
    context.close()


def _wo_numbers(pg):
    return set(pg.evaluate(
        "() => Array.from(document.querySelectorAll('#tab-pane-work-orders [data-portal-rows] strong'))"
        ".map(function (s) { return s.textContent.trim(); })"))


def _wait_wo_numbers(pg, expected):
    pg.wait_for_function(
        """(expected) => {
          var pane = document.querySelector('#tab-pane-work-orders');
          if (pane.classList.contains('portal-pane-busy')) return false;
          var seen = Array.from(pane.querySelectorAll('[data-portal-rows] strong'))
            .map(function (s) { return s.textContent.trim(); }).sort().join(',');
          return seen === expected.slice().sort().join(',');
        }""",
        arg=sorted(expected),
    )


def _show_tab(pg, name):
    """То, что делает Bootstrap по клику на вкладку."""
    pg.evaluate(
        """(name) => {
          document.querySelectorAll('#portalTabsContent .tab-pane').forEach(function (p) {
            p.classList.remove('active', 'show');
          });
          document.querySelector('#tab-pane-' + name).classList.add('active', 'show');
          document.querySelector('#tab-btn-' + name)
            .dispatchEvent(new Event('shown.bs.tab', { bubbles: true }));
        }""",
        name,
    )


def _unit_rows(pg):
    return pg.evaluate(
        "() => Array.from(document.querySelectorAll('#tab-pane-units .portal-unit-row'))"
        ".map(function (r) { return r.getAttribute('data-unit-id'); })")


def _wait_dialog(pg, text):
    for _ in range(50):
        if any(text.lower() in message.lower() for message in pg.dialogs):
            return
        pg.wait_for_timeout(100)
    raise AssertionError("no message with %r; shown: %r" % (text, pg.dialogs))


# ───────────────────────── поиск ─────────────────────────


def test_search_filters_the_open_tab_and_follows_to_the_next_one(page, portal):
    assert _wo_numbers(page) == {"#8301", "#8302", "#8303"}
    assert page.get_attribute("#portalSearch", "placeholder").startswith("Search work orders")
    assert "d-none" in page.get_attribute("#portalSearchClear", "class")

    page.fill("#portalSearch", "brake")
    _wait_wo_numbers(page, {"#8301"})
    assert any("q=brake" in url for url in page.tab_requests)
    assert "d-none" not in page.get_attribute("#portalSearchClear", "class")

    # юнит без знаков в номере — тоже находится
    page.fill("#portalSearch", "t105")
    _wait_wo_numbers(page, {"#8301"})
    page.fill("#portalSearch", "volvo")
    _wait_wo_numbers(page, {"#8302"})

    # вкладка Vehicles: тот же запрос, своя подсказка в поле
    _show_tab(page, "units")
    page.wait_for_selector("#tab-pane-units .portal-unit-row")
    assert page.get_attribute("#portalSearch", "placeholder").startswith("Search vehicles")
    assert _unit_rows(page) == [str(portal["unit_b"]["_id"])]

    # ничего не нашлось — сообщение и «Clear search» прямо в списке
    page.fill("#portalSearch", "brake")
    page.wait_for_selector("#tab-pane-units .portal-clear-search-btn")
    assert "No vehicles match “brake”." in page.inner_text("#tab-pane-units")
    page.click("#tab-pane-units .portal-clear-search-btn")
    page.wait_for_function("() => document.querySelectorAll('#tab-pane-units .portal-unit-row').length === 3")
    assert page.input_value("#portalSearch") == ""

    # назад в Work Orders: список перечитан уже без поиска
    _show_tab(page, "work-orders")
    _wait_wo_numbers(page, {"#8301", "#8302", "#8303"})
    assert page.js_errors == []


def test_late_answer_of_an_older_search_is_dropped(page, portal):
    page.evaluate("() => { window.__holdMatch = function (url) { return url.indexOf('/tab/work-orders') !== -1; }; }")

    page.fill("#portalSearch", "oil")
    page.press("#portalSearch", "Enter")
    page.wait_for_function("() => window.__held.length === 1")
    page.fill("#portalSearch", "brake")
    page.press("#portalSearch", "Enter")
    page.wait_for_function("() => window.__held.length === 2")

    # новый ответ («brake») приходит первым, старый («oil») — после него
    page.evaluate("() => { window.__held[1].release(); }")
    _wait_wo_numbers(page, {"#8301"})
    page.evaluate("() => { window.__holdMatch = null; window.__held[0].release(); }")
    page.wait_for_timeout(400)
    assert _wo_numbers(page) == {"#8301"}, "an older search overwrote the newer result"
    assert page.input_value("#portalSearch") == "brake"
    assert page.js_errors == []


def test_show_more_loads_the_next_page_of_the_same_search(page, portal, seed):
    now = datetime.now(timezone.utc)
    portal["db"].work_orders.insert_many([{
        "_id": ObjectId(), "shop_id": seed["shop_a"]["_id"], "customer_id": portal["fleet"]["_id"],
        "unit_id": portal["unit_a"]["_id"], "is_active": True, "status": "open", "wo_number": 8500 + i,
        "labors": [{"labor": {"description": "Pagetest inspection"}, "parts": []}],
        "totals": {"grand_total": 10.0}, "work_order_date": datetime(2026, 5, 1), "created_at": now,
    } for i in range(35)])

    page.fill("#portalSearch", "pagetest")
    page.wait_for_function("(sel) => document.querySelectorAll(sel).length === 30", arg=WO_ROWS)
    page.click("#tab-pane-work-orders .portal-loadmore-btn")
    page.wait_for_function("(sel) => document.querySelectorAll(sel).length === 35", arg=WO_ROWS)
    assert any("q=pagetest" in url and "offset=30" in url for url in page.tab_requests)
    assert page.locator("#tab-pane-work-orders .portal-loadmore-btn").count() == 0
    assert page.js_errors == []


# ───────────────────────── Unit # ─────────────────────────


def test_customer_sets_a_unit_number_in_place(page, portal):
    db = portal["db"]
    unit_b = str(portal["unit_b"]["_id"])
    row = '#tab-pane-units .portal-unit-row[data-unit-id="%s"]' % unit_b

    _show_tab(page, "units")
    page.wait_for_selector(row)
    assert page.inner_text(row + " .portal-unit-number-text").strip() == "—"
    requests_before = len(page.tab_requests)

    page.click(row + " .portal-unit-number-edit")
    page.wait_for_selector(row + " .portal-unit-number-form input")
    page.fill(row + " .portal-unit-number-form input", "209-B")
    page.press(row + " .portal-unit-number-form input", "Enter")

    page.wait_for_function(
        "(sel) => document.querySelector(sel + ' .portal-unit-number-text').textContent.trim() === '209-B'", arg=row)
    _wait_dialog(page, "Unit number saved.")
    assert page.locator(row + " .portal-unit-number-form").count() == 0
    assert page.get_attribute(row, "data-unit-label").startswith("209-B") and VIN_B in page.get_attribute(row, "data-unit-label")
    assert "d-none" in page.get_attribute(row + " .portal-unit-number-add", "class")
    assert db.units.find_one({"_id": portal["unit_b"]["_id"]})["unit_number"] == "209-B"
    # карандаш, поле и Enter — не клик по строке: фильтр по юниту не включился
    assert not any("unit_id=" in url for url in page.tab_requests[requests_before:])

    # новый номер сразу ищется
    page.fill("#portalSearch", "209b")
    page.wait_for_function("() => document.querySelectorAll('#tab-pane-units .portal-unit-row').length === 1")
    assert _unit_rows(page) == [unit_b]
    assert page.js_errors == []


def test_unit_number_edit_can_be_cancelled_and_shows_a_refusal(page, portal):
    db = portal["db"]
    unit_a = '#tab-pane-units .portal-unit-row[data-unit-id="%s"]' % portal["unit_a"]["_id"]
    unit_c = '#tab-pane-units .portal-unit-row[data-unit-id="%s"]' % portal["unit_c"]["_id"]

    _show_tab(page, "units")
    page.wait_for_selector(unit_a)

    # Esc и Cancel возвращают номер как был
    page.click(unit_a + " .portal-unit-number-edit")
    assert page.input_value(unit_a + " .portal-unit-number-form input") == "T-105"
    page.fill(unit_a + " .portal-unit-number-form input", "CHANGED")
    page.press(unit_a + " .portal-unit-number-form input", "Escape")
    assert page.locator(unit_a + " .portal-unit-number-form").count() == 0
    assert page.inner_text(unit_a + " .portal-unit-number-text").strip() == "T-105"
    page.click(unit_a + " .portal-unit-number-edit")
    page.click(unit_a + " .portal-unit-number-cancel")
    assert page.locator(unit_a + " .portal-unit-number-form").count() == 0
    assert db.units.find_one({"_id": portal["unit_a"]["_id"]})["unit_number"] == "T-105"

    # юнит без VIN нельзя оставить без номера: сообщение, поле остаётся открытым
    page.click(unit_c + " .portal-unit-number-edit")
    page.fill(unit_c + " .portal-unit-number-form input", "")
    page.click(unit_c + " .portal-unit-number-save")
    _wait_dialog(page, "This vehicle has no VIN, so it needs a unit number.")
    assert page.locator(unit_c + " .portal-unit-number-form").count() == 1
    assert db.units.find_one({"_id": portal["unit_c"]["_id"]})["unit_number"] == "TR-9"
    assert page.js_errors == []
