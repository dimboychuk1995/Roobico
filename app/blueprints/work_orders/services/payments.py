"""
Платежи work orders: суммирование, статус оплаты, синхронизация статуса WO.
Аргумент session — pymongo-сессия для транзакций (см. app/utils/mongo_tx.py),
None на standalone.
"""
from __future__ import annotations

from flask import current_app

from app.blueprints.work_orders.services.common import round2
from app.blueprints.work_orders.services.totals import _work_order_grand_total


def _sum_active_work_order_payments(shop_db, wo_id, session=None) -> float:
    if shop_db is None or not wo_id:
        return 0.0

    payments = shop_db.work_order_payments.find(
        {"work_order_id": wo_id, "is_active": True}, session=session
    )
    return round2(sum(round2(payment.get("amount") or 0) for payment in payments))


def _build_work_order_payment_summary(wo: dict, paid_amount: float) -> dict:
    grand_total = _work_order_grand_total(wo or {})
    paid = round2(max(0.0, paid_amount or 0.0))
    remaining_balance = round2(max(0.0, grand_total - paid))
    status = "paid" if remaining_balance <= 0.01 else "open"
    return {
        "grand_total": grand_total,
        "paid_amount": paid,
        "remaining_balance": remaining_balance,
        "status": status,
        "is_fully_paid": status == "paid",
    }


def close_work_order_without_payment(shop_db, wo: dict, user_id, now):
    """
    Закрыть как paid WO, по которому нечего платить: итог $0.00 (скидка на
    всю сумму, гарантийная работа) либо всё уже внесено платежами, а статус
    остался открытым (итог уменьшили после платежа). Платёж на $0 записать
    нельзя, поэтому запись платежа не создаётся — меняется только статус.

    Сам по себе нулевой итог WO не закрывает (новый пустой WO тоже $0.00, а
    paid блокирует правку) — только это явное действие пользователя.

    Статус пишет _sync_work_order_payment_state (CAS по labors_rev): если
    тоталы выросли между чтением и записью, WO paid не станет. Возвращает
    (сводка, None) либо (None, отказ для JSON-ответа) — при остатке отказ
    ничего не пишет.
    """
    summary = _build_work_order_payment_summary(
        wo, _sum_active_work_order_payments(shop_db, wo.get("_id"))
    )
    if summary["is_fully_paid"]:
        summary = _sync_work_order_payment_state(shop_db, wo, user_id, now) or summary
        if summary.get("status") == "paid":
            return summary, None
    remaining = round2(summary.get("remaining_balance") or 0)
    return None, {
        "ok": False,
        "error": "balance_remaining",
        "message": f"This work order still has ${remaining:,.2f} to pay — record a payment instead.",
        "remaining_balance": remaining,
    }


def _payment_status_summary(shop_db, wo: dict, session=None) -> dict:
    """Сводка оплаты по прочитанному документу WO и сумме активных платежей;
    status — что записать в WO."""
    summary = _build_work_order_payment_summary(
        wo, _sum_active_work_order_payments(shop_db, wo.get("_id"), session=session)
    )
    # Preserve "in_progress" status when there's no payment yet (computed status would be "open")
    new_status = summary["status"]
    current_status = (wo.get("status") or "open").strip().lower()
    if new_status == "open" and current_status == "in_progress" and (summary.get("paid_amount") or 0) <= 0.01:
        new_status = "in_progress"
    summary["status"] = new_status
    summary["is_in_progress"] = new_status == "in_progress"
    return summary


def _sync_work_order_payment_state(shop_db, wo: dict, user_id, now, session=None):
    """
    Статус оплаты WO (paid / open / in_progress) по сумме активных платежей.

    Статус решается по grand_total прочитанного документа wo, поэтому запись
    — compare-and-swap по его labors_rev (без $inc: строки не меняются).
    Всё, что меняет тоталы WO (сохранения, пересчёт часов таймеров,
    transfer), двигает labors_rev: если такая запись успела между чтением и
    записью статуса, WO перечитывается и статус считается заново — иначе WO
    стал бы «paid» с неоплаченным остатком (и выпал бы из списков неоплаченных).
    Попытки (MAX_CAS_ATTEMPTS) кончились — пишем по последнему чтению, warning
    в лог. Возвращает сводку того, что записано.
    """
    if shop_db is None or not isinstance(wo, dict):
        return None

    wo_id = wo.get("_id")
    if not wo_id:
        return None

    # Ленивый импорт: edit_views → mechanic_editor → mobile_editor →
    # pdf_contexts → payments (цикл на уровне модулей).
    from app.blueprints.work_orders.services import edit_views as ev

    shop_filter = {"shop_id": wo["shop_id"]} if wo.get("shop_id") is not None else {}

    def _write(doc: dict, summary: dict, *, cas: bool):
        wo_filter = {"_id": wo_id, **shop_filter}
        if cas:
            wo_filter.update(ev.rev_filter(ev.labors_rev(doc)))
        return shop_db.work_orders.update_one(
            wo_filter,
            {
                "$set": {
                    "status": summary["status"],
                    "updated_at": now,
                    "updated_by": user_id,
                }
            },
            session=session,
        )

    for _attempt in range(ev.MAX_CAS_ATTEMPTS):
        summary = _payment_status_summary(shop_db, wo, session=session)
        if _write(wo, summary, cas=True).matched_count:
            return summary
        # Тоталы WO поменялись после нашего чтения — перечитать и решить заново.
        fresh = shop_db.work_orders.find_one({"_id": wo_id, **shop_filter}, session=session)
        if not fresh:
            return summary
        wo = fresh

    current_app.logger.warning(
        "WO %s: labors_rev kept changing while the payment status was written; status taken from the last read",
        wo_id,
    )
    summary = _payment_status_summary(shop_db, wo, session=session)
    _write(wo, summary, cas=False)
    return summary
