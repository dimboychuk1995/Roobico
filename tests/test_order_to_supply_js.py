# -*- coding: utf-8 -*-
"""
Кнопка «Add to supply» в веб-диалоге парт-ордера — в настоящем браузере.

Серверную часть закрывает tests/test_parts_order_lines.py; здесь то, что делает
только parts.js: строка заказа, письма или AI-скана уходит в Non inventory
amount как shop supply, итог заказа не меняется, а решённая строка письма после
Save не возвращается.

Нужен Playwright с Chromium; без них тесты пропускаются.
"""
from __future__ import annotations

import json

import pytest

from tests.test_customer_groups_js import _dom_click, browser, live_server, page  # noqa: F401 — фикстуры браузера
from tests.test_parts_order_lines import env, mongo  # noqa: F401 — фикстуры данных

pytest.importorskip("playwright.sync_api")

_FORM_JS = """
() => ({
  parts: Array.from(document.querySelectorAll('#orderItemsBody tr[data-part-id]')).map((tr) => tr.getAttribute('data-part-number')),
  supply: Array.from(document.querySelectorAll('#nonInventoryBody tr'))
    .map((tr) => Array.from(tr.querySelectorAll('select, input')).map((el) => el.value))
    .filter((values) => values.some(Boolean)),
  total: document.getElementById('orderTotalAmount').textContent.trim(),
  error: document.getElementById('orderAlert').textContent.trim(),
})
"""


# Bootstrap (CDN) в тестах закрыт, а parts.js создаёт окна уже при загрузке:
# заглушка ставится до скриптов страницы. show(trigger) шлёт show.bs.modal —
# по нему диалог загружает заказ.
_BOOTSTRAP_STUB = """
(() => {
  function Modal(el) { this.el = el; el.__modal = this; }
  Modal.prototype.show = function (trigger) {
    const event = new Event('show.bs.modal');
    event.relatedTarget = trigger || null;
    this.el.dispatchEvent(event);
  };
  Modal.prototype.hide = function () {};
  Modal.getInstance = (el) => (el && el.__modal) || null;
  Modal.getOrCreateInstance = (el) => el.__modal || new Modal(el);
  window.bootstrap = { Modal };
})();
"""


@pytest.fixture()
def orders_page(page):  # noqa: F811
    page.set_default_timeout(8000)
    page.add_init_script(_BOOTSTRAP_STUB)

    def _open(order_id=None):
        page.goto(page.base + "/parts/?tab=orders" + (f"&open_order={order_id}" if order_id else ""))
        if order_id:
            page.wait_for_selector("#orderItemsBody tr[data-part-id]", state="attached")
        return page
    return _open


def test_order_part_goes_to_supply_and_total_stays(orders_page, env):  # noqa: F811
    oid = env["make"](1001, confirmed=True)
    pg = orders_page(oid)
    before = pg.evaluate(_FORM_JS)
    assert before["parts"] == ["DRUM-1"] and before["supply"] == []

    _dom_click(pg, "#orderItemsBody .item-to-supply-btn")
    after = pg.evaluate(_FORM_JS)
    assert after["parts"] == []
    assert after["supply"] == [["shop_supply", "DRUM-1 — Brake drum", after["total"].strip("$")]]
    assert after["total"] == before["total"]
    assert pg.js_errors == []


def test_received_order_has_no_supply_button(orders_page, env):  # noqa: F811
    pg = orders_page(env["make"](1002, confirmed=True, status="received"))
    assert pg.locator("#orderItemsBody .item-to-supply-btn").count() == 0


def test_email_line_in_supply_does_not_come_back_after_save(orders_page, env):  # noqa: F811
    oid = env["make"](1003, confirmed=False)
    pg = orders_page(oid)
    pg.wait_for_selector("#emailOrderReviewLines .scan-to-supply-btn", state="attached")
    _dom_click(pg, "#emailOrderReviewLines .scan-to-supply-btn")
    assert pg.evaluate(_FORM_JS)["supply"] == [["shop_supply", "CLEAN-9 — Brake cleaner", "13.50"]]

    with pg.expect_response(lambda r: r.url.endswith(f"/orders/{oid}/update")) as saved:
        _dom_click(pg, "#createOrderBtn")
    assert saved.value.status == 200
    order = env["db"].parts_orders.find_one({"_id": oid})
    assert [u["part_number"] for u in order["unmatched_items"]] == ["NEW-999"]
    assert [n["description"] for n in order["non_inventory_amounts"]] == ["CLEAN-9 — Brake cleaner"]
    assert order["needs_confirmation"] is True
    assert pg.js_errors == []


def test_scanned_line_goes_to_supply_only_with_a_price(orders_page, env):  # noqa: F811
    pg = orders_page()
    line = {"matched_part": None, "quantity": 3, "core_charge": 0}
    body = {
        "ok": True, "vendor_name": "Acme (Truck) Parts", "invoice_number": "77", "invoice_date": "2026-12-01",
        "vendor_match": {"vendor_id": str(env["vendor_id"]), "vendor_name": "Acme (Truck) Parts"},
        "items": [{**line, "part_number": "GLV-1", "description": "Gloves", "price": 0},
                  {**line, "part_number": "RAG-2", "description": "Shop rags", "price": 5}],
    }
    pg.route("**/parts/api/orders/parse-invoice",
             lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(body)))
    pg.set_input_files("#invoiceFileInput", {"name": "i.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-1.4"})
    pg.wait_for_selector("#invoiceScanDetails .scan-to-supply-btn", state="attached")

    click = "(i) => document.querySelectorAll('#invoiceScanDetails .scan-to-supply-btn')[i].click()"
    pg.evaluate(click, 0)
    form = pg.evaluate(_FORM_JS)
    assert form["supply"] == [] and "greater than 0" in form["error"]

    pg.evaluate(click, 1)
    form = pg.evaluate(_FORM_JS)
    assert form["supply"] == [["shop_supply", "RAG-2 — Shop rags", "15.00"]]
    assert form["total"] == "$15.00" and form["error"] == ""
    # Решённую строку «Create & Add All» больше не берёт.
    assert pg.locator("#invoiceScanDetails .create-scanned-part-btn:not([disabled])").count() == 1
    assert pg.js_errors == []
