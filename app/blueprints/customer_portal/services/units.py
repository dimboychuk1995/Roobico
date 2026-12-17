"""
Номер юнита, который клиент задаёт сам в портале.

Флит знает свои машины по собственным номерам, а в магазине юнит часто
заведён сканом VIN без номера. Клиент может вписать или поправить Unit # —
и только его: остальные поля юнита меняет магазин.

Запись — как у сотрудника (`customers.customer_unit_update`): номер,
``search_terms`` (иначе юнит перестанет находиться по новому номеру) и
событие в Activity Journal с пометкой, что правил клиент через портал.
"""
from __future__ import annotations

import re

from pymongo import ReturnDocument

from app.utils import audit_log
from app.utils.entity_search import build_unit_search_terms
from app.utils.tenant import oid

UNIT_NUMBER_MAX = 30


def clean_unit_number(raw) -> str:
    return re.sub(r"\s+", " ", str(raw or "").strip())


def update_unit_number(shop_db, shop: dict, customer: dict, unit_id, raw_value):
    """Задать Unit # юнита клиента. Возвращает ``(unit, ошибка, http-статус)``.

    Юнит ищется только среди активных юнитов этого клиента — чужой id даёт
    «не найдено» и ничего не раскрывает.
    """
    uid = oid(unit_id)
    scope = {"_id": uid, "customer_id": customer["_id"], "shop_id": shop["_id"], "is_active": True}
    unit = shop_db.units.find_one(scope) if uid else None
    if not unit:
        return None, "Vehicle not found.", 404

    value = clean_unit_number(raw_value)
    if len(value) > UNIT_NUMBER_MAX:
        return None, f"A unit number can be up to {UNIT_NUMBER_MAX} characters.", 400
    if not value and not str(unit.get("vin") or "").strip():
        # Юнит без VIN и без номера нечем отличить от остальных.
        return None, "This vehicle has no VIN, so it needs a unit number.", 400

    old = str(unit.get("unit_number") or "").strip()
    if value == old:
        return unit, None, 200

    updated = shop_db.units.find_one_and_update(
        scope,
        {"$set": {"unit_number": value or None, "updated_at": audit_log.utcnow(), "updated_by": None}},
        return_document=ReturnDocument.AFTER,
    )
    if not updated:
        return None, "Vehicle not found.", 404
    # search_terms — от уже сохранённого документа: правка VIN сотрудником в
    # тот же момент не должна оставить юнит с чужими поисковыми ключами.
    shop_db.units.update_one(
        {"_id": updated["_id"]},
        {"$set": {"search_terms": build_unit_search_terms(updated)}},
    )

    customer_name = audit_log.customer_label(customer)
    audit_log.log_event(
        "update", "unit", updated["_id"],
        label=audit_log.unit_label(updated),
        changes=[audit_log.change("unit_number", old, value, label="Unit #")],
        details={
            "customer_id": str(customer["_id"]),
            "customer": customer_name,
            "changed_by": "Customer, in the customer portal",
        },
        shop=shop,
        tenant_id=shop.get("tenant_id"),
        user={"name": f"{customer_name} (customer portal)".strip()},
        source="portal",
    )
    return updated, None, 200
