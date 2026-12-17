# -*- coding: utf-8 -*-
"""
Окно Record Payment в списке Work Orders — в настоящем браузере.

Серверную часть закрывает tests/test_wo_discount.py («закрытие WO без
платежа»); здесь то, что делает только work_orders.js:

- у WO с остатком $0.00 (скидка съела весь итог) окно прячет поля платежа,
  показывает пояснение, а кнопка «Mark as Paid» закрывает WO без платежа;
- у обычного WO окно прежнее, а режим «платить нечего» не залипает после
  предыдущего WO;
- после платежа строка обновляется на месте: остаток, бэдж Paid, кнопка Pay
  уходит — и колонка Parts остаётся суммой запчастей (раньше бэдж Paid
  вписывался в неё).

CDN в тестах закрыт (как в test_soft_navigation_js): сообщения приложения
идут через alert — их тест и ловит; Bootstrap-окно заменяет заглушка
bootstrap.Modal (show / hide / getInstance), её ставит сам тест.

Нужен Playwright с Chromium; без них тесты пропускаются.
"""
from __future__ import annotations

import pytest

from tests.conftest import SHOP_A_DB
from tests.test_customer_groups_js import (  # noqa: F401 — фикстуры браузера
    _dom_click,
    _wait_dialog,
    browser,
    live_server,
    page,
)
from tests.test_wo_discount import (  # noqa: F401 — фикстуры данных
    _doc,
    _new_wo,
    _zero_total_wo,
    mongo,
    wd,
)

pytest.importorskip("playwright.sync_api")

_MODAL_STUB = """
() => {
  function Modal(el) { this.el = el; el.__modal = this; }
  Modal.prototype.show = function () { this.el.classList.add('show'); this.el.style.display = 'block'; };
  Modal.prototype.hide = function () { this.el.classList.remove('show'); this.el.style.display = 'none'; };
  Modal.getInstance = function (el) { return el ? (el.__modal || null) : null; };
  window.bootstrap = { Modal: Modal };
}
"""

_ROW_JS = """
(id) => {
  var btn = document.querySelector('#content-work-orders .js-mark-paid[data-work-order-id="' + id + '"]');
  var row = btn ? btn.closest('tr')
    : Array.from(document.querySelectorAll('#content-work-orders table tbody tr')).find(function (tr) {
        return !!tr.querySelector('a[href*="' + id + '"]');
      });
  if (!row) return null;
  var cells = Array.from(row.querySelectorAll('td')).map(function (td) { return td.textContent.trim().replace(/\\s+/g, ' '); });
  return {
    cells: cells,
    balance: row.querySelector('[data-wo-cell="balance"]').textContent.trim(),
    status: row.querySelector('[data-wo-cell="status"]').textContent.trim().replace(/\\s+/g, ' '),
    payButton: !!btn,
  };
}
"""

_DIALOG_JS = """
() => {
  var modal = document.getElementById('paymentModalList');
  function hidden(id) { return document.getElementById(id).classList.contains('d-none'); }
  return {
    open: modal.classList.contains('show'),
    title: modal.querySelector('.modal-title').textContent.trim(),
    button: document.getElementById('paymentListSubmitBtn').textContent.trim(),
    fieldsHidden: hidden('paymentListFields'),
    noteHidden: hidden('paymentListNothingToPay'),
    remaining: document.getElementById('paymentListRemainingBalance').textContent.trim(),
    amount: document.getElementById('paymentListAmountInput').value,
  };
}
"""


def _open_list(pg, wd):
    """Список WO, отфильтрованный по клиенту модуля, с заглушкой окна."""
    pg.goto(pg.base + "/work_orders?q=WD+Price+Fleet")
    pg.wait_for_selector("#content-work-orders table tbody tr")
    pg.evaluate(_MODAL_STUB)


def _open_pay(pg, wo):
    _dom_click(pg, '#content-work-orders .js-mark-paid[data-work-order-id="%s"]' % wo["_id"])
    pg.wait_for_selector("#paymentModalList.show", state="attached")
    return pg.evaluate(_DIALOG_JS)


def _money(value):
    return "$%.2f" % value


def test_pay_dialog_closes_a_work_order_with_nothing_to_pay(page, app, mongo, wd):
    zero = _zero_total_wo(app, mongo, wd)
    regular = _new_wo(app, mongo, wd, taxable=False)
    parts_cell = _money(zero["totals"]["parts_total"])
    _open_list(page, wd)

    before = page.evaluate(_ROW_JS, str(zero["_id"]))
    assert before["status"].startswith("Unpaid") and before["balance"] == "$0.00" and before["payButton"] is True
    assert parts_cell in before["cells"]

    # остатка нет: вместо полей платежа — пояснение и «Mark as Paid»
    dialog = _open_pay(page, zero)
    assert dialog["remaining"] == "$0.00"
    assert dialog["fieldsHidden"] is True and dialog["noteHidden"] is False
    assert dialog["title"] == "Mark as Paid" and dialog["button"] == "Mark as Paid"
    assert "nothing left to pay" in page.inner_text("#paymentListNothingToPay")

    # окно закрыли и открыли обычный WO — режим не залип
    page.evaluate("() => bootstrap.Modal.getInstance(document.getElementById('paymentModalList')).hide()")
    dialog = _open_pay(page, regular)
    assert dialog["fieldsHidden"] is False and dialog["noteHidden"] is True
    assert dialog["title"] == "Record Payment" and dialog["button"] == "Record Payment"
    assert dialog["amount"] == "%.2f" % regular["totals"]["grand_total"]
    page.evaluate("() => bootstrap.Modal.getInstance(document.getElementById('paymentModalList')).hide()")

    # снова WO без остатка — закрываем его
    _open_pay(page, zero)
    _dom_click(page, "#paymentListSubmitBtn")
    _wait_dialog(page, "Work order marked as paid.")
    page.wait_for_function("() => !document.getElementById('paymentModalList').classList.contains('show')")

    after = page.evaluate(_ROW_JS, str(zero["_id"]))
    assert after["status"] == "Paid" and after["balance"] == "$0.00" and after["payButton"] is False
    assert parts_cell in after["cells"], "the Parts column must keep its amount"
    assert _doc(mongo, zero["_id"])["status"] == "paid"
    assert mongo[SHOP_A_DB].work_order_payments.count_documents({"work_order_id": zero["_id"]}) == 0
    assert _doc(mongo, regular["_id"])["status"] == "open", "the other work order was touched"
    assert page.js_errors == []


def test_payment_from_the_list_updates_the_row_in_place(page, app, mongo, wd):
    wo = _new_wo(app, mongo, wd, taxable=False)
    grand = wo["totals"]["grand_total"]
    parts_cell = _money(wo["totals"]["parts_total"])
    _open_list(page, wd)
    assert parts_cell in page.evaluate(_ROW_JS, str(wo["_id"]))["cells"]

    # частичный платёж: остаток в строке, статус прежний, Pay на месте
    _open_pay(page, wo)
    page.fill("#paymentListAmountInput", "100", force=True)
    _dom_click(page, "#paymentListSubmitBtn")
    _wait_dialog(page, "Payment recorded successfully!")
    row = page.evaluate(_ROW_JS, str(wo["_id"]))
    assert row["balance"] == _money(grand - 100.0) and row["status"].startswith("Unpaid") and row["payButton"] is True
    assert parts_cell in row["cells"]

    # остаток подставлен в сумму; после него строка — Paid
    page.dialogs.clear()
    dialog = _open_pay(page, wo)
    assert dialog["amount"] == "%.2f" % (grand - 100.0) and dialog["fieldsHidden"] is False
    _dom_click(page, "#paymentListSubmitBtn")
    _wait_dialog(page, "Payment recorded successfully!")
    row = page.evaluate(_ROW_JS, str(wo["_id"]))
    assert row["balance"] == "$0.00" and row["status"] == "Paid" and row["payButton"] is False
    assert parts_cell in row["cells"], "the Paid badge must not replace the Parts amount"
    assert _doc(mongo, wo["_id"])["status"] == "paid"
    assert page.js_errors == []


def test_refusal_to_close_is_shown_to_the_user(page, app, mongo, wd):
    """Окно открыли при нулевом остатке, а WO тем временем подорожал: отказ
    сервера показан текстом, строка и статус не меняются."""
    wo = _zero_total_wo(app, mongo, wd)
    _open_list(page, wd)
    _open_pay(page, wo)
    mongo[SHOP_A_DB].work_orders.update_one(
        {"_id": wo["_id"]},
        {"$set": {"totals.grand_total": 75.0, "totals.discount_total": 0.0, "totals.discount_value": 0.0},
         "$inc": {"labors_rev": 1}})

    _dom_click(page, "#paymentListSubmitBtn")
    _wait_dialog(page, "This work order still has $75.00 to pay — record a payment instead.")
    row = page.evaluate(_ROW_JS, str(wo["_id"]))
    assert row["status"].startswith("Unpaid") and row["payButton"] is True
    assert page.evaluate("() => document.getElementById('paymentListSubmitBtn').textContent.trim()") == "Mark as Paid"
    assert _doc(mongo, wo["_id"])["status"] == "open"
    assert page.js_errors == []
