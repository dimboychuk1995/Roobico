# -*- coding: utf-8 -*-
"""
Диалог Annual Inspection (static/js/annual_inspection.js) — в настоящем браузере.

Серверную часть закрывает tests/test_annual_inspections.py; здесь то, что
делает только JS диалога:

- номер юнита подставляется из карточки юнита, правится и уходит в запись;
- правка сохранённой инспекции: диалог заполняется записью (поля, дата,
  отметки чеклиста с датой ремонта), сохранение меняет ту же запись, а не
  создаёт новую;
- новая инспекция после правки старой начинается с сегодняшней даты и
  текущего инспектора, а не со значений той записи;
- диалог работает после живого поиска на странице: поиск подменяет
  .app-main-col вместе с модалкой, а скрипт выполняется один раз — раньше он
  держал ссылку на прежнюю модалку, и Create Inspection молчала.

CDN в тестах закрыт (как в test_soft_navigation_js): Bootstrap, SweetAlert и
flatpickr не загружаются, окно не «показывается» — тест кликает и заполняет
элементы напрямую. Нужен Playwright с Chromium; без них тесты пропускаются.
"""
from __future__ import annotations

import threading
from datetime import datetime

import pytest
from bson import ObjectId

from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD
from tests.test_annual_inspections import avi_unit, mongo  # noqa: F401 — фикстуры данных

sync_api = pytest.importorskip("playwright.sync_api")

_API = "/work_orders/api/annual_inspections"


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
    pg.on("pageerror", lambda exc: pg.js_errors.append(str(exc)))
    pg.on("dialog", lambda dialog: dialog.accept())

    pg.goto(live_server + "/")
    pg.fill("#login_email", OWNER_EMAIL)
    pg.fill("#login_password", OWNER_PASSWORD)
    pg.click("#loginForm button[type=submit]")
    pg.wait_for_selector(".app-sidebar-link")
    yield pg
    context.close()


@pytest.fixture()
def saved_inspection(avi_unit):
    """Инспекция юнита, сохранённая «в прошлом» другим инспектором."""
    unit = avi_unit["unit"]
    doc = {
        "_id": ObjectId(),
        "shop_id": unit["shop_id"],
        "unit_id": unit["_id"],
        "customer_id": unit["customer_id"],
        "work_order_id": None,
        "report_number": "RPT-0042",
        "inspection_date": datetime(2026, 3, 1, 6, 0, 0),
        "motor_carrier_operator": "AVIR Fleet LLC",
        "address": "12 Depot Rd",
        "city_state_zip": "Joliet, IL 60431",
        "inspector_name": "Old Inspector",
        "inspector_qualified": False,
        "vehicle_id_type": "vin",
        "vin": unit["vin"],
        "inspection_agency": "Old Agency",
        "vehicle_type": "semi_trailer",
        "components": {
            "1a": {"status": "ok"},
            "7c": {"status": "repair", "repaired_date": "2026-03-02"},
            "12": {"status": "na"},
        },
        "created_at": datetime(2026, 3, 1, 15, 30, 0),
        "created_by": None,
    }
    avi_unit["shop_db"].annual_inspections.insert_one(doc)
    return doc  # удаляет avi_unit: delete_many по unit_id


def _dom_click(pg, selector):
    pg.evaluate("(sel) => document.querySelector(sel).click()", selector)


def _set(pg, selector, value):
    """Ввод в поле так, как его видит страница: значение + input и change."""
    pg.evaluate(
        """([sel, value]) => {
          var el = document.querySelector(sel);
          el.value = value;
          el.dispatchEvent(new Event('input', { bubbles: true }));
          el.dispatchEvent(new Event('change', { bubbles: true }));
        }""",
        [selector, value],
    )


def _pick(pg, key, status):
    """Отметка пункта чеклиста: OK / NR / NA."""
    pg.evaluate(
        """([key, status]) => {
          var radio = document.querySelector('.avi-item[data-avi-key="' + key + '"] .avi-status[value="' + status + '"]');
          radio.checked = true;
          radio.dispatchEvent(new Event('change', { bubbles: true }));
        }""",
        [key, status],
    )


def _mark(pg, key):
    return pg.evaluate(
        """(key) => {
          var checked = document.querySelector('.avi-item[data-avi-key="' + key + '"] .avi-status:checked');
          return checked ? checked.value : '';
        }""",
        key,
    )


def _value(pg, selector):
    return pg.evaluate("(sel) => document.querySelector(sel).value", selector)


def _text(pg, selector):
    return pg.evaluate("(sel) => document.querySelector(sel).textContent.trim()", selector)


def _save(pg, path_suffix):
    """Жмём кнопку диалога и ждём ответ сервера на create / update."""
    with pg.expect_response(lambda r: r.url.split("?")[0].endswith(path_suffix), timeout=8000) as info:
        _dom_click(pg, "#aviSaveBtn")
    data = info.value.json()
    assert data["ok"] is True, data
    return data


def test_unit_number_comes_from_the_unit_and_is_saved_as_typed(page, avi_unit):
    unit = avi_unit["unit"]
    page.goto("%s/customers/%s/units/%s" % (page.base, unit["customer_id"], unit["_id"]))
    page.wait_for_selector("[data-avi-open]", state="attached")

    _dom_click(page, "[data-avi-open]")
    assert _value(page, "#aviUnitNumberInput") == "AVIR-1"
    assert _value(page, "#aviVinInput") == unit["vin"]
    assert _text(page, "#aviModalTitle") == "Annual Vehicle Inspection"
    assert _text(page, "#aviSaveBtn") == "Create Inspection"

    _set(page, "#aviUnitNumberInput", "FLEET-77")
    _set(page, "#aviVehicleTypeSelect", "semi_truck")
    data = _save(page, _API + "/create")

    doc = avi_unit["shop_db"].annual_inspections.find_one({"_id": ObjectId(data["id"])})
    assert doc["fleet_unit_number"] == "FLEET-77"
    assert doc["unit_id"] == unit["_id"]
    # Номер в карточке юнита инспекция не трогает
    assert avi_unit["shop_db"].units.find_one({"_id": unit["_id"]})["unit_number"] == "AVIR-1"
    assert page.js_errors == []


def test_edit_fills_the_dialog_and_saves_the_same_record(page, avi_unit, saved_inspection):
    shop_db = avi_unit["shop_db"]
    inspection_id = str(saved_inspection["_id"])
    page.goto(page.base + "/perks/annual-inspection")
    page.wait_for_selector('[data-avi-edit="%s"]' % inspection_id, state="attached")

    with page.expect_response(lambda r: r.url.endswith(_API + "/" + inspection_id)):
        _dom_click(page, '[data-avi-edit="%s"]' % inspection_id)
    page.wait_for_function("document.getElementById('aviReportNumberInput').value === 'RPT-0042'")

    assert _text(page, "#aviModalTitle") == "Edit Annual Vehicle Inspection"
    assert _text(page, "#aviSaveBtn") == "Save Changes"
    assert _value(page, "#aviDateInput") == "2026-03-01"
    # Своего номера у записи нет — в поле номер из карточки юнита (он же в PDF)
    assert _value(page, "#aviUnitNumberInput") == "AVIR-1"
    assert _value(page, "#aviCarrierInput") == "AVIR Fleet LLC"
    assert _value(page, "#aviAddressInput") == "12 Depot Rd"
    assert _value(page, "#aviCityStateZipInput") == "Joliet, IL 60431"
    assert _value(page, "#aviInspectorInput") == "Old Inspector"
    assert _value(page, "#aviAgencyInput") == "Old Agency"
    assert _value(page, "#aviVehicleTypeSelect") == "semi_trailer"
    assert page.evaluate("document.getElementById('aviQualifiedCheck').checked") is False
    # Чеклист — как сохранён, без пресета типа: неотмеченное остаётся пустым
    assert _mark(page, "1a") == "ok"
    assert _mark(page, "7c") == "repair"
    assert _mark(page, "12") == "na"
    assert _mark(page, "1b") == ""
    assert _value(page, '.avi-item[data-avi-key="7c"] .avi-rdate') == "2026-03-02"

    _set(page, "#aviUnitNumberInput", "T-204")
    _set(page, "#aviInspectorInput", "New Inspector")
    _pick(page, "1a", "na")
    data = _save(page, _API + "/" + inspection_id + "/update")
    assert data["id"] == inspection_id

    doc = shop_db.annual_inspections.find_one({"_id": saved_inspection["_id"]})
    assert doc["fleet_unit_number"] == "T-204"
    assert doc["inspector_name"] == "New Inspector"
    assert doc["report_number"] == "RPT-0042"
    assert doc["components"]["1a"] == {"status": "na"}
    assert doc["components"]["7c"] == {"status": "repair", "repaired_date": "2026-03-02"}
    assert "1b" not in doc["components"]
    assert doc["created_at"] == saved_inspection["created_at"]
    # Правка не создаёт вторую запись
    assert shop_db.annual_inspections.count_documents({"unit_id": avi_unit["unit"]["_id"]}) == 1
    assert page.js_errors == []


def test_new_inspection_after_an_edit_starts_from_today_and_the_current_user(page, avi_unit, saved_inspection):
    unit = avi_unit["unit"]
    inspection_id = str(saved_inspection["_id"])
    page.goto("%s/customers/%s/units/%s" % (page.base, unit["customer_id"], unit["_id"]))
    page.wait_for_selector('[data-avi-edit="%s"]' % inspection_id, state="attached")

    today = _value(page, "#aviDateInput")
    inspector = _value(page, "#aviInspectorInput")
    agency = _value(page, "#aviAgencyInput")
    assert today != "2026-03-01" and inspector != "Old Inspector"

    _dom_click(page, '[data-avi-edit="%s"]' % inspection_id)
    page.wait_for_function("document.getElementById('aviReportNumberInput').value === 'RPT-0042'")
    assert _value(page, "#aviInspectorInput") == "Old Inspector"

    _dom_click(page, "[data-avi-open]")
    assert _text(page, "#aviModalTitle") == "Annual Vehicle Inspection"
    assert _text(page, "#aviSaveBtn") == "Create Inspection"
    assert _value(page, "#aviDateInput") == today
    assert _value(page, "#aviInspectorInput") == inspector
    assert _value(page, "#aviAgencyInput") == agency
    assert _value(page, "#aviReportNumberInput") == ""
    assert _value(page, "#aviCityStateZipInput") == ""
    assert _value(page, "#aviVehicleTypeSelect") == ""
    assert page.evaluate("document.getElementById('aviQualifiedCheck').checked") is True
    assert _mark(page, "7c") == "ok" and _mark(page, "12") == "ok" and _mark(page, "1b") == "ok"
    # Дата ремонта от правленой записи не переезжает в новую инспекцию
    assert _value(page, '.avi-item[data-avi-key="7c"] .avi-rdate') == today

    # ...и сохраняется она новой записью, а не поверх правленой
    _set(page, "#aviVehicleTypeSelect", "semi_truck")
    data = _save(page, _API + "/create")
    assert data["id"] != inspection_id
    untouched = avi_unit["shop_db"].annual_inspections.find_one({"_id": saved_inspection["_id"]})
    assert untouched["inspector_name"] == "Old Inspector"
    assert page.js_errors == []


def test_dialog_works_after_a_live_search_replaced_the_page(page, avi_unit):
    unit = avi_unit["unit"]
    page.goto("%s/customers/%s?tab=units" % (page.base, unit["customer_id"]))
    page.wait_for_selector("[data-avi-open]", state="attached")
    page.evaluate("document.getElementById('annualInspectionModal').__before = true")

    page.click('.app-main-col form[method="get"] input[name="q"]')
    page.keyboard.type("AVIR")
    # Поиск подменил контент: модалка в DOM уже другая
    page.wait_for_function(
        "(function () { var m = document.getElementById('annualInspectionModal'); return !!m && !m.__before; })()",
        timeout=8000,
    )

    _dom_click(page, "[data-avi-open]")
    assert _value(page, "#aviVinInput") == unit["vin"]
    assert _value(page, "#aviUnitNumberInput") == "AVIR-1"

    _set(page, "#aviVehicleTypeSelect", "semi_truck")
    # Пресет типа применился к новой модалке (1g у тягача — OK, у чистого листа тоже;
    # 6a у тягача — NA)
    assert _mark(page, "6a") == "na"
    data = _save(page, _API + "/create")

    doc = avi_unit["shop_db"].annual_inspections.find_one({"_id": ObjectId(data["id"])})
    assert doc["vin"] == unit["vin"]
    assert doc["components"]["6a"] == {"status": "na"}
    assert page.js_errors == []
