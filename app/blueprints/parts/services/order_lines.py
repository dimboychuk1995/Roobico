"""
Строки парт-ордера по одной: «в supply», «создать парт и положить в заказ» и
построчный список партов по всем заказам (мобильное приложение).

Веб-диалог заказа — форма: он правит строки у себя и сохраняет заказ целиком
(/parts/api/orders/<id>/update). Телефон меняет одну строку сразу, поэтому
каждая операция здесь — отдельная запись, защищённая сравнением updated_at:
если заказ за это время изменил кто-то другой, строка не трогается, а клиент
получает конфликт и перечитывает заказ.

«Supply» — расходники (non-inventory строка типа ``shop_supply``): в заказе
остаётся сумма, на склад строка не приходует ничего. Сумма переносится как
есть, поэтому итог заказа не меняется.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from bson import ObjectId

from app.blueprints.parts.services.costing import refresh_last_price
from app.utils.pagination import build_pagination

SUPPLY_TYPE = "shop_supply"
# Столько же, сколько принимает поле Description в веб-диалоге (maxlength).
DESCRIPTION_MAX = 200

ORDER_CHANGED = "The order was changed by someone else. Check the lines and try again."


class LineError(Exception):
    """Операцию над строкой выполнить нельзя: сообщение пользователю + HTTP-код."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _number(value, default: float = 0.0) -> float:
    try:
        out = float(str(value).strip())
    except (TypeError, ValueError):
        return default
    # nan / inf из JSON или строки — не деньги.
    return out if out == out and abs(out) != float("inf") else default


def _whole(value, default: int = 0) -> int:
    return int(_number(value, default))


def supply_description(part_number, description) -> str:
    """Подпись supply-строки: «ABC-1 — Brake cleaner» (как supplyDescription в parts.js)."""
    pn = str(part_number or "").strip()
    desc = str(description or "").strip()
    text = f"{pn} — {desc}" if pn and desc else (pn or desc)
    return text[:DESCRIPTION_MAX].strip()


def line_amount(line: dict) -> float:
    """Сумма строки заказа: qty × (price + core)."""
    qty = max(0, _whole(line.get("quantity")))
    return round(qty * (max(0.0, _number(line.get("price"))) + max(0.0, _number(line.get("core_charge")))), 2)


def clean_unmatched(raw) -> list[dict]:
    """Нерешённые строки письма, которые прислал веб-диалог при сохранении."""
    out = []
    for line in raw if isinstance(raw, list) else []:
        if not isinstance(line, dict):
            continue
        pn = str(line.get("part_number") or "").strip()
        desc = str(line.get("description") or "").strip()
        if not pn and not desc:
            continue
        out.append({
            "part_number": pn,
            "description": desc,
            "quantity": max(1, _whole(line.get("quantity"), 1)),
            "price": round(max(0.0, _number(line.get("price"))), 2),
        })
    return out


def ensure_editable(order: dict) -> None:
    """Те же правила, что у /parts/api/orders/<id>/update."""
    if order.get("is_return"):
        raise LineError("Return orders cannot be edited.")
    if str(order.get("status") or "").strip().lower() == "received":
        raise LineError("The order is already received. Unreceive it first.")


def _take(order: dict, field: str, index, matches) -> tuple[list, dict]:
    """(остальные строки, выбранная строка). Телефон мог показать устаревший
    список, поэтому номер строки сверяется с её содержимым."""
    lines = list(order.get(field) or [])
    idx = _whole(index, -1)
    line = lines[idx] if 0 <= idx < len(lines) else None
    if not isinstance(line, dict) or not matches(line):
        raise LineError(ORDER_CHANGED, 409)
    del lines[idx]
    return lines, line


def _same(a, b) -> bool:
    return str(a or "").strip() == str(b or "").strip()


def _save(shop_db, order: dict, changes: dict, user_id) -> dict:
    now = _utcnow()
    result = shop_db.parts_orders.update_one(
        {
            "_id": order["_id"],
            "shop_id": order["shop_id"],
            "is_active": {"$ne": False},
            "status": order.get("status"),
            "updated_at": order.get("updated_at"),
        },
        {"$set": {**changes, "updated_at": now, "updated_by": user_id}},
    )
    if not result.matched_count:
        raise LineError(ORDER_CHANGED, 409)
    return {**order, **changes, "updated_at": now, "updated_by": user_id}


def move_to_supply(shop_db, order: dict, data: dict, *, user_id) -> tuple[dict, dict]:
    """Строка заказа → расходник. ``data``: source (item / unmatched), index,
    part_id или part_number + description строки, необязательные supply_description
    и amount (по умолчанию — подпись и сумма самой строки).

    Возвращает (заказ после записи, добавленная supply-строка)."""
    ensure_editable(order)
    source = str(data.get("source") or "").strip()
    if source == "item":
        field = "items"
        rest, line = _take(order, field, data.get("index"), lambda x: _same(x.get("part_id"), data.get("part_id")))
    elif source == "unmatched":
        field = "unmatched_items"
        rest, line = _take(
            order, field, data.get("index"),
            lambda x: _same(x.get("part_number"), data.get("part_number"))
            and _same(x.get("description"), data.get("description")),
        )
    else:
        raise LineError("Unknown order line.")

    description = str(data.get("supply_description") or "").strip()[:DESCRIPTION_MAX] or supply_description(
        line.get("part_number"), line.get("description"))
    if not description:
        raise LineError("Description is required.")
    amount = round(_number(data["amount"], -1.0), 2) if data.get("amount") not in (None, "") else line_amount(line)
    if amount <= 0:
        raise LineError("Enter an amount greater than 0.")

    supply = {"type": SUPPLY_TYPE, "description": description, "amount": amount}
    saved = _save(shop_db, order, {
        field: rest,
        "non_inventory_amounts": [*(order.get("non_inventory_amounts") or []), supply],
    }, user_id)
    if source == "item":
        # Парт больше не куплен этим заказом — его last_price берётся из предыдущего.
        refresh_last_price(shop_db, order["shop_id"], [line.get("part_id")])
    return saved, supply


def add_part_to_order(shop_db, order: dict, data: dict, part: dict, *, user_id) -> tuple[dict, dict]:
    """Несматченная строка письма → обычная строка заказа с партом ``part``.
    ``data``: index, part_number + description строки письма, quantity, price,
    include_core. Возвращает (заказ после записи, строка заказа)."""
    ensure_editable(order)
    rest, _line = _take(
        order, "unmatched_items", data.get("index"),
        lambda x: _same(x.get("part_number"), data.get("part_number"))
        and _same(x.get("description"), data.get("description")),
    )
    quantity, price = parse_quantity_price(data)
    core = max(0.0, _number(part.get("core_cost"))) if data.get("include_core") and part.get("core_has_charge") else 0.0
    items = [dict(x) if isinstance(x, dict) else x for x in (order.get("items") or [])]
    # Один парт — одна строка заказа: приёмка раскладывает количества по part_id.
    item = next((x for x in items if isinstance(x, dict) and x.get("part_id") == part["_id"]), None)
    if item is not None:
        had = max(0, _whole(item.get("quantity")))
        total = had * max(0.0, _number(item.get("price"))) + quantity * price
        item["quantity"] = had + quantity
        item["price"] = round(total / item["quantity"], 4)
        item["core_charge"] = max(core, _number(item.get("core_charge")))
    else:
        item = {
            "part_id": part["_id"],
            "part_number": part.get("part_number"),
            "description": part.get("description"),
            "price": price,
            "quantity": quantity,
            "core_charge": core,
        }
        items.append(item)
    saved = _save(shop_db, order, {"items": items, "unmatched_items": rest}, user_id)
    # Неподтверждённый заказ закупкой не считается: last_price он получит при подтверждении.
    refresh_last_price(shop_db, order["shop_id"], [part["_id"]])
    return saved, item


def parse_quantity_price(data: dict) -> tuple[int, float]:
    quantity = _whole(data.get("quantity"))
    price = _number(data.get("price"), -1.0)
    if quantity <= 0:
        raise LineError("Quantity must be greater than 0.")
    if price < 0:
        raise LineError("Price cannot be negative.")
    return quantity, float(price)


# ── построчный список ────────────────────────────────────────────────

def _indexed(field: str, source: str, condition: dict | None = None) -> dict:
    """Строки массива заказа со своим номером внутри него (по номеру их потом правят)."""
    array = {"$cond": [{"$isArray": f"${field}"}, f"${field}", []]}
    rows = {
        "$map": {
            "input": {"$range": [0, {"$size": array}]},
            "as": "i",
            "in": {"source": source, "index": "$$i", "line": {"$arrayElemAt": [array, "$$i"]}},
        }
    }
    return {"$filter": {"input": rows, "as": "r", "cond": condition}} if condition else rows


def list_lines(shop_db, shop_id: ObjectId, *, q: str = "", page: int = 1, per_page: int = 20) -> tuple[list[dict], dict]:
    """Все строки всех парт-ордеров магазина (без возвратов): сначала те, которых
    нет в каталоге, дальше — от новых заказов к старым. Возвращает (строки, pagination)."""
    vendor_name = {"$ifNull": [{"$arrayElemAt": ["$vendor.name", 0]}, ""]}
    pipeline: list[dict] = [
        {"$match": {"shop_id": shop_id, "is_active": {"$ne": False}, "is_return": {"$ne": True}}},
        {"$project": {
            "order_number": 1, "vendor_id": 1, "vendor_bill": 1, "status": 1,
            "needs_confirmation": 1, "order_date": 1, "created_at": 1,
            "rows": {"$concatArrays": [
                _indexed("unmatched_items", "unmatched"),
                _indexed("items", "item"),
                _indexed("non_inventory_amounts", "supply", {"$eq": ["$$r.line.type", SUPPLY_TYPE]}),
            ]},
        }},
        {"$unwind": "$rows"},
    ]
    words = [w for w in str(q or "").split() if w]
    if words:
        vendor_ids = [
            v["_id"] for v in shop_db.vendors.find(
                {"shop_id": shop_id, "$and": [{"name": {"$regex": re.escape(w), "$options": "i"}} for w in words]},
                {"_id": 1},
            )
        ]
        any_of: list[dict] = [
            {"$and": [
                {"$or": [
                    {"rows.line.part_number": {"$regex": re.escape(w), "$options": "i"}},
                    {"rows.line.description": {"$regex": re.escape(w), "$options": "i"}},
                ]}
                for w in words
            ]},
            {"vendor_id": {"$in": vendor_ids}},
        ]
        if len(words) == 1:
            any_of.append({"vendor_bill": {"$regex": re.escape(words[0]), "$options": "i"}})
            number = words[0].lstrip("#")
            if number.isdigit() and len(number) < 10:
                any_of.append({"order_number": int(number)})
        pipeline.append({"$match": {"$or": any_of}})

    counted = next(iter(shop_db.parts_orders.aggregate([*pipeline, {"$count": "n"}])), None)
    pagination = build_pagination((counted or {}).get("n", 0), page, per_page)
    rows = shop_db.parts_orders.aggregate([
        *pipeline,
        {"$addFields": {"is_new": {"$cond": [{"$eq": ["$rows.source", "unmatched"]}, 1, 0]}}},
        {"$sort": {"is_new": -1, "created_at": -1, "_id": -1, "rows.source": 1, "rows.index": 1}},
        {"$skip": (pagination["page"] - 1) * pagination["per_page"]},
        {"$limit": pagination["per_page"]},
        {"$lookup": {"from": "vendors", "localField": "vendor_id", "foreignField": "_id", "as": "vendor"}},
        {"$addFields": {"vendor": vendor_name}},
    ], allowDiskUse=True)
    return [serialize_line(r) for r in rows], pagination


def serialize_line(row: dict) -> dict:
    line = row["rows"].get("line") if isinstance(row["rows"].get("line"), dict) else {}
    source = row["rows"]["source"]
    status = str(row.get("status") or "ordered")
    is_supply = source == "supply"
    amount = round(_number(line.get("amount")), 2) if is_supply else line_amount(line)
    return {
        "id": f"{row['_id']}:{source}:{row['rows']['index']}",
        "order_id": str(row["_id"]),
        "order_number": row.get("order_number"),
        "vendor": row.get("vendor") or "-",
        "vendor_bill": str(row.get("vendor_bill") or ""),
        "status": status,
        "needs_confirmation": bool(row.get("needs_confirmation")),
        "date": row.get("order_date") or row.get("created_at"),
        "source": source,
        "index": int(row["rows"]["index"]),
        "part_id": str(line.get("part_id") or ""),
        "part_number": str(line.get("part_number") or ""),
        "description": str(line.get("description") or ""),
        "quantity": None if is_supply else max(0, _whole(line.get("quantity"))),
        "price": None if is_supply else _number(line.get("price")),
        "core_charge": 0.0 if is_supply else _number(line.get("core_charge")),
        "total": amount,
        "editable": not is_supply and status != "received",
    }
