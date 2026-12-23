from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from bson import ObjectId
from flask import request, redirect, url_for, flash, session, jsonify

from app.utils import audit_log, table_export
from app.blueprints.main.routes import _render_app_page
from app.extensions import get_master_db, get_mongo_client
from app.utils.auth import login_required, SESSION_TENANT_ID, SESSION_USER_ID
from app.utils.pagination import get_pagination_params, get_sort_params, paginate_find
from app.utils.mongo_search import build_regex_search_filter
from app.utils.duplicates import (
    being_created_message,
    creation_claim,
    duplicate_message,
    find_duplicate_part,
    same_text,
)
from app.utils.parts_search import build_parts_search_terms, build_query_tokens, part_matches_query
from app.utils.parts_interchange import (
    attach_alternates,
    get_cross_refs,
    link_parts,
    serialize_cross_ref,
    unlink_part,
)
from app.utils.permissions import has_permission, permission_required, permission_required_any
from app.utils.display_datetime import (
    format_date_mmddyyyy,
    format_preferred_shop_date,
    get_active_shop_today_iso,
    shop_date_input_value,
    shop_local_date_to_utc,
)
from app.utils.date_filters import build_date_range_filters
from app.utils.parts_locations import (
    flatten_location_tree,
    load_shop_locations,
    location_path_map,
)
from app.blueprints.parts.services.stock import (
    apply_stock_change,
    deduct_stock_distributed,
    disable_tracking,
    get_location_breakdown,
    transfer_stock,
    set_location_qty,
)
from app.blueprints.parts.services.activation import (
    ORDERABLE_PART_FILTER,
    find_orderable_part,
    is_part_inactive,
    reactivate_parts_for_order,
)
from app.blueprints.parts.services.costing import (
    order_part_ids,
    refresh_last_price,
    reverse_weighted_average_cost,
    weighted_average_cost,
)
from app.blueprints.parts.services import list_export, order_lines
from app.blueprints.parts.services.email_orders import (
    confirm_email_order,
    count_unconfirmed as count_unconfirmed_email_orders,
    match_part,
    reject_email_order,
    serialize_source as serialize_email_order_source,
    serialize_unmatched as serialize_email_order_unmatched,
    vendor_changed_on_email_order,
)
from app.blueprints.parts.services.min_stock import (
    STOCK_LEVELS,
    min_stock_state,
    near_limit,
    stock_level_filter,
)
from app.constants.part_units import (
    DEFAULT_PART_UNIT,
    normalize_unit,
    part_unit_options,
    unit_label,
    unit_short,
)

from . import parts_bp


NON_INVENTORY_AMOUNT_TYPES = {
    "shop_supply",
    "tools",
    "utilities",
    "payment_to_another_service",
}


def utcnow():
    return datetime.now(timezone.utc)


from app.utils.tenant import (
    oid as _oid,
    tenant_id_variants as _tenant_id_variants,
    get_active_shop as _get_active_shop,
    get_shop_db as _get_shop_db,
)


def _parts_collections():
    """
    Все коллекции живут в SHOP DB:
      - parts
      - vendors
      - parts_categories
      - parts_locations
      - parts_orders
    """
    master = get_master_db()
    db, shop = _get_shop_db(master)
    if db is None:
        return None, None, None, None, None, shop, master

    return (
        db.parts,
        db.vendors,
        db.parts_categories,
        db.parts_locations,
        db.parts_orders,
        shop,
        master,
    )

def _parse_int(value: str, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except Exception:
        return default


def _parse_float(value: str, default: float = 0.0) -> float:
    try:
        return float(str(value).strip())
    except Exception:
        return default


def _flag(value) -> bool:
    """Чекбокс формы ("1"/"on") или JSON-булево → bool."""
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in ("1", "true", "yes", "on")


# Подписи полей парта для журнала изменений: базовый набор из audit_log +
# минимальный остаток и единица измерения.
PART_AUDIT_FIELDS = {
    **audit_log.PART_FIELDS,
    "min_stock_enabled": "Requires minimum stock",
    "min_stock": "Minimum stock",
    "unit_of_measure": "Unit of measure",
}

MIN_STOCK_REQUIRED_MSG = "Minimum stock is required when the part requires minimum stock"
MIN_STOCK_INVALID_MSG = "Minimum stock must be a whole number (0 or more)"
UNKNOWN_UNIT_MSG = "Unknown unit of measure"


def _parse_part_stock_settings(get, do_not_track_inventory: bool, current: dict | None = None):
    """
    Минимальный остаток и единица измерения из формы/JSON.

    get(key) → сырое значение поля (request.form.get / data.get); ключи
    min_stock_enabled, min_stock, unit_of_measure. Возвращает (fields, error):
    fields — {min_stock_enabled, min_stock, unit_of_measure} для документа,
    error — текст для 400 / flash. Правила:
      * минимум включён → min_stock обязателен, целое >= 0;
      * выключен → min_stock_enabled False, min_stock 0;
      * do_not_track_inventory → минимум принудительно выключен;
      * пустая единица → "each", неизвестная → ошибка.
    current — существующий документ при обновлении: поля, которых нет в
    payload вовсе (get вернул None), остаются как были — старые клиенты
    (мобильное приложение до обновления) не должны сбрасывать настройку.
    """
    current = current or {}
    enabled_raw = get("min_stock_enabled")
    min_raw = get("min_stock")
    unit_raw = get("unit_of_measure")

    if enabled_raw is None and min_raw is None and current:
        enabled = bool(current.get("min_stock_enabled"))
        min_stock = max(0, _parse_int(current.get("min_stock"), default=0))
    else:
        enabled = _flag(enabled_raw)
        min_stock = 0
        if enabled:
            if isinstance(min_raw, bool):
                return None, MIN_STOCK_INVALID_MSG
            if min_raw is None or str(min_raw).strip() == "":
                return None, MIN_STOCK_REQUIRED_MSG
            try:
                value = float(str(min_raw).strip())
                if value < 0 or value != int(value):
                    raise ValueError("not a whole number")
                min_stock = int(value)
            except (TypeError, ValueError, OverflowError):
                return None, MIN_STOCK_INVALID_MSG
    if do_not_track_inventory:
        enabled = False
    if not enabled:
        min_stock = 0

    if unit_raw is None and current:
        unit = normalize_unit(current.get("unit_of_measure")) or DEFAULT_PART_UNIT
    else:
        unit = normalize_unit(unit_raw)
        if unit is None:
            return None, UNKNOWN_UNIT_MSG

    return {
        "min_stock_enabled": bool(enabled),
        "min_stock": int(min_stock),
        "unit_of_measure": unit,
    }, None


def _part_stock_fields(part: dict) -> dict:
    """
    Единица измерения и состояние минимального остатка парта — для JSON
    (GET /api/<id>, /api/search) и строк списка. Отсутствие полей в старых
    документах = each / минимум не задан.
    """
    unit = normalize_unit(part.get("unit_of_measure")) or DEFAULT_PART_UNIT
    return {
        "unit": unit,
        "unit_short": unit_short(unit),
        "unit_label": unit_label(unit),
        "min_stock_enabled": bool(part.get("min_stock_enabled")),
        "min_stock": max(0, _parse_int(part.get("min_stock"), default=0)),
        "stock_state": min_stock_state(part),
    }


def _parse_non_inventory_amounts(raw_lines):
    if not isinstance(raw_lines, list):
        return [], None

    out = []
    for line in raw_lines:
        if not isinstance(line, dict):
            continue

        amount_type = str(line.get("type") or "").strip().lower()
        description = str(line.get("description") or "").strip()
        amount = _parse_float(line.get("amount"), default=0.0)

        if not amount_type and not description and amount <= 0:
            continue

        if amount_type not in NON_INVENTORY_AMOUNT_TYPES:
            return [], "Select non inventory type."

        if amount < 0:
            return [], "Non inventory amount cannot be negative."

        if amount <= 0:
            return [], "Non inventory amount must be greater than 0."

        if not description:
            return [], "Non inventory amount description is required."

        out.append({
            "type": amount_type,
            "description": description,
            "amount": float(amount),
        })

    return out, None


def _parts_order_amounts(order_doc: dict):
    items_amount = 0.0
    for item in (order_doc.get("items") or []):
        if not isinstance(item, dict):
            continue
        qty = max(0, _parse_int(item.get("quantity"), default=0))
        price = max(0.0, _parse_float(item.get("price"), default=0.0))
        core = max(0.0, _parse_float(item.get("core_charge"), default=0.0))
        items_amount += qty * (price + core)

    non_inventory_amount = 0.0
    for line in (order_doc.get("non_inventory_amounts") or []):
        if not isinstance(line, dict):
            continue
        non_inventory_amount += max(0.0, _parse_float(line.get("amount"), default=0.0))

    total_amount = items_amount + non_inventory_amount
    return {
        "items_amount": float(items_amount),
        "non_inventory_amount": float(non_inventory_amount),
        "total_amount": float(total_amount),
    }


def _sum_active_order_payments(payments_coll, order_id: ObjectId) -> float:
    if payments_coll is None or not order_id:
        return 0.0

    pipeline = [
        {
            "$match": {
                "parts_order_id": order_id,
                "is_active": True,
            }
        },
        {
            "$group": {
                "_id": None,
                "amount_total": {"$sum": {"$ifNull": ["$amount", 0]}},
            }
        },
    ]
    rows = list(payments_coll.aggregate(pipeline))
    if not rows:
        return 0.0
    row = rows[0] if isinstance(rows[0], dict) else {}
    return float(_parse_float(row.get("amount_total"), default=0.0))


def _build_parts_order_paid_map(payments_coll, order_ids: list[ObjectId]) -> dict[ObjectId, float]:
    if payments_coll is None or not order_ids:
        return {}

    pipeline = [
        {
            "$match": {
                "parts_order_id": {"$in": order_ids},
                "is_active": True,
            }
        },
        {
            "$group": {
                "_id": "$parts_order_id",
                "amount_total": {"$sum": {"$ifNull": ["$amount", 0]}},
            }
        },
    ]

    out: dict[ObjectId, float] = {}
    for row in payments_coll.aggregate(pipeline):
        if not isinstance(row, dict):
            continue
        oid = row.get("_id")
        if oid:
            out[oid] = float(_parse_float(row.get("amount_total"), default=0.0))
    return out


def _payment_status_from_amounts(total_amount: float, paid_amount: float) -> str:
    total = float(_parse_float(total_amount, default=0.0))
    paid = float(_parse_float(paid_amount, default=0.0))
    if total <= 0:
        return "paid"
    if paid <= 0:
        return "unpaid"
    if paid + 0.01 >= total:
        return "paid"
    return "partially_paid"


def _build_parts_order_payment_summary(order_doc: dict, paid_amount: float):
    amounts = _parts_order_amounts(order_doc or {})
    total_amount = float(_parse_float(amounts.get("total_amount"), default=0.0))
    paid = max(0.0, float(_parse_float(paid_amount, default=0.0)))
    remaining = max(0.0, float(total_amount - paid))
    status = _payment_status_from_amounts(total_amount, paid)
    return {
        "total_amount": float(total_amount),
        "paid_amount": float(paid),
        "remaining_balance": float(remaining),
        "payment_status": status,
    }


def _sync_parts_order_payment_state(orders_coll, payments_coll, order_doc: dict, user_oid, now):
    if orders_coll is None or payments_coll is None or not isinstance(order_doc, dict):
        return

    order_id = order_doc.get("_id")
    if not order_id:
        return

    paid_amount = _sum_active_order_payments(payments_coll, order_id)
    summary = _build_parts_order_payment_summary(order_doc, paid_amount)

    orders_coll.update_one(
        {"_id": order_id},
        {
            "$set": {
                "payment_status": summary["payment_status"],
                "paid_amount": float(summary["paid_amount"]),
                "remaining_balance": float(summary["remaining_balance"]),
                "updated_at": now,
                "updated_by": user_oid,
            }
        },
    )


def _get_parts_orders_totals(orders_coll, query: dict):
    totals = {
        "total": 0.0,
        "shop_supply": 0.0,
        "tools": 0.0,
        "utilities": 0.0,
        "another_service": 0.0,
    }

    cursor = orders_coll.find(query, {"items": 1, "non_inventory_amounts": 1, "is_return": 1})
    for order in cursor:
        amounts = _parts_order_amounts(order)
        # Возвраты вендору — кредит: уменьшают сумму закупок.
        sign = -1.0 if order.get("is_return") else 1.0
        totals["total"] += sign * (amounts.get("total_amount") or 0.0)

        for line in (order.get("non_inventory_amounts") or []):
            if not isinstance(line, dict):
                continue
            amount = max(0.0, _parse_float(line.get("amount"), default=0.0))
            line_type = str(line.get("type") or "").strip().lower()
            if line_type == "shop_supply":
                totals["shop_supply"] += amount
            elif line_type == "tools":
                totals["tools"] += amount
            elif line_type == "utilities":
                totals["utilities"] += amount
            elif line_type == "payment_to_another_service":
                totals["another_service"] += amount

    return {
        "total": float(totals["total"]),
        "shop_supply": float(totals["shop_supply"]),
        "tools": float(totals["tools"]),
        "utilities": float(totals["utilities"]),
        "another_service": float(totals["another_service"]),
    }


def _get_parts_orders_payment_totals(payments_coll, query: dict):
    totals = {
        "payments_total": 0.0,
        "payments_count": 0,
    }
    if payments_coll is None:
        return totals

    pipeline = [
        {"$match": query},
        {
            "$group": {
                "_id": None,
                "payments_total": {"$sum": {"$ifNull": ["$amount", 0]}},
                "payments_count": {"$sum": 1},
            }
        },
    ]
    rows = list(payments_coll.aggregate(pipeline))
    if not rows:
        return totals

    row = rows[0] if isinstance(rows[0], dict) else {}
    return {
        "payments_total": float(_parse_float(row.get("payments_total"), default=0.0)),
        "payments_count": int(_parse_int(row.get("payments_count"), default=0)),
    }


def _get_parts_inventory_totals(parts_coll, query: dict):
    totals = {
        "inventory_cost": 0.0,
        "core_cost": 0.0,
    }

    cursor = parts_coll.find(
        query,
        {
            "in_stock": 1,
            "average_cost": 1,
            "core_has_charge": 1,
            "core_cost": 1,
            "do_not_track_inventory": 1,
        },
    )

    for part in cursor:
        if bool(part.get("do_not_track_inventory")):
            continue

        qty = max(0, _parse_int(part.get("in_stock"), default=0))
        avg_cost = max(0.0, _parse_float(part.get("average_cost"), default=0.0))
        totals["inventory_cost"] += qty * avg_cost

        if bool(part.get("core_has_charge")):
            core_cost = max(0.0, _parse_float(part.get("core_cost"), default=0.0))
            totals["core_cost"] += qty * core_cost

    return {
        "inventory_cost": float(totals["inventory_cost"]),
        "core_cost": float(totals["core_cost"]),
    }


def _validate_ref(coll, ref_id_raw: str, label: str):
    """
    Универсальная валидация ссылок на документы (vendor/category/location) в SHOP DB.
    Если ref_id_raw пустой — вернём (None, None) без ошибки.
    """
    ref_id_raw = (ref_id_raw or "").strip()
    if not ref_id_raw:
        return None, None

    ref_oid = _oid(ref_id_raw)
    if not ref_oid:
        return None, f"Invalid {label} id."

    doc = coll.find_one({"_id": ref_oid})
    if not doc:
        return None, f"{label} not found."

    if doc.get("is_active") is False:
        return None, f"{label} is inactive."

    return ref_oid, None


def _name_from_doc(doc: dict) -> str:
    """
    Универсально вытаскиваем отображаемое имя.
    Подходит и для vendors, и для категорий/локаций.
    """
    return (
        doc.get("name")
        or doc.get("company_name")
        or doc.get("title")
        or doc.get("label")
        or ""
    ).strip()


def _fmt_dt_iso(dt) -> str:
    if isinstance(dt, datetime):
        try:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).isoformat()
        except Exception:
            return dt.isoformat()
    return ""


def _fmt_dt_label(dt) -> str:
    return format_date_mmddyyyy(dt)


def _fmt_preferred_dt_label(primary_dt, fallback_dt) -> str:
    return format_preferred_shop_date(primary_dt, fallback=fallback_dt)


def _parse_iso_date_utc(value: str):
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.strptime(raw, "%Y-%m-%d")
        return parsed.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _to_iso_date(value):
    if not value:
        return ""
    return value.strftime("%Y-%m-%d")


def _build_preferred_date_filter(date_field: str, created_from=None, created_to_exclusive=None):
    created_filter = {}
    if created_from:
        created_filter["$gte"] = created_from
    if created_to_exclusive:
        created_filter["$lt"] = created_to_exclusive
    if not created_filter:
        return None

    return {
        "$or": [
            {date_field: created_filter},
            {date_field: {"$exists": False}, "created_at": created_filter},
            {date_field: None, "created_at": created_filter},
        ]
    }


def _start_of_week_monday(value):
    return value - timedelta(days=value.weekday())


def _start_of_month(value):
    return value.replace(day=1)


def _start_of_quarter(value):
    quarter_start_month = ((value.month - 1) // 3) * 3 + 1
    return value.replace(month=quarter_start_month, day=1)


def _start_of_year(value):
    return value.replace(month=1, day=1)


def _date_range_for_preset(preset: str, today):
    if preset == "today":
        return today, today
    if preset == "yesterday":
        y = today - timedelta(days=1)
        return y, y
    if preset == "this_week":
        return _start_of_week_monday(today), today
    if preset == "last_week":
        this_week_start = _start_of_week_monday(today)
        last_week_start = this_week_start - timedelta(days=7)
        return last_week_start, this_week_start - timedelta(days=1)
    if preset == "this_month":
        return _start_of_month(today), today
    if preset == "last_month":
        this_month_start = _start_of_month(today)
        last_month_end = this_month_start - timedelta(days=1)
        return _start_of_month(last_month_end), last_month_end
    if preset == "this_quarter":
        return _start_of_quarter(today), today
    if preset == "last_quarter":
        this_quarter_start = _start_of_quarter(today)
        last_quarter_end = this_quarter_start - timedelta(days=1)
        return _start_of_quarter(last_quarter_end), last_quarter_end
    if preset == "this_year":
        return _start_of_year(today), today
    if preset == "last_year":
        this_year_start = _start_of_year(today)
        last_year_end = this_year_start - timedelta(days=1)
        return _start_of_year(last_year_end), last_year_end
    return None, None


def _get_date_range_filters(args, from_key: str = "date_from", to_key: str = "date_to", preset_key: str = "date_preset"):
    return build_date_range_filters(args, from_key=from_key, to_key=to_key, preset_key=preset_key)


def _get_next_order_number(shop_db, shop_id):
    """
    Get next parts order number using atomic counter.
    Returns integer starting from 1000.
    """
    from pymongo import ReturnDocument
    
    result = shop_db.counters.find_one_and_update(
        {"_id": f"order_number_{shop_id}"},
        {
            "$inc": {"seq": 1},
            "$setOnInsert": {"initial_value": 1000}
        },
        upsert=True,
        return_document=ReturnDocument.AFTER
    )
    
    seq = result.get("seq", 1)
    initial = result.get("initial_value", 1000)
    
    return initial + seq - 1


PART_COST_FIELDS = ("average_cost", "last_price", "last_price_order_number")


def strip_part_cost_fields(doc: dict) -> dict:
    """Убрать закупочные/себестоимостные поля запчасти (parts.view_costs)."""
    for key in PART_COST_FIELDS:
        doc.pop(key, None)
    return doc


def _cross_ref_item(part_doc: dict) -> dict:
    """Кросс-референс для JSON: без себестоимости, если нет parts.view_costs."""
    item = serialize_cross_ref(part_doc)
    if not has_permission("parts.view_costs"):
        strip_part_cost_fields(item)
    return item


@parts_bp.get("/")
@login_required
@permission_required("parts.view")
def parts_page():
    """
    Показать те запчасти что у нас есть:
      - is_active=True
      - in_stock > 0

    Также сразу тянем справочники для селектов в модалке:
      vendors / categories / locations (active only)

    + last_order_id из session (чтобы показать кнопку Received)
    """
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or shop is None:
        flash("Shop database not configured for this shop.", "error")
        return redirect(url_for("dashboard.dashboard"))

    active_tab = (request.args.get("tab") or "parts").strip().lower()
    if active_tab not in {"parts", "orders", "payments", "cores", "cores_returns", "stocktakes"}:
        active_tab = "parts"

    q = (request.args.get("q") or "").strip()

    paid_status = (request.args.get("paid_status") or "all").strip().lower()
    if paid_status not in ("all", "paid", "unpaid", "returns", "not_confirmed"):
        paid_status = "all"

    date_filters = _get_date_range_filters(request.args)
    date_preset = date_filters["date_preset"]
    date_from = date_filters["date_from"]
    date_to = date_filters["date_to"]

    # ?export=csv|xlsx — таблица активной вкладки файлом: её блок ниже собирает
    # строки как обычно (поиск, фильтры, сортировка), только все страницы
    # сразу, и отдаёт файл вместо шаблона. То, что нужно одному шаблону
    # (итоги, справочники модалок), при экспорте не считается.
    export_fmt = table_export.requested()

    parts_page_num, parts_per_page = table_export.list_pagination(
        request.args,
        default_per_page=20,
        max_per_page=100,
        page_key="parts_page",
        per_page_key="parts_per_page",
    )
    orders_page_num, orders_per_page = table_export.list_pagination(
        request.args,
        default_per_page=20,
        max_per_page=100,
        page_key="orders_page",
        per_page_key="orders_per_page",
    )
    cores_page_num, cores_per_page = table_export.list_pagination(
        request.args,
        default_per_page=20,
        max_per_page=100,
        page_key="cores_page",
        per_page_key="cores_per_page",
    )
    core_returns_page_num, core_returns_per_page = table_export.list_pagination(
        request.args,
        default_per_page=20,
        max_per_page=100,
        page_key="core_returns_page",
        per_page_key="core_returns_per_page",
    )
    payments_page_num, payments_per_page = table_export.list_pagination(
        request.args,
        default_per_page=20,
        max_per_page=100,
        page_key="payments_page",
        per_page_key="payments_per_page",
    )

    payments_coll = orders_coll.database.parts_order_payments if orders_coll is not None else None

    vendor_ids_by_name = []
    if q and vendors_coll is not None:
        name_query = {
            "$or": [
                {"name": {"$regex": q, "$options": "i"}},
                {"company_name": {"$regex": q, "$options": "i"}},
            ]
        }
        vendor_ids_by_name = [x.get("_id") for x in vendors_coll.find(name_query, {"_id": 1}) if x.get("_id")]

    category_ids_by_name = []
    if q and cats_coll is not None:
        category_ids_by_name = [
            x.get("_id")
            for x in cats_coll.find({"name": {"$regex": q, "$options": "i"}}, {"_id": 1})
            if x.get("_id")
        ]

    location_ids_by_name = []
    if q and locs_coll is not None:
        location_ids_by_name = [
            x.get("_id")
            for x in locs_coll.find({"name": {"$regex": q, "$options": "i"}}, {"_id": 1})
            if x.get("_id")
        ]

    parts_in_stock = []
    pagination = None
    parts_totals = {
        "inventory_cost": 0.0,
        "core_cost": 0.0,
    }

    # Фильтр статуса парта: active (по умолчанию) / inactive / all. Слитые
    # дубли (merged_into) не показываются ни в одном режиме.
    part_status = (request.args.get("status") or "active").strip().lower()
    if part_status not in ("active", "inactive", "all"):
        part_status = "active"

    # Фильтр по минимальному остатку: all / below (ниже минимума) / near
    # (ниже ИЛИ близко к минимуму — всё, что подсвечено в списке).
    stock_level = (request.args.get("stock_level") or "all").strip().lower()
    if stock_level not in STOCK_LEVELS:
        stock_level = "all"
    stock_counts = {"below": 0, "near": 0, "highlighted": 0}

    if active_tab == "parts":
        if part_status == "inactive":
            parts_query = {"shop_id": shop["_id"], "is_active": False, **ORDERABLE_PART_FILTER}
        elif part_status == "all":
            parts_query = {"shop_id": shop["_id"], **ORDERABLE_PART_FILTER}
        else:
            parts_query = {"shop_id": shop["_id"], "is_active": True}
        parts_search_filter = build_regex_search_filter(
            q,
            text_fields=["part_number", "description", "reference", "search_terms"],
            numeric_fields=["in_stock", "average_cost"],
            object_id_fields=["_id", "vendor_id", "category_id", "location_id", "shop_id", "tenant_id"],
        )
        if q:
            extra = []
            if vendor_ids_by_name:
                extra.append({"vendor_id": {"$in": vendor_ids_by_name}})
            if category_ids_by_name:
                extra.append({"category_id": {"$in": category_ids_by_name}})
            if location_ids_by_name:
                extra.append({"location_id": {"$in": location_ids_by_name}})

            if parts_search_filter and extra:
                parts_query = {"$and": [parts_query, {"$or": [parts_search_filter, *extra]}]}
            elif parts_search_filter:
                parts_query = {"$and": [parts_query, parts_search_filter]}
            elif extra:
                parts_query = {"$and": [parts_query, {"$or": extra}]}

        # Сколько партов ниже / близко к минимуму в текущей выборке (статус +
        # поиск) — сводка над таблицей. "near"-фильтр считает всё подсвеченное,
        # поэтому «близко» = подсвеченные минус «ниже».
        below_count = parts_coll.count_documents({"$and": [parts_query, stock_level_filter("below")]})
        highlighted_count = parts_coll.count_documents({"$and": [parts_query, stock_level_filter("near")]})
        stock_counts = {
            "below": int(below_count),
            "near": int(max(0, highlighted_count - below_count)),
            "highlighted": int(highlighted_count),
        }
        # Сам фильтр списка: без ограничения in_stock > 0 — парт ниже
        # минимума часто с нулевым остатком.
        level_filter = stock_level_filter(stock_level)
        if level_filter:
            parts_query = {"$and": [parts_query, level_filter]}

        if not export_fmt:
            parts_totals = _get_parts_inventory_totals(parts_coll, parts_query)

        parts_in_stock, pagination = paginate_find(
            parts_coll,
            parts_query,
            get_sort_params(request.args, [("part_number", 1), ("description", 1), ("created_at", -1)], ["part_number", "description", "reference", "in_stock", "average_cost", "last_price", "created_at"]),
            parts_page_num,
            parts_per_page,
            projection=list_export.PART_EXPORT_PROJECTION if export_fmt else None,
        )

    # 2) Reference lists for modal selects
    vendors = []
    categories = []
    locations = []
    # В файле справочники нужны только вкладке Parts — именами в её строках.
    load_reference_lists = not export_fmt or active_tab == "parts"

    if vendors_coll is not None and load_reference_lists:
        vendors = list(
            vendors_coll.find({"is_active": {"$ne": False}})
            .sort([("name", 1), ("company_name", 1), ("created_at", -1)])
        )

    if cats_coll is not None and load_reference_lists:
        categories = list(
            cats_coll.find({"is_active": {"$ne": False}})
            .sort([("name", 1), ("created_at", -1)])
        )

    if locs_coll is not None and load_reference_lists:
        # Дерево локаций: name = полный путь ("Warehouse › Rack › Bin"),
        # depth — для отступов в select'ах.
        locations = [
            {"_id": item["oid"], "name": item["path"], "depth": item["depth"]}
            for item in flatten_location_tree(
                list(locs_coll.find({"is_active": {"$ne": False}}))
            )
        ]

    # 3) Make lookup maps for showing names in the table
    vendor_map = {v["_id"]: _name_from_doc(v) for v in vendors if v.get("_id")}
    category_map = {c["_id"]: _name_from_doc(c) for c in categories if c.get("_id")}
    location_map = {l["_id"]: _name_from_doc(l) for l in locations if l.get("_id")}

    # Раскладка остатков по локациям для страницы (одним запросом на все парты)
    stock_rows_by_part = {}
    if active_tab == "parts" and parts_in_stock and parts_coll is not None:
        page_part_ids = [p["_id"] for p in parts_in_stock if p.get("_id")]
        if page_part_ids:
            for r in parts_coll.database.part_location_stock.find(
                {"shop_id": shop["_id"], "part_id": {"$in": page_part_ids}}
            ):
                stock_rows_by_part.setdefault(r.get("part_id"), []).append(r)

    if active_tab == "parts":
        for p in parts_in_stock:
            vid = p.get("vendor_id")
            cid = p.get("category_id")
            lid = p.get("location_id")

            # Единица измерения + состояние минимального остатка (бейдж,
            # подсветка строки, подсказка «near = up to N»).
            p.update(_part_stock_fields(p))
            p["near_limit"] = near_limit(p["min_stock"])

            if vid:
                p["vendor_name"] = vendor_map.get(vid) or ""
            if cid:
                p["category_name"] = category_map.get(cid) or ""
            if lid:
                p["location_name"] = location_map.get(lid) or ""

            # Раскладка по локациям: строки из part_location_stock; хвост
            # легаси-данных (без строк) виртуально относим к primary-локации.
            loc_agg = {}
            for r in stock_rows_by_part.get(p.get("_id")) or []:
                key = r.get("location_id")
                loc_agg[key] = loc_agg.get(key, 0) + int(r.get("qty") or 0)
            if not bool(p.get("do_not_track_inventory")):
                remainder = _parse_int(p.get("in_stock"), default=0) - sum(loc_agg.values())
                if remainder != 0:
                    loc_agg[lid] = loc_agg.get(lid, 0) + remainder
            breakdown = []
            for key, qty_val in loc_agg.items():
                if qty_val == 0 and len(loc_agg) > 1:
                    continue
                breakdown.append({
                    "name": (location_map.get(key) or "Deleted location") if key else "Unassigned",
                    "qty": int(qty_val),
                })
            breakdown.sort(key=lambda x: x["name"].lower())
            p["locations_breakdown"] = breakdown

            if export_fmt:
                continue  # edit_payload ниже — данные модалки правки, файлу не нужны

            misc_charges_safe = []
            for charge in (p.get("misc_charges") or []):
                if not isinstance(charge, dict):
                    continue
                misc_charges_safe.append(
                    {
                        "description": str(charge.get("description") or ""),
                        "price": float(_parse_float(charge.get("price"), default=0.0)),
                    }
                )

            p["edit_payload"] = {
                "part_number": str(p.get("part_number") or ""),
                "description": str(p.get("description") or ""),
                "reference": str(p.get("reference") or ""),
                "vendor_id": str(p.get("vendor_id")) if p.get("vendor_id") else "",
                "category_id": str(p.get("category_id")) if p.get("category_id") else "",
                "location_id": str(p.get("location_id")) if p.get("location_id") else "",
                "in_stock": int(_parse_int(p.get("in_stock"), default=0)),
                "average_cost": float(_parse_float(p.get("average_cost"), default=0.0)),
                "last_price": float(p["last_price"]) if p.get("last_price") is not None else None,
                "last_price_order_number": p.get("last_price_order_number"),
                "do_not_track_inventory": bool(p.get("do_not_track_inventory")),
                "has_selling_price": bool(p.get("has_selling_price")),
                "selling_price": float(_parse_float(p.get("selling_price"), default=0.0)),
                "core_has_charge": bool(p.get("core_has_charge")),
                "core_cost": float(_parse_float(p.get("core_cost"), default=0.0)),
                "misc_has_charge": bool(p.get("misc_has_charge")),
                "misc_charges": misc_charges_safe,
                "min_stock_enabled": bool(p.get("min_stock_enabled")),
                "min_stock": int(p.get("min_stock") or 0),
                "unit_of_measure": p.get("unit"),
            }

        # Кросс-референсы для видимых партов (одним запросом на страницу).
        page_groups = {p.get("interchange_group") for p in parts_in_stock if p.get("interchange_group")}
        if page_groups:
            members_by_group = {}
            for m in parts_coll.find(
                {
                    "shop_id": shop["_id"],
                    "interchange_group": {"$in": list(page_groups)},
                    "is_active": True,
                },
                {"part_number": 1, "interchange_group": 1},
            ):
                members_by_group.setdefault(m.get("interchange_group"), []).append(m)

            for p in parts_in_stock:
                group = p.get("interchange_group")
                if not group:
                    continue
                p["cross_ref_numbers"] = sorted(
                    str(m.get("part_number") or "")
                    for m in members_by_group.get(group, [])
                    if m.get("_id") != p.get("_id")
                )

        if export_fmt:
            return list_export.send_tab(export_fmt, "parts", parts_in_stock)

    last_order_id = session.get("last_parts_order_id")

    # Get orders list for Orders tab
    orders_list = []
    orders_pagination = None
    unconfirmed_orders_count = 0
    orders_totals = {
        "total": 0.0,
        "shop_supply": 0.0,
        "tools": 0.0,
        "utilities": 0.0,
        "another_service": 0.0,
    }
    if orders_coll is not None and active_tab == "orders":
        orders_query = {"shop_id": shop["_id"], "is_active": {"$ne": False}}

        if paid_status == "paid":
            orders_query["payment_status"] = "paid"
        elif paid_status == "unpaid":
            # Возвраты — кредит вендора, а не долг: в Unpaid им не место.
            orders_query["payment_status"] = {"$ne": "paid"}
            orders_query["is_return"] = {"$ne": True}
        elif paid_status == "returns":
            # Только возвраты вендору (кредиты).
            orders_query["is_return"] = True
        elif paid_status == "not_confirmed":
            # Заказы, созданные AI из почты и ещё не подтверждённые человеком.
            orders_query["needs_confirmation"] = True

        created_filter = _build_preferred_date_filter(
            "order_date",
            date_filters["created_from"],
            date_filters["created_to_exclusive"],
        )
        if created_filter:
            orders_query = {"$and": [orders_query, created_filter]}

        orders_search_filter = build_regex_search_filter(
            q,
            text_fields=["status", "vendor_bill"],
            numeric_fields=["order_number"],
            object_id_fields=["_id", "vendor_id", "shop_id", "tenant_id", "created_by", "updated_by"],
        )
        if q and vendor_ids_by_name:
            if orders_search_filter:
                orders_query = {
                    "$and": [
                        orders_query,
                        {"$or": [orders_search_filter, {"vendor_id": {"$in": vendor_ids_by_name}}]},
                    ]
                }
            else:
                orders_query = {"$and": [orders_query, {"vendor_id": {"$in": vendor_ids_by_name}}]}
        elif orders_search_filter:
            orders_query = {"$and": [orders_query, orders_search_filter]}

        if not export_fmt:
            orders_totals = _get_parts_orders_totals(orders_coll, orders_query)

        orders_rows, orders_pagination = paginate_find(
            orders_coll,
            orders_query,
            get_sort_params(request.args, [("order_date", -1), ("created_at", -1)], ["order_number", "status", "order_date", "created_at"]),
            orders_page_num,
            orders_per_page,
            # В файл уходят все страницы: заказ читается без полных позиций.
            projection=list_export.ORDER_EXPORT_PROJECTION if export_fmt else {
                "_id": 1,
                "vendor_id": 1,
                "order_number": 1,
                "status": 1,
                "vendor_bill": 1,
                "order_date": 1,
                "created_at": 1,
                "items": 1,
                "non_inventory_amounts": 1,
                "is_return": 1,
                "return_for_order_number": 1,
                "notes": 1,
                "work_order_id": 1,
                "work_order_number": 1,
                "needs_confirmation": 1,
                "unmatched_items": 1,
                "source": 1,
            },
        )

        if not export_fmt:
            unconfirmed_orders_count = count_unconfirmed_email_orders(orders_coll, shop["_id"])

        # Get vendor names for orders
        vendor_ids = [o.get("vendor_id") for o in orders_rows if o.get("vendor_id")]
        vendors_map = {}
        if vendor_ids and vendors_coll is not None:
            for v in vendors_coll.find({"_id": {"$in": vendor_ids}}):
                vendors_map[v.get("_id")] = _name_from_doc(v)
        
        order_ids = [o.get("_id") for o in orders_rows if o.get("_id")]
        paid_map = _build_parts_order_paid_map(payments_coll, order_ids) if payments_coll is not None else {}

        for order in orders_rows:
            is_return_row = bool(order.get("is_return"))
            paid_amount = paid_map.get(order.get("_id"), 0.0)
            if is_return_row:
                # Возврат — кредит вендора: в платёжном цикле не участвует.
                payment_summary = {
                    "payment_status": "credit",
                    "paid_amount": 0.0,
                    "remaining_balance": 0.0,
                }
            else:
                payment_summary = _build_parts_order_payment_summary(order, paid_amount)
            amounts = _parts_order_amounts(order)

            # Lookup current in_stock for each part in the order
            order_part_ids = [item.get("part_id") for item in (order.get("items") or []) if isinstance(item, dict) and item.get("part_id")]
            in_stock_map = {}
            if order_part_ids and parts_coll is not None:
                for p in parts_coll.find({"_id": {"$in": order_part_ids}}, {"in_stock": 1}):
                    in_stock_map[p["_id"]] = int(p.get("in_stock") or 0)

            order_items_inline = []
            for item in (order.get("items") or []):
                if not isinstance(item, dict):
                    continue
                part_id = item.get("part_id")
                order_items_inline.append(
                    {
                        "part_id": str(part_id) if part_id else "",
                        "part_number": str(item.get("part_number") or ""),
                        "description": str(item.get("description") or ""),
                        "quantity": int(_parse_int(item.get("quantity"), default=0)),
                        "price": float(_parse_float(item.get("price"), default=0.0)),
                        "in_stock": in_stock_map.get(part_id, 0),
                    }
                )

            non_inventory_inline = []
            for line in (order.get("non_inventory_amounts") or []):
                if not isinstance(line, dict):
                    continue
                non_inventory_inline.append(
                    {
                        "type": str(line.get("type") or "shop_supply").strip().lower(),
                        "description": str(line.get("description") or "").strip(),
                        "amount": float(_parse_float(line.get("amount"), default=0.0)),
                    }
                )

            orders_list.append({
                "id": str(order.get("_id")),
                "order_number": order.get("order_number"),
                "vendor_id": str(order.get("vendor_id")) if order.get("vendor_id") else "",
                "vendor": vendors_map.get(order.get("vendor_id")) or "-",
                "status": order.get("status") or "ordered",
                "vendor_bill": str(order.get("vendor_bill") or "").strip(),
                "items": order_items_inline,
                "non_inventory_amounts": non_inventory_inline,
                "payment_status": payment_summary.get("payment_status") or "unpaid",
                "paid_amount": float(payment_summary.get("paid_amount") or 0.0),
                "remaining_balance": float(payment_summary.get("remaining_balance") or 0.0),
                "items_count": len(order.get("items") or []),
                "total_amount": (-(amounts.get("total_amount") or 0.0)) if is_return_row else (amounts.get("total_amount") or 0.0),
                "created_at": _fmt_preferred_dt_label(order.get("order_date"), order.get("created_at")),
                "order_date": shop_date_input_value(order.get("order_date") or order.get("created_at"), default_today=True),
                "is_return": is_return_row,
                "return_for_order_number": order.get("return_for_order_number"),
                "notes": str(order.get("notes") or ""),
                "work_order_id": str(order.get("work_order_id")) if order.get("work_order_id") else "",
                "work_order_number": order.get("work_order_number"),
                "needs_confirmation": bool(order.get("needs_confirmation")),
                "unmatched_count": len([u for u in (order.get("unmatched_items") or []) if isinstance(u, dict)]),
                "source_from": str(((order.get("source") or {}).get("from_email")) or "") if isinstance(order.get("source"), dict) else "",
            })

        if export_fmt:
            return list_export.send_tab(export_fmt, "orders", orders_list)

    # Payments tab list
    payments_list = []
    payments_pagination = None
    payments_totals = {"payments_total": 0.0, "payments_count": 0}
    vendor_credits = []
    credits_totals = {"credits_count": 0, "credits_total": 0.0}
    if payments_coll is not None and orders_coll is not None and active_tab == "payments":
        payments_query = {"shop_id": shop["_id"], "is_active": True}

        created_filter = _build_preferred_date_filter(
            "payment_date",
            date_filters["created_from"],
            date_filters["created_to_exclusive"],
        )
        if created_filter:
            payments_query = {"$and": [payments_query, created_filter]}

        payments_search_filter = build_regex_search_filter(
            q,
            text_fields=["payment_method", "notes"],
            numeric_fields=["amount"],
            object_id_fields=["_id", "parts_order_id", "shop_id", "created_by"],
        )

        if q:
            order_base_query = {"shop_id": shop["_id"], "is_active": {"$ne": False}}
            order_search_filter = build_regex_search_filter(
                q,
                text_fields=["status", "payment_status", "vendor_bill"],
                numeric_fields=["order_number", "paid_amount", "remaining_balance"],
                object_id_fields=["_id", "vendor_id", "shop_id", "tenant_id"],
            )

            if vendor_ids_by_name and order_search_filter:
                order_query = {
                    "$and": [
                        order_base_query,
                        {"$or": [order_search_filter, {"vendor_id": {"$in": vendor_ids_by_name}}]},
                    ]
                }
            elif vendor_ids_by_name:
                order_query = {"$and": [order_base_query, {"vendor_id": {"$in": vendor_ids_by_name}}]}
            elif order_search_filter:
                order_query = {"$and": [order_base_query, order_search_filter]}
            else:
                order_query = order_base_query

            matched_order_ids = [
                row.get("_id") for row in orders_coll.find(order_query, {"_id": 1}) if row.get("_id")
            ]

            extra = []
            if matched_order_ids:
                extra.append({"parts_order_id": {"$in": matched_order_ids}})

            if payments_search_filter and extra:
                payments_query = {"$and": [payments_query, {"$or": [payments_search_filter, *extra]}]}
            elif payments_search_filter:
                payments_query = {"$and": [payments_query, payments_search_filter]}
            elif extra:
                payments_query = {"$and": [payments_query, {"$or": extra}]}
        elif payments_search_filter:
            payments_query = {"$and": [payments_query, payments_search_filter]}

        if not export_fmt:
            payments_totals = _get_parts_orders_payment_totals(payments_coll, payments_query)
        payment_rows, payments_pagination = paginate_find(
            payments_coll,
            payments_query,
            get_sort_params(request.args, [("payment_date", -1), ("created_at", -1)], ["amount", "payment_method", "payment_date", "created_at"]),
            payments_page_num,
            payments_per_page,
        )

        order_ids = [x.get("parts_order_id") for x in payment_rows if x.get("parts_order_id")]
        orders_map = {}
        vendor_ids = []
        if order_ids:
            for row in orders_coll.find(
                {"_id": {"$in": order_ids}, "shop_id": shop["_id"]},
                {"order_number": 1, "vendor_id": 1, "status": 1},
            ):
                oid = row.get("_id")
                if not oid:
                    continue
                orders_map[oid] = row
                if row.get("vendor_id"):
                    vendor_ids.append(row.get("vendor_id"))

        vendors_map_for_payments = {}
        if vendor_ids and vendors_coll is not None:
            for row in vendors_coll.find({"_id": {"$in": vendor_ids}}):
                vendors_map_for_payments[row.get("_id")] = _name_from_doc(row)

        for pay in payment_rows:
            order_row = orders_map.get(pay.get("parts_order_id")) or {}
            vendor_name = vendors_map_for_payments.get(order_row.get("vendor_id")) or "-"
            payments_list.append(
                {
                    "id": str(pay.get("_id")),
                    "parts_order_id": str(pay.get("parts_order_id")) if pay.get("parts_order_id") else "",
                    "order_number": order_row.get("order_number") or "-",
                    "order_status": str(order_row.get("status") or "ordered"),
                    "vendor": vendor_name,
                    "amount": float(_parse_float(pay.get("amount"), default=0.0)),
                    "payment_method": str(pay.get("payment_method") or "cash"),
                    "notes": str(pay.get("notes") or ""),
                    "created_at": _fmt_preferred_dt_label(pay.get("payment_date"), pay.get("created_at")),
                }
            )

        # Файл — таблица платежей; справочный блок «Vendor credits» ниже в него
        # не входит (возвраты выгружаются со вкладок Parts Orders и Cores Returns).
        if export_fmt:
            return list_export.send_tab(export_fmt, "payments", payments_list)

        # ── Кредиты вендоров: возвраты запчастей и коров. Деньги, которые
        # должны вернуться нам. Только отображение: в Payments Total и в
        # балансы вендоров не входят (баланс не должен уходить в минус).
        from datetime import datetime as _dt

        credit_epoch = _dt(1970, 1, 1)

        ret_query = {"shop_id": shop["_id"], "is_return": True, "is_active": {"$ne": False}}
        ret_date_filter = _build_preferred_date_filter(
            "order_date", date_filters["created_from"], date_filters["created_to_exclusive"])
        if ret_date_filter:
            ret_query = {"$and": [ret_query, ret_date_filter]}
        ret_search = build_regex_search_filter(
            q,
            text_fields=["vendor_bill", "notes"],
            numeric_fields=["order_number", "return_for_order_number", "credit_total"],
            object_id_fields=["_id", "vendor_id"],
        )
        if q and vendor_ids_by_name:
            ors = [{"vendor_id": {"$in": vendor_ids_by_name}}]
            if ret_search:
                ors.append(ret_search)
            ret_query = {"$and": [ret_query, {"$or": ors}]}
        elif ret_search:
            ret_query = {"$and": [ret_query, ret_search]}

        parts_return_rows = list(
            orders_coll.find(ret_query).sort([("order_date", -1), ("created_at", -1)]).limit(300)
        )
        ret_vendor_names = {}
        ret_vendor_ids = [r["vendor_id"] for r in parts_return_rows if r.get("vendor_id")]
        if ret_vendor_ids and vendors_coll is not None:
            for row in vendors_coll.find({"_id": {"$in": ret_vendor_ids}}):
                ret_vendor_names[row["_id"]] = _name_from_doc(row)

        for r in parts_return_rows:
            ref = f"R-{r.get('order_number') or '-'}"
            if r.get("return_for_order_number"):
                ref += f" (order #{r['return_for_order_number']})"
            vendor_credits.append({
                "kind": "parts_return",
                "label": "Parts return",
                "ref": ref,
                "vendor": ret_vendor_names.get(r.get("vendor_id")) or "-",
                "amount": float(r.get("credit_total") or 0),
                "notes": str(r.get("notes") or ""),
                "date_label": _fmt_preferred_dt_label(r.get("order_date"), r.get("created_at")),
                "_sort": r.get("order_date") or r.get("created_at") or credit_epoch,
            })

        core_returns_coll = parts_coll.database.core_returns
        core_ret_query = {"shop_id": shop["_id"], "is_active": {"$ne": False}}
        core_date_filter = _build_preferred_date_filter(
            "returned_at", date_filters["created_from"], date_filters["created_to_exclusive"])
        if core_date_filter:
            core_ret_query = {"$and": [core_ret_query, core_date_filter]}
        core_search = build_regex_search_filter(
            q,
            text_fields=["part_number", "description", "vendor_name", "notes"],
            numeric_fields=["quantity", "core_cost", "credit_total"],
            object_id_fields=["_id", "part_id", "core_id", "vendor_id"],
        )
        if core_search:
            core_ret_query = {"$and": [core_ret_query, core_search]}

        for r in core_returns_coll.find(core_ret_query).sort(
            [("returned_at", -1), ("created_at", -1)]
        ).limit(300):
            vendor_credits.append({
                "kind": "core_return",
                "label": "Core return",
                "ref": f"{r.get('part_number') or '-'} × {int(r.get('quantity') or 0)}",
                "vendor": str(r.get("vendor_name") or "") or "-",
                "amount": float(r.get("credit_total") or 0),
                "notes": str(r.get("notes") or ""),
                "date_label": _fmt_preferred_dt_label(r.get("returned_at"), r.get("created_at")),
                "_sort": r.get("returned_at") or r.get("created_at") or credit_epoch,
            })

        vendor_credits.sort(key=lambda x: x["_sort"], reverse=True)
        credits_totals = {
            "credits_count": len(vendor_credits),
            "credits_total": round(sum(c["amount"] for c in vendor_credits), 2),
        }

    # Get cores list for Cores tab
    cores_list = []
    cores_pagination = None
    cores_coll = parts_coll.database.cores if parts_coll is not None else None
    if cores_coll is not None and active_tab == "cores":
        cores_query = {
            "shop_id": shop["_id"],
            "is_active": {"$ne": False},
            "quantity": {"$gt": 0},
        }
        cores_search_filter = build_regex_search_filter(
            q,
            text_fields=["part_number", "description"],
            numeric_fields=["quantity", "core_cost"],
            object_id_fields=["_id", "part_id", "shop_id", "tenant_id", "created_by", "updated_by"],
        )
        if cores_search_filter:
            cores_query = {"$and": [cores_query, cores_search_filter]}

        cores_rows, cores_pagination = paginate_find(
            cores_coll,
            cores_query,
            get_sort_params(request.args, [("part_number", 1), ("updated_at", -1)], ["part_number", "description", "core_cost", "quantity", "updated_at"]),
            cores_page_num,
            cores_per_page,
        )

        for core in cores_rows:
            cores_list.append(
                {
                    "id": str(core.get("_id")),
                    "part_id": str(core.get("part_id")) if core.get("part_id") else "",
                    "part_number": core.get("part_number") or "-",
                    "description": core.get("description") or "",
                    "core_cost": float(core.get("core_cost") or 0),
                    "quantity": int(core.get("quantity") or 0),
                    "updated_at": _fmt_dt_label(core.get("updated_at")),
                }
            )

        if export_fmt:
            return list_export.send_tab(export_fmt, "cores", cores_list)

    # Cores Returns tab: журнал возвратов ядер вендорам (core_returns).
    core_returns_list = []
    core_returns_pagination = None
    core_returns_totals = {"credit_total": 0.0, "returns_count": 0}
    returns_coll = parts_coll.database.core_returns if parts_coll is not None else None
    if returns_coll is not None and active_tab == "cores_returns":
        returns_query = {"shop_id": shop["_id"], "is_active": {"$ne": False}}

        returned_filter = _build_preferred_date_filter(
            "returned_at",
            date_filters["created_from"],
            date_filters["created_to_exclusive"],
        )
        if returned_filter:
            returns_query = {"$and": [returns_query, returned_filter]}

        returns_search_filter = build_regex_search_filter(
            q,
            text_fields=["part_number", "description", "vendor_name", "notes"],
            numeric_fields=["quantity", "core_cost", "credit_total"],
            object_id_fields=["_id", "part_id", "core_id", "vendor_id", "shop_id", "created_by"],
        )
        if returns_search_filter:
            returns_query = {"$and": [returns_query, returns_search_filter]}

        totals_rows = list(returns_coll.aggregate([
            {"$match": returns_query},
            {"$group": {
                "_id": None,
                "credit_total": {"$sum": {"$ifNull": ["$credit_total", 0]}},
                "returns_count": {"$sum": 1},
            }},
        ]))
        if totals_rows:
            core_returns_totals = {
                "credit_total": float(totals_rows[0].get("credit_total") or 0),
                "returns_count": int(totals_rows[0].get("returns_count") or 0),
            }

        returns_rows, core_returns_pagination = paginate_find(
            returns_coll,
            returns_query,
            get_sort_params(
                request.args,
                [("returned_at", -1), ("created_at", -1)],
                ["part_number", "quantity", "core_cost", "credit_total", "vendor_name", "returned_at"],
            ),
            core_returns_page_num,
            core_returns_per_page,
        )
        for ret in returns_rows:
            core_returns_list.append(
                {
                    "id": str(ret.get("_id")),
                    "part_number": ret.get("part_number") or "-",
                    "description": ret.get("description") or "",
                    "quantity": int(ret.get("quantity") or 0),
                    "core_cost": float(ret.get("core_cost") or 0),
                    "credit_total": float(ret.get("credit_total") or 0),
                    "vendor": ret.get("vendor_name") or "-",
                    "notes": ret.get("notes") or "",
                    "returned_at": _fmt_preferred_dt_label(ret.get("returned_at"), ret.get("created_at")),
                }
            )

        if export_fmt:
            return list_export.send_tab(export_fmt, "cores_returns", core_returns_list)

    # Stocktakes tab (инвентаризации)
    stocktakes_list = []
    stocktakes_pagination = None
    if active_tab == "stocktakes" and parts_coll is not None:
        st_page_num, st_per_page = table_export.list_pagination(
            request.args,
            default_per_page=20,
            max_per_page=100,
            page_key="stocktakes_page",
            per_page_key="stocktakes_per_page",
        )
        st_rows, stocktakes_pagination = paginate_find(
            parts_coll.database.stocktakes,
            {"shop_id": shop["_id"], "is_active": {"$ne": False}},
            [("created_at", -1)],
            st_page_num,
            st_per_page,
        )
        st_items_coll = parts_coll.database.stocktake_items
        for st in st_rows:
            counted_now = None
            if st.get("status") == "open":
                counted_now = st_items_coll.count_documents(
                    {"stocktake_id": st["_id"], "status": "counted"}
                )
            st_totals = st.get("totals") or {}
            st_scope = st.get("scope") or {}
            stocktakes_list.append({
                "id": str(st["_id"]),
                "number": st.get("number"),
                "name": st.get("name") or "",
                "status": st.get("status") or "open",
                "scope_location": st_scope.get("location_path") or "",
                "scope_category": st_scope.get("category_name") or "",
                "items_total": int(st.get("items_total") or 0),
                "items_counted": int(
                    counted_now if counted_now is not None else (st_totals.get("items_counted") or 0)
                ),
                "items_adjusted": int(st_totals.get("items_adjusted") or 0),
                "shortage_value": float(st_totals.get("shortage_value") or 0.0),
                "overage_value": float(st_totals.get("overage_value") or 0.0),
                "created_label": format_date_mmddyyyy(st.get("created_at")),
            })

        if export_fmt:
            return list_export.send_tab(export_fmt, "stocktakes", stocktakes_list)

    # parts.view_costs: без него закупочные цены/себестоимость не уходят в
    # шаблон вовсе (edit_payload модалки, колонки, итоги).
    can_view_part_costs = has_permission("parts.view_costs")
    if not can_view_part_costs:
        for p in parts_in_stock:
            strip_part_cost_fields(p)
            if isinstance(p.get("edit_payload"), dict):
                strip_part_cost_fields(p["edit_payload"])
        parts_totals = {"inventory_cost": 0.0, "core_cost": 0.0}

    return _render_app_page(
        "public/parts.html",
        active_page="parts",
        active_tab=active_tab,
        q=q,
        part_status=part_status,
        stock_level=stock_level,
        stock_counts=stock_counts,
        part_units=part_unit_options(),
        can_view_part_costs=can_view_part_costs,
        parts=parts_in_stock,
        pagination=pagination,
        orders_pagination=orders_pagination,
        vendors=vendors,
        categories=categories,
        locations=locations,
        last_order_id=last_order_id,
        orders=orders_list,
        cores=cores_list,
        cores_pagination=cores_pagination,
        core_returns=core_returns_list,
        core_returns_pagination=core_returns_pagination,
        core_returns_totals=core_returns_totals,
        parts_totals=parts_totals,
        orders_totals=orders_totals,
        payments=payments_list,
        payments_pagination=payments_pagination,
        payments_totals=payments_totals,
        vendor_credits=vendor_credits,
        credits_totals=credits_totals,
        stocktakes=stocktakes_list,
        stocktakes_pagination=stocktakes_pagination,
        date_preset=date_preset,
        date_from=date_from,
        date_to=date_to,
        paid_status=paid_status,
        unconfirmed_orders_count=unconfirmed_orders_count,
        today_date_input_value=get_active_shop_today_iso(),
        sort_by=(request.args.get("sort_by") or "").strip(),
        sort_dir=(request.args.get("sort_dir") or "").strip(),
    )



@parts_bp.post("/create")
@login_required
@permission_required("parts.create")
def parts_create():
    """Форма «Add Part». Сама работа — в _parts_create_form; здесь только
    заявка на номер: двойной клик по Save шлёт два POST'а, оба не находят
    дубля и оба вставляют парт (так появлялись близнецы с одним номером и
    удвоенным остатком). Второй запрос получает понятное сообщение."""
    parts_coll, _vendors, _cats, _locs, _orders, shop, _master = _parts_collections()
    part_number = (request.form.get("part_number") or "").strip()
    if parts_coll is None or shop is None or not part_number:
        return _parts_create_form()  # сам скажет, чего не хватает
    with creation_claim(parts_coll.database, shop["_id"], "part", part_number) as owned:
        if not owned:
            flash(being_created_message("Part", part_number), "info")
            return redirect(url_for("parts.parts_page"))
        return _parts_create_form()


def _parts_create_form():
    """
    Добавление запчасти:
      part_number (required)
      description
      reference
      vendor_id (из vendors в этом shop DB)
      category_id (из parts_categories в этом shop DB)
      location_id (из parts_locations в этом shop DB)
      in_stock (int)
      average_cost (float)
    """
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or shop is None:
        flash("Shop database not configured for this shop.", "error")
        return redirect(url_for("parts.parts_page"))

    tenant_oid = _oid(session.get(SESSION_TENANT_ID))
    if not tenant_oid:
        flash("Tenant session missing. Please login again.", "error")
        session.clear()
        return redirect(url_for("main.index"))

    part_number = (request.form.get("part_number") or "").strip()
    description = (request.form.get("description") or "").strip()
    reference = (request.form.get("reference") or "").strip()

    vendor_id_raw = (request.form.get("vendor_id") or "").strip()
    category_id_raw = (request.form.get("category_id") or "").strip()
    location_id_raw = (request.form.get("location_id") or "").strip()

    in_stock_raw = (request.form.get("in_stock") or "").strip()
    avg_cost_raw = (request.form.get("average_cost") or "").strip()
    has_selling_price_raw = (request.form.get("has_selling_price") or "").strip()
    selling_price_raw = (request.form.get("selling_price") or "").strip()
    core_has_charge_raw = (request.form.get("core_has_charge") or "").strip()
    core_cost_raw = (request.form.get("core_cost") or "").strip()
    misc_has_charge_raw = (request.form.get("misc_has_charge") or "").strip()
    do_not_track_inventory_raw = (request.form.get("do_not_track_inventory") or "").strip()

    if not part_number:
        flash("Part number is required.", "error")
        return redirect(url_for("parts.parts_page"))

    existing = find_duplicate_part(parts_coll.database, shop["_id"], part_number)
    if existing:
        flash(duplicate_message("Part", existing.get("part_number"), existing), "error")
        return redirect(url_for("parts.parts_page"))

    in_stock = _parse_int(in_stock_raw, default=0)

    average_cost = _parse_float(avg_cost_raw, default=0.0)
    if average_cost < 0:
        flash("Average cost cannot be negative.", "error")
        return redirect(url_for("parts.parts_page"))

    has_selling_price = has_selling_price_raw == "1"
    selling_price = _parse_float(selling_price_raw, default=0.0)
    if has_selling_price and selling_price < 0:
        flash("Selling price cannot be negative.", "error")
        return redirect(url_for("parts.parts_page"))

    core_has_charge = core_has_charge_raw == "1"
    core_cost = _parse_float(core_cost_raw, default=0.0)
    if core_has_charge and core_cost < 0:
        flash("Core cost cannot be negative.", "error")
        return redirect(url_for("parts.parts_page"))

    misc_has_charge = misc_has_charge_raw == "1"
    do_not_track_inventory = do_not_track_inventory_raw == "1"

    if not do_not_track_inventory and in_stock < 0:
        flash("In stock cannot be negative.", "error")
        return redirect(url_for("parts.parts_page"))

    # Минимальный остаток + единица измерения (ошибка — как у остальных
    # полей формы: flash и назад на список).
    stock_settings, err = _parse_part_stock_settings(request.form.get, do_not_track_inventory)
    if err:
        flash(err, "error")
        return redirect(url_for("parts.parts_page"))

    # Do-not-track parts cannot have core charge.
    if do_not_track_inventory:
        core_has_charge = False
        core_cost = 0.0
    misc_charges = []
    if misc_has_charge:
        import re

        misc_re = re.compile(r"^misc_charges\[(\d+)\]\[(description|price|taxable)\]$")
        misc_map: dict[int, dict] = {}

        for key, val in request.form.items():
            m = misc_re.match(key)
            if not m:
                continue

            idx = int(m.group(1))
            field = m.group(2)
            item = misc_map.setdefault(idx, {})

            if field == "description":
                item["description"] = (val or "").strip()
            elif field == "price":
                item["price"] = (val or "").strip()
            elif field == "taxable":
                item["taxable"] = (val or "").strip()

        # Одно правило с JSON-роутами (_parse_misc_charges_json): описание
        # обязательно; строка, где ничего не введено, игнорируется; цена без
        # описания — ошибка, как у остальных полей формы.
        for idx in sorted(misc_map.keys()):
            item = misc_map[idx]
            desc = (item.get("description") or "").strip()
            price_raw = (item.get("price") or "").strip()
            if not (desc or price_raw):
                continue
            if not desc:
                flash(MISC_DESC_REQUIRED, "error")
                return redirect(url_for("parts.parts_page"))

            price = _parse_float(price_raw, default=0.0)
            if price < 0:
                flash("Misc charge price cannot be negative.", "error")
                return redirect(url_for("parts.parts_page"))

            misc_charges.append({
                "description": desc,
                "price": float(price),
                "taxable": item.get("taxable", "") in ("1", "true", "on"),
            })

    # ✅ PyMongo Collection нельзя проверять через bool()
    vendor_oid, err = (
        _validate_ref(vendors_coll, vendor_id_raw, "Vendor")
        if vendors_coll is not None
        else (None, None)
    )
    if err:
        flash(err, "error")
        return redirect(url_for("parts.parts_page"))

    category_oid, err = (
        _validate_ref(cats_coll, category_id_raw, "Category")
        if cats_coll is not None
        else (None, None)
    )
    if err:
        flash(err, "error")
        return redirect(url_for("parts.parts_page"))

    location_oid, err = (
        _validate_ref(locs_coll, location_id_raw, "Location")
        if locs_coll is not None
        else (None, None)
    )
    if err:
        flash(err, "error")
        return redirect(url_for("parts.parts_page"))

    now = utcnow()
    user_oid = _oid(session.get(SESSION_USER_ID))
    order_date = shop_local_date_to_utc(request.form.get("order_date"), default_today=True)

    doc = {
        "part_number": part_number,
        "description": description or None,
        "reference": reference or None,
        "search_terms": build_parts_search_terms(part_number, description, reference),

        "vendor_id": vendor_oid,
        "category_id": category_oid,
        "location_id": location_oid,

        "do_not_track_inventory": bool(do_not_track_inventory),
        **stock_settings,
        "average_cost": float(average_cost),
        "has_selling_price": bool(has_selling_price),
        "selling_price": float(selling_price) if has_selling_price else None,
        "core_has_charge": bool(core_has_charge),
        "core_cost": float(core_cost) if core_has_charge else None,
        "misc_has_charge": bool(misc_has_charge),
        "misc_charges": misc_charges if misc_has_charge else [],

        "is_active": True,

        "created_at": now,
        "updated_at": now,
        "created_by": user_oid,
        "updated_by": user_oid,
        "deactivated_at": None,
        "deactivated_by": None,

        "shop_id": shop["_id"],
        "tenant_id": tenant_oid,
    }

    if not do_not_track_inventory:
        doc["in_stock"] = 0

    res = parts_coll.insert_one(doc)
    audit_log.log_event("create", "part", res.inserted_id, label=audit_log.part_label(doc),
                        details={"part_number": doc.get("part_number"), "in_stock": doc.get("in_stock"), "average_cost": doc.get("average_cost"),
                                 "min_stock": doc["min_stock"] if doc["min_stock_enabled"] else None,
                                 "unit_of_measure": doc["unit_of_measure"]})

    # Стартовый остаток проводим через сервис остатков: строка локации + движение.
    if not do_not_track_inventory and in_stock:
        apply_stock_change(
            parts_coll.database, shop["_id"], res.inserted_id, in_stock, "initial",
            user_id=user_oid,
        )

    flash("Part created successfully.", "success")
    return redirect(url_for("parts.parts_page"))


MISC_DESC_REQUIRED = "Misc charge description is required."


def _parse_misc_charges_json(raw):
    """Misc charges из JSON-payload'а (список {description, price, taxable})
    — одно правило с формой parts_create: описание обязательно; строка, где
    не введено ни описание, ни цена, игнорируется; цена без описания и
    отрицательная цена — ошибка. Возвращает (список, ошибка | None)."""
    if not isinstance(raw, list):
        return [], "Invalid misc charges"
    charges = []
    for ch in raw:
        if not isinstance(ch, dict):
            continue
        desc = str(ch.get("description") or "").strip()
        price_value = ch.get("price")
        price_raw = "" if price_value is None else str(price_value).strip()
        if not desc and not price_raw:
            continue
        if not desc:
            return [], MISC_DESC_REQUIRED
        price = _parse_float(price_raw, default=0.0)
        if price < 0:
            return [], "Misc charge price cannot be negative."
        charges.append({
            "description": desc,
            "price": float(price),
            "taxable": bool(ch.get("taxable", True)),
        })
    return charges, None


@parts_bp.post("/api/create")
@login_required
@permission_required("parts.create")
def parts_api_create():
    """AJAX-создание парта (модалка парт-ордера «Create & Add»). Как и форма,
    обёрнуто в заявку на номер — см. parts_create."""
    data = request.get_json(silent=True)
    return _parts_api_create_claimed(data if isinstance(data, dict) else {})


def _parts_api_create_claimed(data: dict):
    """Создание парта из JSON под заявкой на номер (двойной клик → один парт)."""
    parts_coll, _vendors, _cats, _locs, _orders, shop, _master = _parts_collections()
    part_number = str(data.get("part_number") or "").strip()
    if parts_coll is None or shop is None or not part_number:
        return _parts_api_create(data)  # сам ответит 400 с причиной
    with creation_claim(parts_coll.database, shop["_id"], "part", part_number) as owned:
        if not owned:
            return jsonify({"ok": False, "error": being_created_message("Part", part_number)}), 409
        return _parts_api_create(data)


def _parts_api_create(data: dict):
    """
    AJAX create part.
    Accepts JSON with part fields.
    Returns: { ok: true, part_id: "<oid>" }
    """
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop database not configured."}), 400

    tenant_oid = _oid(session.get(SESSION_TENANT_ID))
    if not tenant_oid:
        return jsonify({"ok": False, "error": "Tenant session missing."}), 401

    part_number = str(data.get("part_number") or "").strip()
    if not part_number:
        return jsonify({"ok": False, "error": "Part number is required."}), 400

    existing = find_duplicate_part(parts_coll.database, shop["_id"], part_number)
    if existing:
        return jsonify({
            "ok": False,
            "error": duplicate_message("Part", existing.get("part_number"), existing),
        }), 409

    description = str(data.get("description") or "").strip()
    reference = str(data.get("reference") or "").strip()
    vendor_id_raw = str(data.get("vendor_id") or "").strip()
    category_id_raw = str(data.get("category_id") or "").strip()
    location_id_raw = str(data.get("location_id") or "").strip()

    # Та же форма «Create new part», что и POST /parts/create (parts_create):
    # из модалки парт-ордера (Create & Add) она уходит сюда JSON'ом, поэтому
    # проверки и документ должны совпадать с формой один в один. Поля,
    # которых в payload нет (старые клиенты), получают прежние дефолты.
    in_stock = _parse_int(data.get("in_stock"), default=0)

    average_cost = _parse_float(data.get("average_cost"), default=0.0)
    if average_cost < 0:
        return jsonify({"ok": False, "error": "Average cost cannot be negative."}), 400

    has_selling_price = _flag(data.get("has_selling_price"))
    selling_price = _parse_float(data.get("selling_price"), default=0.0)
    if has_selling_price and selling_price < 0:
        return jsonify({"ok": False, "error": "Selling price cannot be negative."}), 400

    core_has_charge = _flag(data.get("core_has_charge"))
    core_cost = _parse_float(data.get("core_cost"), default=0.0)
    if core_has_charge and core_cost < 0:
        return jsonify({"ok": False, "error": "Core cost cannot be negative."}), 400

    misc_has_charge = _flag(data.get("misc_has_charge"))
    do_not_track = _flag(data.get("do_not_track_inventory"))

    if not do_not_track and in_stock < 0:
        return jsonify({"ok": False, "error": "In stock cannot be negative."}), 400

    stock_settings, err = _parse_part_stock_settings(data.get, do_not_track)
    if err:
        return jsonify({"ok": False, "error": err}), 400

    # Без учёта склада у парта не бывает core charge (как в форме).
    if do_not_track:
        core_has_charge = False
        core_cost = 0.0

    # Misc charges — те же правила, что у формы и parts_api_update
    # (_parse_misc_charges_json): описание обязательно, пустые строки
    # игнорируются, цена без описания / отрицательная цена — 400.
    misc_charges = []
    if misc_has_charge:
        misc_charges, err = _parse_misc_charges_json(data.get("misc_charges", []) or [])
        if err:
            return jsonify({"ok": False, "error": err}), 400

    # Ссылки проверяем строго, как форма: неверный / чужой / неактивный
    # id — 400 с причиной, а не молчаливый None.
    vendor_oid, err = (
        _validate_ref(vendors_coll, vendor_id_raw, "Vendor")
        if vendors_coll is not None
        else (None, None)
    )
    if err:
        return jsonify({"ok": False, "error": err}), 400

    category_oid, err = (
        _validate_ref(cats_coll, category_id_raw, "Category")
        if cats_coll is not None
        else (None, None)
    )
    if err:
        return jsonify({"ok": False, "error": err}), 400

    location_oid, err = (
        _validate_ref(locs_coll, location_id_raw, "Location")
        if locs_coll is not None
        else (None, None)
    )
    if err:
        return jsonify({"ok": False, "error": err}), 400

    now = utcnow()
    user_oid = _oid(session.get(SESSION_USER_ID))

    doc = {
        "part_number": part_number,
        "description": description or None,
        "reference": reference or None,
        "search_terms": build_parts_search_terms(part_number, description, reference),
        "vendor_id": vendor_oid,
        "category_id": category_oid,
        "location_id": location_oid,
        "do_not_track_inventory": bool(do_not_track),
        **stock_settings,
        "average_cost": float(average_cost),
        "has_selling_price": bool(has_selling_price),
        "selling_price": float(selling_price) if has_selling_price else None,
        "core_has_charge": bool(core_has_charge),
        "core_cost": float(core_cost) if core_has_charge else None,
        "misc_has_charge": bool(misc_has_charge),
        "misc_charges": misc_charges if misc_has_charge else [],
        "is_active": True,
        "created_at": now,
        "updated_at": now,
        "created_by": user_oid,
        "updated_by": user_oid,
        "deactivated_at": None,
        "deactivated_by": None,
        "shop_id": shop["_id"],
        "tenant_id": tenant_oid,
    }
    if not do_not_track:
        doc["in_stock"] = 0

    res = parts_coll.insert_one(doc)
    audit_log.log_event("create", "part", res.inserted_id, label=audit_log.part_label(doc),
                        details={"part_number": doc.get("part_number"), "in_stock": doc.get("in_stock"), "average_cost": doc.get("average_cost"),
                                 "min_stock": doc["min_stock"] if doc["min_stock_enabled"] else None,
                                 "unit_of_measure": doc["unit_of_measure"]})

    if not do_not_track and in_stock:
        apply_stock_change(
            parts_coll.database, shop["_id"], res.inserted_id, in_stock, "initial",
            user_id=user_oid,
        )

    return jsonify({"ok": True, "part_id": str(res.inserted_id)})


@parts_bp.get("/api/search")
@login_required
@permission_required_any("parts.view", "work_orders.view_costs")
def parts_api_search():
    """
    Search parts for dropdown/autocomplete.
    Query params:
      q: search string
      limit: optional (default 30, max 60)

    Returns: { ok: true, items: [{id, part_number, description, average_cost, vendor_id}] }
    """
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or shop is None:
        return {"ok": False, "error": "Shop database not configured."}, 400

    q = (request.args.get("q") or "").strip()
    limit = _parse_int(request.args.get("limit") or "30", default=30)
    if limit <= 0:
        limit = 30
    if limit > 60:
        limit = 60

    # Если пустой запрос — не грузим базу
    if not q:
        return {"ok": True, "items": []}

    import re

    normalized_query, query_tokens = build_query_tokens(q)
    if not normalized_query:
        return {"ok": True, "items": []}

    # include_inactive=1 — только для модалки парт-ордера: неактивный парт
    # можно положить в заказ, и заказ его реактивирует. Слитые дубли
    # (merged_into) не ищутся никогда.
    include_inactive = str(request.args.get("include_inactive") or "").strip().lower() in ("1", "true", "yes")
    active_filter = dict(ORDERABLE_PART_FILTER) if include_inactive else {"is_active": True}

    query_filter = {
        "shop_id": shop["_id"],
        **active_filter,
    }
    if len(query_tokens) <= 1:
        query_filter["search_terms"] = normalized_query
    else:
        query_filter["search_terms"] = {"$all": query_tokens}

    projection = {
        "part_number": 1,
        "description": 1,
        "reference": 1,
        "average_cost": 1,
        "in_stock": 1,
        "vendor_id": 1,
        "has_selling_price": 1,
        "selling_price": 1,
        "core_has_charge": 1,
        "core_cost": 1,
        "is_active": 1,
        "last_price": 1,
        "do_not_track_inventory": 1,
        "min_stock_enabled": 1,
        "min_stock": 1,
        "unit_of_measure": 1,
    }

    def _serialize_item(p):
        stock_fields = _part_stock_fields(p)
        return {
            "id": str(p["_id"]),
            "part_number": p.get("part_number") or "",
            "description": p.get("description") or "",
            "average_cost": float(p.get("average_cost") or 0.0),
            # Цена последнего заказа — дефолт для строки парт-ордера (None — заказов не было).
            "last_price": float(p["last_price"]) if p.get("last_price") is not None else None,
            "in_stock": int(p.get("in_stock") or 0),
            "do_not_track_inventory": bool(p.get("do_not_track_inventory")),
            "vendor_id": str(p["vendor_id"]) if p.get("vendor_id") else "",
            "has_selling_price": bool(p.get("has_selling_price")),
            "selling_price": float(p.get("selling_price") or 0.0),
            "core_has_charge": bool(p.get("core_has_charge", False)),
            "core_cost": float(p.get("core_cost") or 0.0),
            "is_active": p.get("is_active") is not False,
            # Единица измерения и минимальный остаток: модалка заказа партов
            # показывает "12 gal" и пометку below/near min в подсказке поиска.
            "unit": stock_fields["unit"],
            "unit_short": stock_fields["unit_short"],
            "min_stock_enabled": stock_fields["min_stock_enabled"],
            "min_stock": stock_fields["min_stock"],
            "stock_state": stock_fields["stock_state"],
        }

    fetch_limit = min(300, max(50, limit * 6))
    cursor = (
        parts_coll.find(query_filter, projection)
        .sort([("part_number", 1)])
        .limit(fetch_limit)
    )

    items = []
    seen_ids = set()
    for p in cursor:
        if not part_matches_query(
            normalized_query,
            p.get("part_number"),
            p.get("description"),
            p.get("reference"),
        ):
            continue

        part_id = p.get("_id")
        if part_id in seen_ids:
            continue
        seen_ids.add(part_id)

        items.append(_serialize_item(p))

        if len(items) >= limit:
            break

    if len(items) < limit:
        contains = re.escape(q)
        fallback_filter = {
            "shop_id": shop["_id"],
            **active_filter,
            "search_terms": {"$exists": False},
            "$or": [
                {"part_number": {"$regex": contains, "$options": "i"}},
                {"description": {"$regex": contains, "$options": "i"}},
                {"reference": {"$regex": contains, "$options": "i"}},
            ],
        }

        fallback_cursor = (
            parts_coll.find(fallback_filter, projection)
            .sort([("part_number", 1)])
            .limit(fetch_limit)
        )

        for p in fallback_cursor:
            if not part_matches_query(
                normalized_query,
                p.get("part_number"),
                p.get("description"),
                p.get("reference"),
            ):
                continue

            part_id = p.get("_id")
            if part_id in seen_ids:
                continue
            seen_ids.add(part_id)

            items.append(_serialize_item(p))

            if len(items) >= limit:
                break

    attach_alternates(parts_coll, shop["_id"], items, _serialize_item)

    if not has_permission("parts.view_costs"):
        for it in items:
            strip_part_cost_fields(it)
            for alt in it.get("alternates") or []:
                if isinstance(alt, dict):
                    strip_part_cost_fields(alt)

    return {"ok": True, "items": items}


@parts_bp.post("/api/orders/parse-invoice")
@login_required
@permission_required("parts_orders.create")
def parts_api_orders_parse_invoice():
    """
    Upload a vendor invoice (PDF or image) and use AI to extract vendor, items, etc.
    Returns JSON with parsed data + matching info from the database.
    """
    from app.utils.invoice_parser import parse_invoice

    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or vendors_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop database not configured."}), 400

    f = request.files.get("invoice")
    if not f or not f.filename:
        return jsonify({"ok": False, "error": "No file uploaded."}), 400

    allowed_types = {
        "application/pdf",
        "image/jpeg", "image/png", "image/gif", "image/webp",
        "image/bmp", "image/tiff",
    }
    ct = f.content_type or ""
    if ct not in allowed_types:
        return jsonify({"ok": False, "error": f"Unsupported file type: {ct}"}), 400

    file_bytes = f.read()
    if len(file_bytes) > 16 * 1024 * 1024:
        return jsonify({"ok": False, "error": "File too large (max 16 MB)."}), 400

    try:
        parsed = parse_invoice(file_bytes, ct)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception:
        import traceback
        traceback.print_exc()
        return jsonify({"ok": False, "error": "Failed to parse invoice. Please try again."}), 500

    # Match vendor by name (fuzzy)
    vendor_match = None
    vendor_name_parsed = parsed.get("vendor_name", "")
    if vendor_name_parsed:
        import re
        vendor_regex = re.escape(vendor_name_parsed)
        vendor_doc = vendors_coll.find_one({
            "shop_id": shop["_id"],
            "is_active": True,
            "name": {"$regex": vendor_regex, "$options": "i"},
        })
        if not vendor_doc:
            # Try partial match on words
            words = [w for w in vendor_name_parsed.split() if len(w) >= 3]
            if words:
                pattern = ".*".join(re.escape(w) for w in words[:3])
                vendor_doc = vendors_coll.find_one({
                    "shop_id": shop["_id"],
                    "is_active": True,
                    "name": {"$regex": pattern, "$options": "i"},
                })
        if vendor_doc:
            vendor_match = {
                "vendor_id": str(vendor_doc["_id"]),
                "vendor_name": vendor_doc.get("name", ""),
            }

    # Match parts by part_number
    items_with_matches = []
    for item in parsed.get("items", []):
        pn = item.get("part_number", "").strip()
        part_match = None
        if pn:
            # Неактивный парт тоже считается найденным: добавление в заказ
            # реактивирует его. Активный предпочтительнее при совпадении номера.
            part_doc = parts_coll.find_one(
                {
                    "shop_id": shop["_id"],
                    **ORDERABLE_PART_FILTER,
                    "part_number": {"$regex": f"^{_re_escape(pn)}$", "$options": "i"},
                },
                sort=[("is_active", -1)],
            )
            if part_doc:
                part_match = {
                    "part_id": str(part_doc["_id"]),
                    "part_number": part_doc.get("part_number", ""),
                    "description": part_doc.get("description", ""),
                    "in_stock": part_doc.get("in_stock", 0),
                    "average_cost": part_doc.get("average_cost", 0),
                    "last_price": float(part_doc["last_price"]) if part_doc.get("last_price") is not None else None,
                    "core_has_charge": bool(part_doc.get("core_has_charge", False)),
                    "core_cost": float(part_doc.get("core_cost") or 0.0),
                    "is_active": part_doc.get("is_active") is not False,
                }

        items_with_matches.append({
            **item,
            "matched_part": part_match,
        })

    return jsonify({
        "ok": True,
        "vendor_name": vendor_name_parsed,
        "vendor_match": vendor_match,
        "vendor_address": parsed.get("vendor_address", ""),
        "vendor_phone": parsed.get("vendor_phone", ""),
        "vendor_email": parsed.get("vendor_email", ""),
        "vendor_website": parsed.get("vendor_website", ""),
        "vendor_contact_first_name": parsed.get("vendor_contact_first_name", ""),
        "vendor_contact_last_name": parsed.get("vendor_contact_last_name", ""),
        "invoice_number": parsed.get("invoice_number", ""),
        "invoice_date": parsed.get("invoice_date", ""),
        "items": items_with_matches,
        "total": parsed.get("total", 0),
    })


def _re_escape(s: str) -> str:
    """Escape string for use in regex."""
    import re
    return re.escape(s)


@parts_bp.post("/api/orders/create")
@login_required
@permission_required("parts_orders.create")
def parts_api_orders_create():
    """
    AJAX create order.
    Accepts JSON:
      {
        "vendor_id": "<oid str>",
        "items": [
          {"part_id":"<oid str>", "quantity": 2, "price": 12.34},
          ...
        ]
      }

    Returns JSON:
      { "ok": true, "order_id": "<oid str>", "items_count": N }
    """
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or vendors_coll is None or orders_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop database not configured for this shop."}), 400

    tenant_oid = _oid(session.get(SESSION_TENANT_ID))
    if not tenant_oid:
        session.clear()
        return jsonify({"ok": False, "error": "Tenant session missing. Please login again."}), 401

    data = request.get_json(silent=True) or {}

    vendor_id_raw = (data.get("vendor_id") or "").strip()
    if not vendor_id_raw:
        return jsonify({"ok": False, "error": "Vendor is required."}), 400

    vendor_oid, err = _validate_ref(vendors_coll, vendor_id_raw, "Vendor")
    if err:
        return jsonify({"ok": False, "error": err}), 400

    items_in = data.get("items") or []
    if not isinstance(items_in, list):
        items_in = []

    non_inventory_amounts, non_inventory_err = _parse_non_inventory_amounts(data.get("non_inventory_amounts") or [])
    if non_inventory_err:
        return jsonify({"ok": False, "error": non_inventory_err}), 400

    items = []
    for it in items_in:
        pid = _oid((it.get("part_id") or "").strip())
        if not pid:
            continue

        qty = _parse_int(it.get("quantity"), default=0)
        price = _parse_float(it.get("price"), default=-1.0)

        if qty <= 0:
            continue
        if price < 0:
            return jsonify({"ok": False, "error": "Price cannot be negative."}), 400

        # Неактивный парт можно заказать — заказ его реактивирует (ниже).
        part = find_orderable_part(parts_coll, pid, shop_id=shop["_id"])
        if not part:
            continue

        # Per-unit core charge: included only if frontend toggle is on AND part has a core charge.
        include_core = bool(it.get("include_core"))
        core_charge = 0.0
        if include_core and bool(part.get("core_has_charge")):
            core_charge = max(0.0, _parse_float(part.get("core_cost"), default=0.0))

        items.append({
            "part_id": pid,
            "part_number": part.get("part_number"),
            "description": part.get("description"),
            "price": float(price),
            "quantity": int(qty),
            "core_charge": float(core_charge),
        })

    if not items and not non_inventory_amounts:
        return jsonify({"ok": False, "error": "No valid items in order."}), 400

    # Опциональная привязка заказа к work order (создание из страницы WO).
    work_order_oid = None
    work_order_number = None
    wo_raw = str(data.get("work_order_id") or "").strip()
    pending_raw = str(data.get("pending_work_order_id") or "").strip()
    if wo_raw:
        work_order_oid = _oid(wo_raw)
        wo_doc = orders_coll.database.work_orders.find_one(
            {"_id": work_order_oid, "shop_id": shop["_id"], "is_active": {"$ne": False}},
            {"wo_number": 1},
        ) if work_order_oid else None
        if not wo_doc:
            return jsonify({"ok": False, "error": "Work order not found."}), 400
        work_order_number = wo_doc.get("wo_number")
    elif pending_raw:
        # WO ещё не создан: заказ вешается на временный id страницы создания
        # (тот же pending_attachment_id, что и у вложений). При создании WO
        # create_work_order перепривяжет заказ на настоящий id и номер.
        work_order_oid = _oid(pending_raw)
        if not work_order_oid:
            return jsonify({"ok": False, "error": "Invalid pending work order id."}), 400

    now = utcnow()
    user_oid = _oid(session.get(SESSION_USER_ID))
    order_date = shop_local_date_to_utc(data.get("order_date"), default_today=True)

    # Get next order number
    shop_db = orders_coll.database
    order_number = _get_next_order_number(shop_db, shop["_id"])

    order_doc = {
        "work_order_id": work_order_oid,
        "work_order_number": work_order_number,
        "vendor_id": vendor_oid,
        "order_number": order_number,
        "vendor_bill": "",
        "items": items,
        "non_inventory_amounts": non_inventory_amounts,
        "status": "ordered",
        "order_date": order_date,
        "payment_status": "unpaid",
        "paid_amount": 0.0,
        "remaining_balance": float(_parts_order_amounts({"items": items, "non_inventory_amounts": non_inventory_amounts}).get("total_amount") or 0.0),
        "is_active": True,
        "created_at": now,
        "updated_at": now,
        "created_by": user_oid,
        "updated_by": user_oid,
        "shop_id": shop["_id"],
        "tenant_id": tenant_oid,
    }

    res = orders_coll.insert_one(order_doc)
    audit_log.log_event("create", "parts_order", res.inserted_id, label=audit_log.parts_order_label(order_doc),
                        details={"items": len(items), "total": order_doc.get("remaining_balance"),
                                 "work_order": work_order_number, "vendor_id": str(vendor_oid or "")})

    # Парт-ордер — единственный способ вернуть неактивный парт в оборот.
    reactivated = reactivate_parts_for_order(
        parts_coll, [it["part_id"] for it in items],
        order_id=res.inserted_id, order_number=order_number, user_id=user_oid, now=now,
    )
    # last_price партов = цена из последнего по дате заказа.
    refresh_last_price(orders_coll.database, shop["_id"], [it["part_id"] for it in items], now=now)

    return jsonify(
        {
            "ok": True,
            "order_id": str(res.inserted_id),
            "items_count": len(items),
            "non_inventory_count": len(non_inventory_amounts),
            "reactivated_parts": reactivated,
        }
    )

def _recalc_weighted_avg(old_qty: int, old_avg: float, add_qty: int, add_price: float) -> float:
    """Средняя себестоимость после прихода — см. services/costing.py
    (остаток ≤ 0 и нулевая средняя не усредняются)."""
    return weighted_average_cost(old_qty, old_avg, add_qty, add_price)


@parts_bp.get("/api/orders/<order_id>")
@login_required
@permission_required("parts_orders.view")
def parts_api_orders_get(order_id: str):
    """
    Get order details for editing.
    Returns JSON with order data.
    """
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if orders_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop database not configured for this shop."}), 400

    oid = _oid(order_id)
    if not oid:
        return jsonify({"ok": False, "error": "Invalid order id"}), 400

    order = orders_coll.find_one({"_id": oid, "shop_id": shop["_id"], "is_active": {"$ne": False}})
    if not order:
        return jsonify({"ok": False, "error": "Order not found"}), 404

    # Convert items for JSON serialization. Keep backward compatibility with
    # older docs where item keys can differ.
    items = []
    raw_items = order.get("items")
    if not isinstance(raw_items, list):
        raw_items = order.get("parts") if isinstance(order.get("parts"), list) else []

    part_ids = [item.get("part_id") for item in raw_items if isinstance(item, dict) and item.get("part_id")]
    
    # Fetch parts data to get core charge info
    parts_map = {}
    if part_ids and parts_coll is not None:
        parts_cursor = parts_coll.find(
            {"_id": {"$in": part_ids}},
            {"core_has_charge": 1, "core_cost": 1}
        )
        parts_map = {p["_id"]: p for p in parts_cursor}
    
    for item in raw_items:
        if isinstance(item, dict):
            part_id = item.get("part_id")
            part_data = parts_map.get(part_id, {}) if part_id else {}

            quantity = item.get("quantity") if item.get("quantity") is not None else item.get("qty")
            price = item.get("price") if item.get("price") is not None else item.get("cost")
            
            # Частичная приёмка: quantity = сколько приняли, ordered_quantity —
            # сколько заказывали (ключ есть только у изменённых строк).
            ordered_quantity = item.get("ordered_quantity")
            try:
                ordered_quantity = int(ordered_quantity) if ordered_quantity is not None else None
            except (TypeError, ValueError):
                ordered_quantity = None

            items.append({
                "part_id": str(part_id) if part_id else "",
                "part_number": item.get("part_number") or "",
                "description": item.get("description") or "",
                "quantity": quantity or 0,
                "ordered_quantity": ordered_quantity,
                "price": float(price or 0),
                "core_charge": float(_parse_float(item.get("core_charge"), default=0.0)),
                "core_has_charge": bool(part_data.get("core_has_charge", False)),
                "core_cost": float(part_data.get("core_cost") or 0.0),
            })

    payments_coll = orders_coll.database.parts_order_payments
    if order.get("is_return"):
        # Возврат — кредит вендора: платёжный цикл не применим.
        payment_summary = {
            "total_amount": -float(_parse_float(order.get("credit_total"), default=0.0)),
            "paid_amount": 0.0,
            "remaining_balance": 0.0,
            "payment_status": "credit",
        }
    else:
        paid_amount = _sum_active_order_payments(payments_coll, oid)
        payment_summary = _build_parts_order_payment_summary(order, paid_amount)

    vendor = (
        vendors_coll.find_one({"_id": order["vendor_id"]}, {"name": 1, "company_name": 1})
        if order.get("vendor_id") and vendors_coll is not None else None
    )
    return jsonify({
        "ok": True,
        "order": {
            "id": str(order.get("_id")),
            "order_number": order.get("order_number"),
            "vendor_id": str(order.get("vendor_id")) if order.get("vendor_id") else "",
            "vendor_name": _name_from_doc(vendor or {}),
            "status": order.get("status") or "ordered",
            "vendor_bill": str(order.get("vendor_bill") or "").strip(),
            "is_return": bool(order.get("is_return")),
            "return_for_order_number": order.get("return_for_order_number"),
            "credit_total": float(_parse_float(order.get("credit_total"), default=0.0)),
            "notes": str(order.get("notes") or ""),
            "needs_confirmation": bool(order.get("needs_confirmation")),
            "unmatched_items": serialize_email_order_unmatched(order),
            "source": serialize_email_order_source(order),
            "items": items,
            "non_inventory_amounts": [
                {
                    "type": str(x.get("type") or "shop_supply").strip().lower(),
                    "description": str(x.get("description") or "").strip(),
                    "amount": float(_parse_float(x.get("amount"), default=0.0)),
                }
                for x in (order.get("non_inventory_amounts") or [])
                if isinstance(x, dict)
            ],
            "payment_summary": payment_summary,
            "order_date": shop_date_input_value(order.get("order_date") or order.get("created_at"), default_today=True),
            "created_at": _fmt_dt_iso(order.get("created_at")),
            "received_at": _fmt_dt_iso(order.get("received_at")),
        }
    })


@parts_bp.route("/api/orders/<order_id>/update", methods=["POST", "PUT"])
@login_required
@permission_required("parts_orders.edit")
def parts_api_orders_update(order_id: str):
    """
    AJAX update order.
    Accepts JSON: { "vendor_id": "<oid str>", "items": [...] }
    У неподтверждённого заказа из почты ещё и "unmatched_items": строки письма,
    которые остались нерешёнными (без ключа — не меняются).
    Returns JSON: { "ok": true }
    """
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or vendors_coll is None or orders_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop database not configured for this shop."}), 400

    oid = _oid(order_id)
    if not oid:
        return jsonify({"ok": False, "error": "Invalid order id"}), 400

    # Get existing order
    order = orders_coll.find_one({"_id": oid, "shop_id": shop["_id"], "is_active": {"$ne": False}})
    if not order:
        return jsonify({"ok": False, "error": "Order not found"}), 404

    if order.get("is_return"):
        return jsonify({"ok": False, "error": "Return orders cannot be edited."}), 400

    # Don't allow updating received orders
    if str(order.get("status") or "").strip().lower() == "received":
        return jsonify({"ok": False, "error": "Cannot update received orders"}), 400

    data = request.get_json(silent=True) or {}

    vendor_id_raw = (data.get("vendor_id") or "").strip()
    if not vendor_id_raw:
        return jsonify({"ok": False, "error": "Vendor is required."}), 400

    vendor_oid, err = _validate_ref(vendors_coll, vendor_id_raw, "Vendor")
    if err:
        return jsonify({"ok": False, "error": err}), 400

    items_in = data.get("items") or []
    if not isinstance(items_in, list):
        items_in = []

    non_inventory_amounts, non_inventory_err = _parse_non_inventory_amounts(data.get("non_inventory_amounts") or [])
    if non_inventory_err:
        return jsonify({"ok": False, "error": non_inventory_err}), 400

    items = []
    for it in items_in:
        pid = _oid((it.get("part_id") or "").strip())
        if not pid:
            continue

        qty = _parse_int(it.get("quantity"), default=0)
        price = _parse_float(it.get("price"), default=-1.0)

        if qty <= 0:
            continue
        if price < 0:
            return jsonify({"ok": False, "error": "Price cannot be negative."}), 400

        part = find_orderable_part(parts_coll, pid, shop_id=shop["_id"])
        if not part:
            continue

        include_core = bool(it.get("include_core"))
        core_charge = 0.0
        if include_core and bool(part.get("core_has_charge")):
            core_charge = max(0.0, _parse_float(part.get("core_cost"), default=0.0))

        items.append({
            "part_id": pid,
            "part_number": part.get("part_number"),
            "description": part.get("description"),
            "price": float(price),
            "quantity": int(qty),
            "core_charge": float(core_charge),
        })

    if not items and not non_inventory_amounts:
        return jsonify({"ok": False, "error": "No valid items in order."}), 400

    payments_coll = orders_coll.database.parts_order_payments
    already_paid_amount = _sum_active_order_payments(payments_coll, oid)
    next_total_amount = _parts_order_amounts({"items": items, "non_inventory_amounts": non_inventory_amounts}).get("total_amount") or 0.0
    if float(already_paid_amount) - float(next_total_amount) > 0.01:
        return jsonify({
            "ok": False,
            "error": "Paid amount is greater than updated order total. Increase order total or remove payment first.",
        }), 400

    now = utcnow()
    user_oid = _oid(session.get(SESSION_USER_ID))
    order_date = shop_local_date_to_utc(data.get("order_date"), default_today=True)

    # Строки письма, которые в диалоге уже стали партами или supply, из заказа
    # уходят: иначе при следующем открытии их добавили бы второй раз.
    email_lines = {}
    if order.get("needs_confirmation") and "unmatched_items" in data:
        email_lines["unmatched_items"] = order_lines.clean_unmatched(data.get("unmatched_items"))

    # Update order
    orders_coll.update_one(
        {"_id": oid},
        {
            "$set": {
                "vendor_id": vendor_oid,
                "items": items,
                "non_inventory_amounts": non_inventory_amounts,
                **email_lines,
                "order_date": order_date,
                "updated_at": now,
                "updated_by": user_oid,
            }
        }
    )

    # Email-заказ до подтверждения парты не реактивирует — это сделает Confirm.
    if not order.get("needs_confirmation"):
        reactivate_parts_for_order(
            parts_coll, [it["part_id"] for it in items],
            order_id=oid, order_number=order.get("order_number"), user_id=user_oid, now=now,
        )
    # last_price пересчитывается и у убранных из заказа партов, и у оставшихся.
    refresh_last_price(
        orders_coll.database, shop["_id"],
        order_part_ids(order) + [it["part_id"] for it in items], now=now,
    )

    updated_order = orders_coll.find_one({"_id": oid})
    audit_log.log_event("update", "parts_order", oid, label=audit_log.parts_order_label(order),
                        changes=audit_log.diff_fields(order, updated_order or {}, audit_log.PARTS_ORDER_FIELDS)
                        + ([audit_log.change("items", len(order.get("items") or []), len(items), "items")]
                           if len(order.get("items") or []) != len(items) else []))
    _sync_parts_order_payment_state(orders_coll, payments_coll, updated_order or {}, user_oid, now)

    # Заказ из почты, пользователь выбрал другого вендора: автосозданный
    # вендор удаляется, отправитель запоминается за выбранным.
    vendor_changed_on_email_order(orders_coll.database, order, vendor_oid, actor_user_id=user_oid)

    return jsonify({"ok": True})


@parts_bp.post("/api/orders/<order_id>/payment")
@login_required
@permission_required("parts_orders.manage_payments")
def parts_api_orders_payment(order_id: str):
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if orders_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop database not configured for this shop."}), 400

    oid = _oid(order_id)
    if not oid:
        return jsonify({"ok": False, "error": "Invalid order id."}), 400

    order = orders_coll.find_one({"_id": oid, "shop_id": shop["_id"], "is_active": {"$ne": False}})
    if not order:
        return jsonify({"ok": False, "error": "Order not found."}), 404

    if order.get("is_return"):
        return jsonify({"ok": False, "error": "Returns are vendor credits — payments are not applicable."}), 400

    if order.get("needs_confirmation"):
        return jsonify({"ok": False, "error": "This order came from email and is not confirmed yet. Confirm it before recording payments."}), 400

    data = request.get_json(silent=True) or {}
    amount = _parse_float(data.get("amount"), default=-1.0)
    payment_method = str(data.get("payment_method") or "").strip() or "cash"
    notes = str(data.get("notes") or "").strip()
    # For received orders payment date is locked to active shop "today".
    if str(order.get("status") or "").strip().lower() == "received":
        payment_date = shop_local_date_to_utc(None, default_today=True)
    else:
        payment_date = shop_local_date_to_utc(data.get("payment_date"), default_today=True)

    if amount <= 0:
        return jsonify({"ok": False, "error": "invalid_amount"}), 400

    payments_coll = orders_coll.database.parts_order_payments
    paid_amount = _sum_active_order_payments(payments_coll, oid)
    summary = _build_parts_order_payment_summary(order, paid_amount)
    total_amount = float(summary.get("total_amount") or 0.0)

    next_paid_amount = float(paid_amount + amount)
    if next_paid_amount - total_amount > 0.01:
        return jsonify({
            "ok": False,
            "error": "overpayment",
            "message": f"Payment would exceed invoice total. Current balance: ${max(0.0, total_amount - paid_amount):.2f}",
        }), 400

    now = utcnow()
    user_oid = _oid(session.get(SESSION_USER_ID))

    doc = {
        "parts_order_id": oid,
        "shop_id": shop["_id"],
        "tenant_id": shop.get("tenant_id"),
        "amount": float(round(amount + 1e-12, 2)),
        "payment_method": payment_method,
        "notes": notes,
        "payment_date": payment_date,
        "is_active": True,
        "created_at": now,
        "created_by": user_oid,
    }
    result = payments_coll.insert_one(doc)
    payment_id = result.inserted_id
    audit_log.log_event("payment", "parts_order", oid, label=audit_log.parts_order_label(order),
                        summary=f"Payment ${doc['amount']:.2f} ({payment_method}) recorded for {audit_log.parts_order_label(order)}",
                        details={"amount": doc["amount"], "method": payment_method, "payment_id": str(payment_id)})

    # Reassign pending attachments to the real payment ID
    pending_att_id = _oid(data.get("pending_attachment_id"))
    if pending_att_id:
        shop_db = orders_coll.database
        shop_db.attachments.update_many(
            {"entity_id": pending_att_id},
            {"$set": {"entity_id": payment_id}},
        )

    refreshed_order = orders_coll.find_one({"_id": oid})
    _sync_parts_order_payment_state(orders_coll, payments_coll, refreshed_order or {}, user_oid, now)

    refreshed_paid_amount = _sum_active_order_payments(payments_coll, oid)
    refreshed_summary = _build_parts_order_payment_summary(refreshed_order or order, refreshed_paid_amount)

    return jsonify(
        {
            "ok": True,
            "payment_id": str(payment_id),
            "amount_paid": float(refreshed_summary.get("paid_amount") or 0.0),
            "remaining_balance": float(refreshed_summary.get("remaining_balance") or 0.0),
            "payment_status": refreshed_summary.get("payment_status") or "unpaid",
            "is_fully_paid": (refreshed_summary.get("payment_status") == "paid"),
        }
    )


@parts_bp.get("/api/orders/<order_id>/payments")
@login_required
@permission_required("parts_orders.view")
def parts_api_orders_payments(order_id: str):
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if orders_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop database not configured for this shop."}), 400

    oid = _oid(order_id)
    if not oid:
        return jsonify({"ok": False, "error": "Invalid order id."}), 400

    order = orders_coll.find_one({"_id": oid, "shop_id": shop["_id"], "is_active": {"$ne": False}})
    if not order:
        return jsonify({"ok": False, "error": "Order not found."}), 404

    payments_coll = orders_coll.database.parts_order_payments
    payments = list(
        payments_coll.find({"parts_order_id": oid, "is_active": True}).sort([("payment_date", -1), ("created_at", -1)])
    )

    paid_amount = _sum_active_order_payments(payments_coll, oid)
    summary = _build_parts_order_payment_summary(order, paid_amount)

    payment_list = [
        {
            "id": str(p.get("_id")),
            "amount": float(_parse_float(p.get("amount"), default=0.0)),
            "payment_method": str(p.get("payment_method") or "cash"),
            "notes": str(p.get("notes") or ""),
            "payment_date": _fmt_dt_iso(p.get("payment_date") or p.get("created_at")),
            "created_at": _fmt_dt_iso(p.get("created_at")),
        }
        for p in payments
    ]

    return jsonify(
        {
            "ok": True,
            "order_id": str(order.get("_id")),
            "order_number": order.get("order_number"),
            "order_status": str(order.get("status") or "ordered"),
            "order_date": _fmt_dt_iso(order.get("order_date") or order.get("created_at")),
            "created_at": _fmt_dt_iso(order.get("created_at")),
            "received_at": _fmt_dt_iso(order.get("received_at")),
            "grand_total": float(summary.get("total_amount") or 0.0),
            "paid_amount": float(summary.get("paid_amount") or 0.0),
            "remaining_balance": float(summary.get("remaining_balance") or 0.0),
            "payment_status": summary.get("payment_status") or "unpaid",
            "payments": payment_list,
        }
    )


@parts_bp.post("/api/payments/<payment_id>/delete")
@login_required
@permission_required("parts_orders.manage_payments")
def parts_api_delete_payment(payment_id: str):
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if orders_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop database not configured for this shop."}), 400

    pay_oid = _oid(payment_id)
    if not pay_oid:
        return jsonify({"ok": False, "error": "Invalid payment id."}), 400

    payments_coll = orders_coll.database.parts_order_payments
    payment = payments_coll.find_one({"_id": pay_oid, "shop_id": shop["_id"], "is_active": True})
    if not payment:
        return jsonify({"ok": False, "error": "Payment not found."}), 404

    order_oid = payment.get("parts_order_id")
    order = orders_coll.find_one({"_id": order_oid, "shop_id": shop["_id"], "is_active": {"$ne": False}})
    if not order:
        return jsonify({"ok": False, "error": "Order not found."}), 404

    now = utcnow()
    user_oid = _oid(session.get(SESSION_USER_ID))

    payments_coll.update_one(
        {"_id": pay_oid},
        {
            "$set": {
                "is_active": False,
                "deleted_at": now,
                "deleted_by": user_oid,
                "updated_at": now,
                "updated_by": user_oid,
            }
        },
    )

    audit_log.log_event("payment_delete", "parts_order", order_oid, label=audit_log.parts_order_label(order),
                        summary=f"Payment ${float(payment.get('amount') or 0):.2f} removed from {audit_log.parts_order_label(order)}",
                        details={"amount": payment.get("amount"), "payment_id": str(pay_oid)})
    refreshed_order = orders_coll.find_one({"_id": order_oid, "shop_id": shop["_id"], "is_active": {"$ne": False}}) or order
    _sync_parts_order_payment_state(orders_coll, payments_coll, refreshed_order or {}, user_oid, now)

    refreshed_paid_amount = _sum_active_order_payments(payments_coll, order_oid)
    refreshed_summary = _build_parts_order_payment_summary(refreshed_order or order, refreshed_paid_amount)

    return jsonify(
        {
            "ok": True,
            "payment_id": str(pay_oid),
            "parts_order_id": str(order_oid) if order_oid else "",
            "payment_status": refreshed_summary.get("payment_status") or "unpaid",
            "amount_paid": float(refreshed_summary.get("paid_amount") or 0.0),
            "remaining_balance": float(refreshed_summary.get("remaining_balance") or 0.0),
            "is_fully_paid": (refreshed_summary.get("payment_status") == "paid"),
        }
    )


@parts_bp.post("/api/cores/<core_id>/return")
@login_required
@permission_required("parts.edit")
def parts_api_core_return(core_id: str):
    """
    AJAX возврат ядер вендору: атомарно списывает quantity с документа в
    `cores` и пишет запись в журнал `core_returns` (вкладка Cores Returns).
    Body: { quantity: int, vendor_id?: str, notes?: str, returned_at?: "YYYY-MM-DD" }
    """
    from pymongo import ReturnDocument
    from app.blueprints.work_orders.services.common import round2
    from app.utils.mongo_tx import run_atomically

    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop database not configured for this shop."}), 400

    oid = _oid(core_id)
    if not oid:
        return jsonify({"ok": False, "error": "Invalid core id."}), 400

    data = request.get_json(silent=True) or {}
    try:
        qty = int(data.get("quantity") or 0)
    except (TypeError, ValueError):
        qty = 0
    if qty <= 0:
        return jsonify({"ok": False, "error": "Quantity must be a positive number."}), 400

    notes = str(data.get("notes") or "").strip()[:500]

    vendor_oid = None
    vendor_name = ""
    vendor_raw = (data.get("vendor_id") or "").strip() if isinstance(data.get("vendor_id"), str) else ""
    if vendor_raw:
        vendor_oid = _oid(vendor_raw)
        vendor = vendors_coll.find_one({"_id": vendor_oid, "shop_id": shop["_id"]}) if vendor_oid else None
        if not vendor:
            return jsonify({"ok": False, "error": "Vendor not found."}), 400
        vendor_name = vendor.get("name") or vendor.get("company_name") or ""

    returned_at = shop_local_date_to_utc(data.get("returned_at"), default_today=True)
    user_oid = _oid(str(session.get(SESSION_USER_ID) or ""))
    now = utcnow()

    shop_db = parts_coll.database
    client = get_mongo_client()

    def _apply(tx_session):
        # Гард quantity >= qty делает списание атомарным: параллельный
        # возврат того же ядра не уведёт остаток в минус.
        core_doc = shop_db.cores.find_one_and_update(
            {
                "_id": oid,
                "shop_id": shop["_id"],
                "is_active": {"$ne": False},
                "quantity": {"$gte": qty},
            },
            {"$inc": {"quantity": -qty},
             "$set": {"updated_at": now, "updated_by": user_oid}},
            return_document=ReturnDocument.AFTER,
            session=tx_session,
        )
        if not core_doc:
            return None

        core_cost = float(core_doc.get("core_cost") or 0)
        shop_db.core_returns.insert_one(
            {
                "shop_id": shop["_id"],
                "core_id": core_doc["_id"],
                "part_id": core_doc.get("part_id"),
                "part_number": core_doc.get("part_number") or "",
                "description": core_doc.get("description") or "",
                "quantity": qty,
                "core_cost": core_cost,
                "credit_total": round2(qty * core_cost),
                "vendor_id": vendor_oid,
                "vendor_name": vendor_name,
                "notes": notes,
                "returned_at": returned_at,
                "is_active": True,
                "created_at": now,
                "created_by": user_oid,
            },
            session=tx_session,
        )
        return core_doc

    core_doc = run_atomically(client, _apply)
    if not core_doc:
        return jsonify({"ok": False, "error": "Not enough cores on hand for this return."}), 400
    audit_log.log_event("return", "core", oid, label=audit_log.part_label(core_doc),
                        summary=f"Core returned to {vendor_name or 'vendor'}: {audit_log.part_label(core_doc)} x {qty}",
                        details={"qty": qty, "vendor_id": str(vendor_oid or ""), "remaining_quantity": core_doc.get("quantity")})

    return jsonify({
        "ok": True,
        "remaining_quantity": int(core_doc.get("quantity") or 0),
        "credit_total": round2(qty * float(core_doc.get("core_cost") or 0)),
    })


@parts_bp.post("/api/cores/<core_id>/quantity")
@login_required
@permission_required("parts.edit")
def parts_api_core_set_quantity(core_id: str):
    """Ручная правка количества коров на руках (повредили, потеряли, нашли).

    Это НЕ возврат вендору: кредит не создаётся, в Cores Returns не попадает —
    просто корректировка остатка коров.
    """
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop database not configured for this shop."}), 400

    core_oid = _oid(core_id)
    if not core_oid:
        return jsonify({"ok": False, "error": "Invalid core id."}), 400

    data = request.get_json(silent=True) or {}
    try:
        quantity = int(data.get("quantity"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Quantity must be a whole number."}), 400
    if quantity < 0:
        return jsonify({"ok": False, "error": "Quantity cannot be negative."}), 400

    from pymongo import ReturnDocument

    core_doc = parts_coll.database.cores.find_one_and_update(
        {"_id": core_oid, "shop_id": shop["_id"], "is_active": {"$ne": False}},
        {"$set": {
            "quantity": quantity,
            "updated_at": utcnow(),
            "updated_by": _oid(str(session.get(SESSION_USER_ID) or "")),
        }},
        return_document=ReturnDocument.AFTER,
    )
    if not core_doc:
        return jsonify({"ok": False, "error": "Core not found."}), 404

    audit_log.log_event("update", "core", core_oid, label=audit_log.part_label(core_doc),
                        summary=f"Core quantity set to {int(core_doc.get('quantity') or 0)} for {audit_log.part_label(core_doc)}")
    return jsonify({"ok": True, "quantity": int(core_doc.get("quantity") or 0)})


def _parse_received_quantity(value):
    """Фактически принятое количество из item_quantities: целое ≥ 0
    (int, целый float или строка вида "10"); булево / дробное /
    мусор → None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        return int(value) if value.is_integer() and value >= 0 else None
    if isinstance(value, str):
        try:
            parsed = int(value.strip())
        except ValueError:
            return None
        return parsed if parsed >= 0 else None
    return None


def _apply_received_quantities(items: list, item_quantities: dict):
    """Строки заказа после приёмки с фактическими количествами.

    item_quantities — {part_id_str: принято}. Строка, у которой принято
    отличается от заказанного, получает quantity = принято и
    ordered_quantity = заказанное (пишется один раз — при повторной приёмке
    после unreceive исходное заказанное количество сохраняется). Принято 0 —
    строка выкидывается из заказа. Ключи, которых нет среди строк,
    игнорируются; исходные dict'ы не мутируются.

    Возвращает (строки, изменения [{part_id, part_number, ordered, received}],
    part_id выкинутых строк).
    """
    adjusted = []
    changes = []
    dropped = []
    for it in items:
        if not isinstance(it, dict) or not it.get("part_id"):
            adjusted.append(it)
            continue
        key = str(it.get("part_id"))
        if key not in item_quantities:
            adjusted.append(it)
            continue
        received = int(item_quantities[key])
        ordered = _parse_int(it.get("quantity"), default=0)
        if received == ordered:
            adjusted.append(it)
            continue
        changes.append({
            "part_id": key,
            "part_number": str(it.get("part_number") or ""),
            "ordered": ordered,
            "received": received,
        })
        if received <= 0:
            dropped.append(it.get("part_id"))
            continue
        item = dict(it)
        if "ordered_quantity" not in item:
            item["ordered_quantity"] = ordered
        item["quantity"] = received
        adjusted.append(item)
    return adjusted, changes, dropped


@parts_bp.post("/api/orders/<order_id>/receive")
@login_required
@permission_required("parts_orders.receive")
def parts_api_orders_receive(order_id: str):
    """
    AJAX receive order. JSON body (all optional): vendor_bill,
    item_locations {part_id: location_id | ""}, item_quantities
    {part_id: received qty}. Without item_quantities every line is received
    as ordered (mobile app); with them the order lines are updated to what
    actually arrived (0 drops the line) so the order total matches the
    vendor bill.
    Returns JSON { ok: true, updated_parts: N, updated_not_tracked: N,
                   quantity_changes: [{part_id, part_number, ordered, received}] }
    """
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or orders_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop database not configured for this shop."}), 400

    oid = _oid(order_id)
    if not oid:
        return jsonify({"ok": False, "error": "Invalid order id."}), 400

    order = orders_coll.find_one({"_id": oid})
    if not order:
        return jsonify({"ok": False, "error": "Order not found."}), 404

    if order.get("is_active") is False:
        return jsonify({"ok": False, "error": "Order is inactive."}), 400

    if order.get("is_return"):
        return jsonify({"ok": False, "error": "Return orders cannot be received."}), 400

    if order.get("needs_confirmation"):
        return jsonify({"ok": False, "error": "This order came from email and is not confirmed yet. Confirm it first."}), 400

    if order.get("status") == "received":
        return jsonify({"ok": True, "updated_parts": 0, "message": "Order already received."})

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        payload = {}
    vendor_bill = str(payload.get("vendor_bill") or request.form.get("vendor_bill") or "").strip()
    if len(vendor_bill) > 120:
        return jsonify({"ok": False, "error": "Vendor Bill is too long (max 120)."}), 400

    # Локации приёмки по позициям: {part_id_str: location_id_str | ""}.
    # "" — явный Unassigned; отсутствие ключа — дефолтная локация парта.
    raw_item_locations = payload.get("item_locations")
    if not isinstance(raw_item_locations, dict):
        raw_item_locations = {}
    valid_location_ids = set()
    if locs_coll is not None and raw_item_locations:
        valid_location_ids = {
            doc["_id"] for doc in locs_coll.find({"shop_id": shop["_id"]}, {"_id": 1})
        }

    items = order.get("items") or []
    if not isinstance(items, list):
        items = []
    non_inventory_amounts = order.get("non_inventory_amounts") or []
    if not isinstance(non_inventory_amounts, list):
        non_inventory_amounts = []
    if len(items) == 0 and len(non_inventory_amounts) == 0:
        return jsonify({"ok": False, "error": "Order has no items or non inventory amounts."}), 400

    # Фактически принятые количества {part_id_str: int} (веб-диалог приёмки).
    # Без них (мобильное приложение шлёт только vendor_bill) принимается
    # столько, сколько заказано. Заказ приводится к тому, что приехало:
    # quantity = принято, ordered_quantity = заказывали; 0 выкидывает строку.
    raw_item_quantities = payload.get("item_quantities")
    if not isinstance(raw_item_quantities, dict):
        raw_item_quantities = {}
    item_quantities = {}
    for key, value in raw_item_quantities.items():
        parsed_qty = _parse_received_quantity(value)
        if parsed_qty is None:
            return jsonify({"ok": False, "error": "Received quantity must be a whole number (0 or more)."}), 400
        item_quantities[str(key)] = parsed_qty

    items, quantity_changes, dropped_part_ids = _apply_received_quantities(items, item_quantities)
    if item_quantities and not non_inventory_amounts and not any(
        isinstance(it, dict) and _parse_int(it.get("quantity"), default=0) > 0 for it in items
    ):
        return jsonify({"ok": False, "error": "Nothing to receive: every line is 0."}), 400

    payments_coll = orders_coll.database.parts_order_payments
    if quantity_changes:
        # Итог заказа уменьшился — уже записанные платежи не должны его превышать.
        paid_amount = _sum_active_order_payments(payments_coll, oid)
        received_total = _parts_order_amounts(
            {"items": items, "non_inventory_amounts": non_inventory_amounts}
        ).get("total_amount") or 0.0
        if float(paid_amount) - float(received_total) > 0.01:
            return jsonify({
                "ok": False,
                "error": "Paid amount is greater than the received order total. Reduce the payment first.",
            }), 400

    now = utcnow()
    user_oid = _oid(session.get(SESSION_USER_ID))

    updated = 0
    updated_not_tracked = 0
    received_locations = {}
    for it in items:
        pid = it.get("part_id")
        if not pid:
            continue

        recv_qty = int(it.get("quantity") or 0)
        recv_price = float(it.get("price") or 0.0)

        if recv_qty <= 0:
            continue
        if recv_price < 0:
            return jsonify({"ok": False, "error": "Order contains negative price."}), 400

        part = find_orderable_part(parts_coll, pid)
        if not part:
            continue
        # Парт деактивировали после заказа — приёмка возвращает его в оборот.
        if is_part_inactive(part):
            reactivate_parts_for_order(
                parts_coll, [pid], order_id=order["_id"],
                order_number=order.get("order_number"), user_id=user_oid, now=now,
            )

        if bool(part.get("do_not_track_inventory")):
            parts_coll.update_one(
                {"_id": pid},
                {"$set": {
                    "average_cost": float(recv_price),
                    "updated_at": now,
                    "updated_by": user_oid,
                }},
            )
            updated_not_tracked += 1
            updated += 1
            continue

        has_choice = str(pid) in raw_item_locations
        chosen_loc = None
        if has_choice:
            chosen_raw = str(raw_item_locations.get(str(pid)) or "").strip()
            if chosen_raw:
                chosen_oid = _oid(chosen_raw)
                if not chosen_oid or chosen_oid not in valid_location_ids:
                    return jsonify({
                        "ok": False,
                        "error": f"Invalid location for part '{part.get('part_number') or pid}'.",
                    }), 400
                chosen_loc = chosen_oid

        old_qty = int(part.get("in_stock") or 0)
        old_avg = float(part.get("average_cost") or 0.0)

        new_avg = _recalc_weighted_avg(old_qty, old_avg, recv_qty, recv_price)

        stock_kwargs = {}
        if has_choice:
            stock_kwargs["location_id"] = chosen_loc
        stock_result = apply_stock_change(
            parts_coll.database, shop["_id"], pid, recv_qty, "receive",
            user_id=user_oid,
            ref={"kind": "parts_order", "id": order["_id"], "label": str(order.get("order_number") or "")},
            part_doc=part,
            **stock_kwargs,
        )
        used_loc = stock_result.get("location_id")
        received_locations[str(pid)] = str(used_loc) if used_loc else ""

        part_set = {
            "average_cost": float(new_avg),
            "updated_at": now,
            "updated_by": user_oid,
        }
        # У парта нет дефолтной локации — выбранная при приёмке становится ею.
        if chosen_loc is not None and not part.get("location_id"):
            part_set["location_id"] = chosen_loc
        parts_coll.update_one({"_id": pid}, {"$set": part_set})

        updated += 1

    label = audit_log.parts_order_label(order)
    summary = f"{label} received ({updated} part(s) stocked)"
    details = {"vendor_bill": vendor_bill, "updated_parts": updated}
    audit_changes = []
    if quantity_changes:
        summary += f"; quantities updated on {len(quantity_changes)} line(s)"
        # Строки — так журнал хранит их целиком (список dict'ов audit_log сплющивает до лейблов).
        details["quantity_changes"] = [
            f"{c['part_number'] or c['part_id']}: ordered {c['ordered']}, received {c['received']}"
            for c in quantity_changes
        ]
        for change in quantity_changes:
            pn = change["part_number"] or change["part_id"]
            audit_changes.append(audit_log.change(
                f"items.{pn}.quantity", change["ordered"], change["received"], f"{pn} qty",
            ))
    audit_log.log_event("receive", "parts_order", oid, label=label, summary=summary,
                        changes=audit_changes, details=details)

    order_set = {
        "status": "received",
        "vendor_bill": vendor_bill,
        "received_at": now,
        "received_by": user_oid,
        "received_item_locations": received_locations,
        "updated_at": now,
        "updated_by": user_oid,
    }
    if quantity_changes:
        # Строки заказа = что реально приехало; итог заказа = счёт вендора.
        order_set["items"] = items
    orders_coll.update_one({"_id": oid}, {"$set": order_set})

    if quantity_changes:
        updated_order = orders_coll.find_one({"_id": oid}) or {}
        _sync_parts_order_payment_state(orders_coll, payments_coll, updated_order, user_oid, now)
        if dropped_part_ids:
            # Выкинутые строки: этот заказ больше не «последний» для их партов.
            refresh_last_price(orders_coll.database, shop["_id"], dropped_part_ids, now=now)

    return jsonify({
        "ok": True,
        "updated_parts": updated,
        "updated_not_tracked": updated_not_tracked,
        "quantity_changes": quantity_changes,
    })


@parts_bp.get("/api/orders/<order_id>/receive-context")
@login_required
@permission_required("parts_orders.receive")
def parts_api_orders_receive_context(order_id: str):
    """Данные для диалога приёмки: все строки заказа (учитываемые,
    неучитываемые и неактивные парты) с заказанным количеством, остатком и
    дефолтной локацией + дерево локаций магазина + есть ли у заказа
    non-inventory суммы (тогда приёмка с нулями по всем строкам разрешена)."""
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or orders_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop database not configured."}), 400

    oid = _oid(order_id)
    if not oid:
        return jsonify({"ok": False, "error": "Invalid order id."}), 400

    order = orders_coll.find_one({"_id": oid, "shop_id": shop["_id"], "is_active": {"$ne": False}})
    if not order:
        return jsonify({"ok": False, "error": "Order not found."}), 404

    items = [it for it in (order.get("items") or []) if isinstance(it, dict)]
    part_ids = [it.get("part_id") for it in items if it.get("part_id")]
    parts_map = {}
    if part_ids:
        parts_map = {
            p["_id"]: p
            for p in parts_coll.find(
                {"_id": {"$in": part_ids}},
                {"part_number": 1, "description": 1, "location_id": 1,
                 "do_not_track_inventory": 1, "is_active": 1, "in_stock": 1},
            )
        }

    # Все строки — у каждой в диалоге есть поле «принято»; локация и остаток
    # только у учитываемых партов, неактивные помечаются бэджем.
    items_out = []
    for it in items:
        pid = it.get("part_id")
        part = parts_map.get(pid)
        if not part:
            continue
        qty = _parse_int(it.get("quantity"), default=0)
        if qty <= 0:
            continue
        tracked = not bool(part.get("do_not_track_inventory"))
        items_out.append({
            "part_id": str(pid),
            "part_number": str(part.get("part_number") or ""),
            "description": str(part.get("description") or ""),
            "quantity": qty,
            "tracked": tracked,
            "is_active": part.get("is_active") is not False,
            "default_location_id": (
                str(part.get("location_id")) if tracked and part.get("location_id") else ""
            ),
            "in_stock": _parse_int(part.get("in_stock"), default=0) if tracked else 0,
        })

    shop_db = parts_coll.database
    tree = [
        {"id": item["id"], "path": item["path"], "depth": item["depth"]}
        for item in flatten_location_tree(load_shop_locations(shop_db, shop["_id"]))
    ]

    # Как в parts_api_orders_receive: заказ с non-inventory суммами принимается
    # и при нулях по всем строкам — клиентская проверка диалога это учитывает.
    non_inventory_amounts = order.get("non_inventory_amounts") or []
    has_non_inventory_amounts = isinstance(non_inventory_amounts, list) and len(non_inventory_amounts) > 0

    return jsonify({
        "ok": True,
        "items": items_out,
        "locations": tree,
        "vendor_bill": str(order.get("vendor_bill") or ""),
        "has_non_inventory_amounts": has_non_inventory_amounts,
    })


# -----------------------------
# Vendor returns (возвраты вендору по принятым/оплаченным заказам)
# -----------------------------

def _order_returnable_map(orders_coll, order) -> dict:
    """
    {part_id: {part_number, description, price, ordered, returned, returnable}}
    ordered — количество в исходном заказе; returned — уже возвращено
    активными возвратами по этому заказу.
    """
    out = {}
    for it in (order.get("items") or []):
        if not isinstance(it, dict):
            continue
        pid = it.get("part_id")
        qty = _parse_int(it.get("quantity"), default=0)
        if not pid or qty <= 0:
            continue
        row = out.setdefault(pid, {
            "part_number": str(it.get("part_number") or ""),
            "description": str(it.get("description") or ""),
            "price": float(_parse_float(it.get("price"), default=0.0)),
            "ordered": 0,
            "returned": 0,
        })
        row["ordered"] += qty
        row["price"] = float(_parse_float(it.get("price"), default=0.0))

    for ret in orders_coll.find(
        {"return_for_order_id": order["_id"], "is_return": True, "is_active": {"$ne": False}},
        {"items": 1},
    ):
        for it in (ret.get("items") or []):
            if not isinstance(it, dict):
                continue
            pid = it.get("part_id")
            if pid in out:
                out[pid]["returned"] += max(0, _parse_int(it.get("quantity"), default=0))

    for row in out.values():
        row["returnable"] = max(0, row["ordered"] - row["returned"])
    return out


def _order_return_allowed(order) -> bool:
    """Возврат разрешён по принятому или оплаченному заказу (не по возврату)."""
    if order.get("is_return") or order.get("needs_confirmation"):
        return False
    return order.get("status") == "received" or order.get("payment_status") == "paid"


@parts_bp.get("/api/orders/<order_id>/return-context")
@login_required
@permission_required("parts_orders.receive")
def parts_api_orders_return_context(order_id: str):
    """Данные для диалога возврата: позиции с доступным к возврату количеством."""
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or orders_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop database not configured."}), 400

    oid = _oid(order_id)
    if not oid:
        return jsonify({"ok": False, "error": "Invalid order id."}), 400

    order = orders_coll.find_one({"_id": oid, "shop_id": shop["_id"], "is_active": {"$ne": False}})
    if not order:
        return jsonify({"ok": False, "error": "Order not found."}), 404
    if not _order_return_allowed(order):
        return jsonify({"ok": False, "error": "Return is available only for received or paid orders."}), 400

    items_out = []
    for pid, row in _order_returnable_map(orders_coll, order).items():
        items_out.append({
            "part_id": str(pid),
            "part_number": row["part_number"],
            "description": row["description"],
            "price": row["price"],
            "ordered": row["ordered"],
            "returned": row["returned"],
            "returnable": row["returnable"],
        })
    items_out.sort(key=lambda x: x["part_number"].lower())

    return jsonify({
        "ok": True,
        "order_number": order.get("order_number"),
        "was_received": order.get("status") == "received",
        "items": items_out,
    })


@parts_bp.post("/api/orders/<order_id>/returns")
@login_required
@permission_required("parts_orders.receive")
def parts_api_orders_return_create(order_id: str):
    """
    Создать возврат вендору по заказу. Body: {items: [{part_id, quantity}], notes}.
    Возврат — отдельный документ в parts_orders (is_return=True), виден
    отдельной строкой во вкладке Orders. Если исходный заказ был принят,
    возвращаемое количество списывается со склада (каскад: дефолтная локация,
    затем остальные).
    """
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or orders_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop database not configured."}), 400

    oid = _oid(order_id)
    if not oid:
        return jsonify({"ok": False, "error": "Invalid order id."}), 400

    order = orders_coll.find_one({"_id": oid, "shop_id": shop["_id"], "is_active": {"$ne": False}})
    if not order:
        return jsonify({"ok": False, "error": "Order not found."}), 404
    if not _order_return_allowed(order):
        return jsonify({"ok": False, "error": "Return is available only for received or paid orders."}), 400

    payload = request.get_json(silent=True) or {}
    raw_items = payload.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        return jsonify({"ok": False, "error": "Select at least one item to return."}), 400
    notes = str(payload.get("notes") or "").strip()
    if len(notes) > 500:
        return jsonify({"ok": False, "error": "Notes are too long (max 500)."}), 400

    returnable = _order_returnable_map(orders_coll, order)

    return_items = []
    credit_total = 0.0
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        pid = _oid(str(raw.get("part_id") or ""))
        qty = _parse_int(raw.get("quantity"), default=0)
        if not pid or qty <= 0:
            continue
        row = returnable.get(pid)
        if not row:
            return jsonify({"ok": False, "error": "Item is not part of this order."}), 400
        if qty > row["returnable"]:
            return jsonify({
                "ok": False,
                "error": f"Cannot return {qty} of '{row['part_number']}': only {row['returnable']} available.",
            }), 400
        return_items.append({
            "part_id": pid,
            "part_number": row["part_number"],
            "description": row["description"],
            "quantity": int(qty),
            "price": float(row["price"]),
        })
        credit_total += qty * float(row["price"])

    if not return_items:
        return jsonify({"ok": False, "error": "Select at least one item to return."}), 400

    now = utcnow()
    user_oid = _oid(session.get(SESSION_USER_ID))
    shop_db = parts_coll.database
    was_received = order.get("status") == "received"

    return_doc = {
        "shop_id": shop["_id"],
        "tenant_id": order.get("tenant_id"),
        "order_number": _get_next_order_number(shop_db, shop["_id"]),
        "is_return": True,
        "return_for_order_id": order["_id"],
        "return_for_order_number": order.get("order_number"),
        "vendor_id": order.get("vendor_id"),
        "status": "returned",
        "payment_status": "credit",
        "items": return_items,
        "credit_total": round(float(credit_total), 2),
        "notes": notes,
        "stock_deducted": bool(was_received),
        "non_inventory_amounts": [],
        "order_date": now,
        "is_active": True,
        "created_at": now,
        "updated_at": now,
        "created_by": user_oid,
        "updated_by": user_oid,
    }
    res = orders_coll.insert_one(return_doc)
    return_id = res.inserted_id
    audit_log.log_event("return", "parts_order", return_id, label=f"Return #{return_doc['order_number']}",
                        summary=f"Return created for {audit_log.parts_order_label(order)}: {len(return_items)} item(s), credit ${return_doc['credit_total']:.2f}",
                        details={"for_order_id": str(order["_id"]), "credit_total": return_doc["credit_total"]})

    # Заказ был принят → возвращаемое физически уходит со склада.
    # Оплачен, но не принят → на складе ничего нет, движение не пишем.
    stock_errors = []
    returned_chunks = []
    if was_received:
        ref = {"kind": "parts_order", "id": return_id, "label": f"R-{return_doc['order_number']}"}
        for it in return_items:
            result = deduct_stock_distributed(
                shop_db, shop["_id"], it["part_id"], it["quantity"], "vendor_return",
                user_id=user_oid, ref=ref,
            )
            if not result["ok"]:
                stock_errors.append(f"{it['part_number']}: {result.get('error')}")
                continue
            for chunk in result.get("chunks") or []:
                loc = chunk.get("location_id")
                returned_chunks.append({
                    "part_id": it["part_id"],
                    "location_id": str(loc) if loc else "",
                    "qty": int(chunk.get("qty") or 0),
                })
        orders_coll.update_one(
            {"_id": return_id},
            {"$set": {"returned_stock_chunks": returned_chunks}},
        )

    return jsonify({
        "ok": True,
        "return_id": str(return_id),
        "order_number": return_doc["order_number"],
        "credit_total": return_doc["credit_total"],
        "stock_errors": stock_errors,
    })


def _rollback_received_order_inventory(parts_coll, items, user_oid, shop_id, ref=None, item_locations=None):
    """Rollback stock quantities for received order items and take the batch
    back out of the weighted average cost (services/costing.py).
    item_locations — {part_id_str: location_id_str | ""}, сохранённые при приёмке:
    откат снимает остаток из тех же локаций, куда принимали.

    Откат делается всегда — даже если принятые парты уже ушли на work
    orders: остаток (и строка локации) уходит в минус, запрета нет. Парты
    ищутся тем же фильтром, что при приёмке (find_orderable_part): парт,
    деактивированный после приёмки, тоже откатывается (иначе повторная
    приёмка посчитала бы остаток дважды) и остаётся неактивным — активирует
    его следующая приёмка; слитые дубли (merged_into) не трогаются.
    Возвращает (updated, negative_stock): negative_stock — [{part_id (str),
    part_number, stock_after}] партов, у которых остаток стал < 0."""
    if not isinstance(items, list):
        return 0, []
    if not isinstance(item_locations, dict):
        item_locations = {}

    updates = []

    for it in items:
        if not isinstance(it, dict):
            continue

        pid = it.get("part_id")
        qty = _parse_int(it.get("quantity"), default=0)
        price = _parse_float(it.get("price"), default=0.0)
        part_number = str(it.get("part_number") or "").strip()

        if not pid or qty <= 0:
            continue

        part = find_orderable_part(parts_coll, pid)
        if not part:
            continue

        if bool(part.get("do_not_track_inventory")):
            continue

        current_qty = int(part.get("in_stock") or 0)
        updates.append({
            "part_id": pid,
            "qty": qty,
            "part_number": str(part.get("part_number") or "").strip() or part_number,
            # Средняя без этой партии: обратная формула к приёмке.
            "avg_after": reverse_weighted_average_cost(
                current_qty, part.get("average_cost"), qty, price,
            ),
        })

    shop_db = parts_coll.database
    now = utcnow()
    updated = 0
    negative_stock = []
    for upd in updates:
        stock_kwargs = {}
        key = str(upd["part_id"])
        if key in item_locations:
            raw = str(item_locations.get(key) or "").strip()
            stock_kwargs["location_id"] = _oid(raw) if raw else None
        result = apply_stock_change(
            shop_db, shop_id, upd["part_id"], -int(upd["qty"]), "unreceive",
            user_id=user_oid, ref=ref, **stock_kwargs,
        )
        if result["ok"] and not result.get("skipped"):
            updated += 1
            parts_coll.update_one(
                {"_id": upd["part_id"]},
                {"$set": {"average_cost": float(upd["avg_after"]), "updated_at": now, "updated_by": user_oid}},
            )
            stock_after = result.get("stock_after")
            if stock_after is not None and int(stock_after) < 0:
                negative_stock.append({
                    "part_id": str(upd["part_id"]),
                    "part_number": upd["part_number"],
                    "stock_after": int(stock_after),
                })

    return updated, negative_stock


def _negative_stock_audit_lines(negative_stock) -> list:
    """Строки для журнала (как quantity_changes при приёмке): список dict'ов
    audit_log сплющивает до лейблов, и stock_after терялся бы."""
    return [
        f"{row.get('part_number') or row.get('part_id')}: {row.get('stock_after')}"
        for row in (negative_stock or [])
    ]


@parts_bp.post("/api/orders/<order_id>/unreceive")
@login_required
@permission_required("parts_orders.receive")
def parts_api_orders_unreceive(order_id: str):
    """AJAX unreceive order and rollback inventory quantities for tracked parts."""
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or orders_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop database not configured for this shop."}), 400

    oid = _oid(order_id)
    if not oid:
        return jsonify({"ok": False, "error": "Invalid order id."}), 400

    order = orders_coll.find_one({"_id": oid, "shop_id": shop["_id"], "is_active": {"$ne": False}})
    if not order:
        return jsonify({"ok": False, "error": "Order not found."}), 404

    if order.get("is_return"):
        return jsonify({"ok": False, "error": "Return orders cannot be unreceived."}), 400

    if order.get("status") != "received":
        return jsonify({"ok": True, "updated_parts": 0, "message": "Order is not received."})

    if orders_coll.find_one(
        {"return_for_order_id": order["_id"], "is_return": True, "is_active": {"$ne": False}},
        {"_id": 1},
    ):
        return jsonify({"ok": False, "error": "Order has active returns. Delete the returns first."}), 400

    now = utcnow()
    user_oid = _oid(session.get(SESSION_USER_ID))

    updated, negative_stock = _rollback_received_order_inventory(
        parts_coll,
        order.get("items") or [],
        user_oid,
        shop["_id"],
        ref={"kind": "parts_order", "id": order["_id"], "label": str(order.get("order_number") or "")},
        item_locations=order.get("received_item_locations"),
    )

    orders_coll.update_one(
        {"_id": oid},
        {
            "$set": {
                "status": "ordered",
                "updated_at": now,
                "updated_by": user_oid,
            },
            "$unset": {
                "received_at": "",
                "received_by": "",
                "received_item_locations": "",
            },
        },
    )

    summary = f"{audit_log.parts_order_label(order)} un-received (stock rolled back)"
    if negative_stock:
        summary += f"; {len(negative_stock)} part(s) now below zero"
    audit_log.log_event("update", "parts_order", oid, label=audit_log.parts_order_label(order),
                        summary=summary,
                        details={"negative_stock": _negative_stock_audit_lines(negative_stock)} if negative_stock else None)
    return jsonify({"ok": True, "updated_parts": updated, "negative_stock": negative_stock})


def _load_email_order(order_id: str):
    """(order, shop, orders_coll, error_response) for the confirm/reject/unmatched endpoints."""
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or orders_coll is None or shop is None:
        return None, None, None, (jsonify({"ok": False, "error": "Shop database not configured for this shop."}), 400)
    oid = _oid(order_id)
    if not oid:
        return None, None, None, (jsonify({"ok": False, "error": "Invalid order id."}), 400)
    order = orders_coll.find_one({"_id": oid, "shop_id": shop["_id"], "is_active": {"$ne": False}})
    if not order:
        return None, None, None, (jsonify({"ok": False, "error": "Order not found."}), 404)
    return order, shop, orders_coll, None


def _order_line_refused(exc: order_lines.LineError):
    """409 order_changed — список строк у клиента устарел, ему надо перечитать заказ."""
    error = "order_changed" if exc.status == 409 else exc.message
    return jsonify({"ok": False, "error": error, "message": exc.message}), exc.status


def _order_line_saved(orders_coll, order: dict, saved: dict, change: dict, **extra):
    """Общий хвост операций над строкой: статус оплаты (итог мог измениться) и журнал."""
    _sync_parts_order_payment_state(
        orders_coll, orders_coll.database.parts_order_payments, saved,
        _oid(session.get(SESSION_USER_ID)), utcnow(),
    )
    audit_log.log_event("update", "parts_order", order["_id"], label=audit_log.parts_order_label(order),
                        changes=[change])
    return jsonify({"ok": True, **extra})


@parts_bp.post("/api/orders/<order_id>/lines/to-supply")
@login_required
@permission_required("parts_orders.edit")
def parts_api_order_line_to_supply(order_id: str):
    """Одна строка заказа → расходник (shop supply). Body — order_lines.move_to_supply."""
    order, _shop, orders_coll, err = _load_email_order(order_id)
    if err:
        return err
    data = request.get_json(silent=True)
    try:
        saved, supply = order_lines.move_to_supply(
            orders_coll.database, order, data if isinstance(data, dict) else {},
            user_id=_oid(session.get(SESSION_USER_ID)),
        )
    except order_lines.LineError as exc:
        return _order_line_refused(exc)
    return _order_line_saved(orders_coll, order, saved, audit_log.change(
        "non_inventory_amounts", None, f"{supply['description']} (${supply['amount']:.2f})", "shop supply"))


@parts_bp.post("/api/orders/<order_id>/lines/add-part")
@login_required
@permission_required("parts_orders.edit")
def parts_api_order_line_add_part(order_id: str):
    """Строка письма, которой нет в каталоге → парт + строка заказа, одним запросом.

    Body: {index, part_number, description — строка письма; quantity, price,
    include_core; part: {...поля /parts/api/create}}. Если парт с таким номером
    уже есть (его создали раньше или номер поправили), берётся он, без дубля."""
    order, shop, orders_coll, err = _load_email_order(order_id)
    if err:
        return err
    body = request.get_json(silent=True)
    data = body if isinstance(body, dict) else {}
    fields = data.get("part") if isinstance(data.get("part"), dict) else {}
    parts_coll = orders_coll.database.parts
    try:
        # Проверяем заказ и числа до создания парта, чтобы отказ не оставил лишний парт.
        order_lines.ensure_editable(order)
        order_lines.parse_quantity_price(data)
        part = match_part(parts_coll, shop["_id"], fields.get("part_number"))
        created = part is None
        if created:
            if not has_permission("parts.create"):
                return jsonify({"ok": False, "error": "You don't have permission to create parts."}), 403
            result = _parts_api_create_claimed(fields)
            response = result[0] if isinstance(result, tuple) else result
            payload = response.get_json()
            if not payload.get("ok"):
                return result
            part = parts_coll.find_one({"_id": ObjectId(payload["part_id"]), "shop_id": shop["_id"]})
        saved, item = order_lines.add_part_to_order(
            orders_coll.database, order, data, part, user_id=_oid(session.get(SESSION_USER_ID)),
        )
    except order_lines.LineError as exc:
        return _order_line_refused(exc)
    return _order_line_saved(
        orders_coll, order, saved,
        audit_log.change("items", None, f"{item['part_number']} × {item['quantity']}", "items"),
        part_id=str(part["_id"]), part_created=created,
    )


@parts_bp.post("/api/orders/<order_id>/confirm")
@login_required
@permission_required("parts_orders.edit")
def parts_api_orders_confirm(order_id: str):
    """Human confirmation of an order the AI created from the email inbox.
    Body: {"drop_unmatched": bool} — drop email lines that were never matched
    to catalog parts instead of refusing."""
    order, shop, orders_coll, err = _load_email_order(order_id)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    ok, message = confirm_email_order(
        orders_coll.database, shop, order,
        actor_user_id=_oid(session.get(SESSION_USER_ID)),
        drop_unmatched=bool(data.get("drop_unmatched")),
    )
    if not ok:
        return jsonify({"ok": False, "error": message}), 400
    audit_log.log_event("confirm", "parts_order", order.get("_id"), label=audit_log.parts_order_label(order),
                        summary=f"E-mail order confirmed: {audit_log.parts_order_label(order)}")
    return jsonify({"ok": True, "message": message})


@parts_bp.post("/api/orders/<order_id>/reject")
@login_required
@permission_required("parts_orders.edit")
def parts_api_orders_reject(order_id: str):
    """Reject (soft-delete) an unconfirmed email order. The inbox entry is
    marked rejected; a vendor auto-created for this email only is deactivated."""
    order, shop, orders_coll, err = _load_email_order(order_id)
    if err:
        return err
    ok, message = reject_email_order(
        orders_coll.database, shop, order, actor_user_id=_oid(session.get(SESSION_USER_ID)),
    )
    if not ok:
        return jsonify({"ok": False, "error": message}), 400
    audit_log.log_event("delete", "parts_order", order.get("_id"), label=audit_log.parts_order_label(order),
                        summary=f"E-mail order rejected: {audit_log.parts_order_label(order)}")
    return jsonify({"ok": True, "message": message})


@parts_bp.route("/api/orders/<order_id>", methods=["DELETE"])
@login_required
@permission_required("parts_orders.delete")
def parts_api_orders_delete(order_id: str):
    """Delete (soft-delete) parts order. If received, rollback tracked inventory quantities."""
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or orders_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop database not configured for this shop."}), 400

    oid = _oid(order_id)
    if not oid:
        return jsonify({"ok": False, "error": "Invalid order id."}), 400

    order = orders_coll.find_one({"_id": oid, "shop_id": shop["_id"], "is_active": {"$ne": False}})
    if not order:
        return jsonify({"ok": False, "error": "Order not found."}), 404

    now = utcnow()
    user_oid = _oid(session.get(SESSION_USER_ID))
    updated = 0
    negative_stock = []

    if order.get("is_return"):
        # Удаление возврата: вернуть списанное на склад в те же локации.
        if order.get("stock_deducted"):
            ref = {"kind": "parts_order", "id": order["_id"], "label": f"R-{order.get('order_number')}"}
            for chunk in (order.get("returned_stock_chunks") or []):
                if not isinstance(chunk, dict):
                    continue
                qty = _parse_int(chunk.get("qty"), default=0)
                pid = chunk.get("part_id")
                if not pid or qty <= 0:
                    continue
                loc_raw = str(chunk.get("location_id") or "").strip()
                apply_stock_change(
                    parts_coll.database, shop["_id"], pid, qty, "vendor_return",
                    user_id=user_oid, ref=ref,
                    location_id=_oid(loc_raw) if loc_raw else None,
                )
                updated += 1
    elif order.get("status") == "received":
        if orders_coll.find_one(
            {"return_for_order_id": order["_id"], "is_return": True, "is_active": {"$ne": False}},
            {"_id": 1},
        ):
            return jsonify({"ok": False, "error": "Order has active returns. Delete the returns first."}), 400

        updated, negative_stock = _rollback_received_order_inventory(
            parts_coll,
            order.get("items") or [],
            user_oid,
            shop["_id"],
            ref={"kind": "parts_order", "id": order["_id"], "label": str(order.get("order_number") or "")},
            item_locations=order.get("received_item_locations"),
        )

    orders_coll.update_one(
        {"_id": oid},
        {
            "$set": {
                "is_active": False,
                "deleted_at": now,
                "deleted_by": user_oid,
                "updated_at": now,
                "updated_by": user_oid,
            }
        },
    )

    payments_coll = orders_coll.database.parts_order_payments
    payments_coll.update_many(
        {"parts_order_id": oid, "is_active": True},
        {
            "$set": {
                "is_active": False,
                "updated_at": now,
                "updated_by": user_oid,
            }
        },
    )

    # Удалённый заказ больше не «последний»: last_price откатывается к предыдущему.
    if not order.get("is_return"):
        refresh_last_price(orders_coll.database, shop["_id"], order_part_ids(order), now=now)

    audit_log.log_event("delete", "parts_order", oid, label=audit_log.parts_order_label(order),
                        details={"negative_stock": _negative_stock_audit_lines(negative_stock)} if negative_stock else None)
    return jsonify({"ok": True, "updated_parts": updated, "negative_stock": negative_stock})


@parts_bp.get("/api/<part_id>")
@login_required
@permission_required("parts.view")
def parts_api_get(part_id: str):
    """
    AJAX get part data for edit modal.
    Returns JSON with full part info.
    """
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop not configured"}), 400

    pid = _oid(part_id)
    if not pid:
        return jsonify({"ok": False, "error": "Invalid part id"}), 400

    part = parts_coll.find_one({"_id": pid})
    if not part:
        return jsonify({"ok": False, "error": "Part not found"}), 404

    # Convert ObjectIds to strings for JSON
    item = {
        "_id": str(part["_id"]),
        "part_number": part.get("part_number") or "",
        "description": part.get("description") or "",
        "reference": part.get("reference") or "",
        "vendor_id": str(part["vendor_id"]) if part.get("vendor_id") else "",
        "category_id": str(part["category_id"]) if part.get("category_id") else "",
        "location_id": str(part["location_id"]) if part.get("location_id") else "",
        "in_stock": int(part.get("in_stock") or 0),
        "do_not_track_inventory": bool(part.get("do_not_track_inventory")),
        "average_cost": float(part.get("average_cost") or 0.0),
        "last_price": float(part["last_price"]) if part.get("last_price") is not None else None,
        "last_price_order_number": part.get("last_price_order_number"),
        "has_selling_price": bool(part.get("has_selling_price")),
        "selling_price": float(part.get("selling_price") or 0.0),
        "core_has_charge": bool(part.get("core_has_charge", False)),
        "core_cost": float(part.get("core_cost") or 0.0),
        "misc_has_charge": bool(part.get("misc_has_charge", False)),
        "misc_charges": part.get("misc_charges") or [],
        "cross_refs": [
            _cross_ref_item(x)
            for x in get_cross_refs(parts_coll, shop["_id"], part)
        ],
    }
    # Минимальный остаток и единица измерения (модалка редактирования и
    # мобильное приложение): unit_of_measure — ключ для селекта, unit /
    # unit_short / unit_label / stock_state — как в /api/search.
    stock_fields = _part_stock_fields(part)
    item.update(stock_fields)
    item["unit_of_measure"] = stock_fields["unit"]
    if not has_permission("parts.view_costs"):
        strip_part_cost_fields(item)
    return jsonify({"ok": True, "item": item})


# -----------------------------
# Cross references (взаимозаменяемые парты)
# -----------------------------

@parts_bp.get("/api/<part_id>/cross-refs")
@login_required
@permission_required("parts.view")
def parts_api_cross_refs(part_id: str):
    """Список взаимозаменяемых партов для данного парта."""
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop not configured"}), 400

    pid = _oid(part_id)
    if not pid:
        return jsonify({"ok": False, "error": "Invalid part id"}), 400

    part = parts_coll.find_one({"_id": pid, "shop_id": shop["_id"]})
    if not part:
        return jsonify({"ok": False, "error": "Part not found"}), 404

    return jsonify({
        "ok": True,
        "items": [
            _cross_ref_item(x)
            for x in get_cross_refs(parts_coll, shop["_id"], part)
        ],
    })


@parts_bp.post("/api/<part_id>/cross-refs/add")
@login_required
@permission_required("parts.edit")
def parts_api_cross_refs_add(part_id: str):
    """Связать парт с другим партом как взаимозаменяемые (слияние групп)."""
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop not configured"}), 400

    pid = _oid(part_id)
    data = request.get_json(silent=True) or {}
    other_pid = _oid(str(data.get("other_part_id") or ""))
    if not pid or not other_pid:
        return jsonify({"ok": False, "error": "Invalid part id"}), 400
    if pid == other_pid:
        return jsonify({"ok": False, "error": "Cannot cross-reference a part with itself"}), 400

    part = parts_coll.find_one({"_id": pid, "shop_id": shop["_id"]})
    other = parts_coll.find_one({"_id": other_pid, "shop_id": shop["_id"]})
    if not part or not other:
        return jsonify({"ok": False, "error": "Part not found"}), 404

    link_parts(parts_coll, shop["_id"], part, other)
    audit_log.log_event("update", "part", pid, label=audit_log.part_label(part),
                        summary=f"Cross reference added: {audit_log.part_label(part)} <-> {audit_log.part_label(other)}")

    part = parts_coll.find_one({"_id": pid, "shop_id": shop["_id"]})
    return jsonify({
        "ok": True,
        "message": "Cross reference added",
        "items": [
            _cross_ref_item(x)
            for x in get_cross_refs(parts_coll, shop["_id"], part)
        ],
    })


@parts_bp.post("/api/<part_id>/cross-refs/remove")
@login_required
@permission_required("parts.edit")
def parts_api_cross_refs_remove(part_id: str):
    """Убрать парт из его группы взаимозаменяемости."""
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop not configured"}), 400

    pid = _oid(part_id)
    if not pid:
        return jsonify({"ok": False, "error": "Invalid part id"}), 400

    part = parts_coll.find_one({"_id": pid, "shop_id": shop["_id"]})
    if not part:
        return jsonify({"ok": False, "error": "Part not found"}), 404

    unlink_part(parts_coll, shop["_id"], part)
    audit_log.log_event("update", "part", pid, label=audit_log.part_label(part),
                        summary=f"Cross reference removed from {audit_log.part_label(part)}")
    return jsonify({"ok": True, "message": "Cross reference removed"})


@parts_bp.get("/api/<part_id>/history")
@login_required
@permission_required("parts.view")
def parts_api_history(part_id: str):
    """
    Return part usage history from:
      - parts_orders (ordered/received)
      - work_orders (used in jobs)
    Supports server-side pagination and date filtering.
    """
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or orders_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop not configured"}), 400

    pid = _oid(part_id)
    if not pid:
        return jsonify({"ok": False, "error": "Invalid part id"}), 400

    part = parts_coll.find_one({"_id": pid, "shop_id": shop["_id"]})
    if not part:
        return jsonify({"ok": False, "error": "Part not found"}), 404

    part_number = str(part.get("part_number") or "").strip()

    # Pagination params
    orders_page, orders_per_page = get_pagination_params(
        request.args, default_per_page=20, max_per_page=100,
        page_key="orders_page", per_page_key="orders_per_page",
    )
    wo_page, wo_per_page = get_pagination_params(
        request.args, default_per_page=20, max_per_page=100,
        page_key="wo_page", per_page_key="wo_per_page",
    )

    # Date range
    date_filters = _get_date_range_filters(request.args, preset_key="date_preset")
    created_from = date_filters["created_from"]
    created_to_exclusive = date_filters["created_to_exclusive"]

    # Orders history
    orders_query = {
        "shop_id": shop["_id"],
        "is_active": {"$ne": False},
        "items.part_id": pid,
    }
    orders_date_filter = _build_preferred_date_filter("order_date", created_from, created_to_exclusive)
    if orders_date_filter:
        orders_query = {"$and": [orders_query, orders_date_filter]}

    orders_rows, orders_pagination = paginate_find(
        orders_coll,
        orders_query,
        [("created_at", -1)],
        orders_page,
        orders_per_page,
    )

    vendor_map = {}
    if vendors_coll is not None:
        vendor_ids = [r.get("vendor_id") for r in orders_rows if r.get("vendor_id")]
        if vendor_ids:
            for v in vendors_coll.find({"_id": {"$in": vendor_ids}}):
                vendor_map[v.get("_id")] = _name_from_doc(v)

    show_part_costs = has_permission("parts.view_costs")
    orders_out = []
    for row in orders_rows:
        qty = 0
        latest_price = None
        for it in (row.get("items") or []):
            if not isinstance(it, dict):
                continue
            if it.get("part_id") != pid:
                continue
            item_qty = _parse_int(it.get("quantity"), default=0)
            qty += max(0, item_qty)
            latest_price = _parse_float(it.get("price"), default=0.0)

        if qty <= 0:
            continue

        order_row = {
            "order_id": str(row.get("_id")),
            "order_number": row.get("order_number"),
            "status": str(row.get("status") or ""),
            "vendor": vendor_map.get(row.get("vendor_id")) or "-",
            "quantity": qty,
            "created_at": _fmt_dt_iso(row.get("created_at")),
            "received_at": _fmt_dt_iso(row.get("received_at")),
        }
        if show_part_costs:
            order_row["price"] = float(latest_price or 0.0)
        orders_out.append(order_row)

    # Work order history (prefer part_id match, fallback by part_number for legacy docs)
    db, _ = _get_shop_db(master)
    if db is None:
        return jsonify({
            "ok": True,
            "part": {"id": str(pid), "part_number": part_number},
            "orders": orders_out,
            "orders_pagination": orders_pagination,
            "work_orders": [],
            "wo_pagination": {"page": 1, "per_page": wo_per_page, "total": 0, "pages": 1, "has_prev": False, "has_next": False, "prev_page": 1, "next_page": 1},
        })

    work_orders_coll = db.work_orders
    pid_str = str(pid)
    wo_filter = {
        "shop_id": shop["_id"],
        "is_active": {"$ne": False},
        "$or": [
            {"labors.parts.part_id": pid},
            {"labors.parts.part_id": pid_str},
            {"labors.parts.part_number": part_number},
        ],
    }
    wo_date_filter = _build_preferred_date_filter("created_at", created_from, created_to_exclusive)
    if wo_date_filter:
        wo_filter = {"$and": [wo_filter, wo_date_filter]}

    wo_rows, wo_pagination = paginate_find(
        work_orders_coll,
        wo_filter,
        [("created_at", -1)],
        wo_page,
        wo_per_page,
    )

    customer_ids = [w.get("customer_id") for w in wo_rows if w.get("customer_id")]
    unit_ids = [w.get("unit_id") for w in wo_rows if w.get("unit_id")]

    customers_map = {}
    if customer_ids:
        for c in db.customers.find({"_id": {"$in": customer_ids}}):
            company = str(c.get("company_name") or "").strip()
            full = (str(c.get("first_name") or "").strip() + " " + str(c.get("last_name") or "").strip()).strip()
            customers_map[c.get("_id")] = company or full or "-"

    units_map = {}
    if unit_ids:
        for u in db.units.find({"_id": {"$in": unit_ids}}):
            bits = []
            if u.get("unit_number"):
                bits.append(str(u.get("unit_number")))
            if u.get("year"):
                bits.append(str(u.get("year")))
            if u.get("make"):
                bits.append(str(u.get("make")))
            if u.get("model"):
                bits.append(str(u.get("model")))
            units_map[u.get("_id")] = " ".join([x for x in bits if x]).strip() or "-"

    work_orders_out = []
    for w in wo_rows:
        used_qty = 0
        for labor in (w.get("labors") or []):
            if not isinstance(labor, dict):
                continue
            for p in (labor.get("parts") or []):
                if not isinstance(p, dict):
                    continue
                p_pid = p.get("part_id")
                p_pid_str = str(p_pid).strip() if p_pid is not None else ""
                p_num = str(p.get("part_number") or "").strip()
                if (
                    p_pid == pid
                    or (p_pid_str and p_pid_str == pid_str)
                    or (not p_pid and part_number and p_num == part_number)
                ):
                    used_qty += max(0, _parse_int(p.get("qty"), default=0))

        if used_qty <= 0:
            continue

        totals = w.get("totals") if isinstance(w.get("totals"), dict) else {}
        grand_total = totals.get("grand_total") if totals.get("grand_total") is not None else w.get("grand_total")

        work_orders_out.append({
            "work_order_id": str(w.get("_id")),
            "wo_number": w.get("wo_number"),
            "status": str(w.get("status") or "open"),
            "customer": customers_map.get(w.get("customer_id")) or "-",
            "unit": units_map.get(w.get("unit_id")) or "-",
            "used_qty": used_qty,
            "grand_total": float(_parse_float(grand_total, default=0.0)),
            "created_at": _fmt_dt_iso(w.get("created_at")),
        })

    return jsonify({
        "ok": True,
        "part": {
            "id": str(pid),
            "part_number": part_number,
            "description": str(part.get("description") or ""),
        },
        "orders": orders_out,
        "orders_pagination": orders_pagination,
        "work_orders": work_orders_out,
        "wo_pagination": wo_pagination,
    })


@parts_bp.post("/api/<part_id>/update")
@login_required
@permission_required("parts.edit")
def parts_api_update(part_id: str):
    """
    AJAX update part.
    Accepts JSON with part data.
    Returns JSON { ok: true/false, ... }
    """
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop not configured"}), 400

    pid = _oid(part_id)
    if not pid:
        return jsonify({"ok": False, "error": "Invalid part id"}), 400

    part = parts_coll.find_one({"_id": pid})
    if not part:
        return jsonify({"ok": False, "error": "Part not found"}), 404

    data = request.get_json(silent=True) or {}

    # Validate and extract fields
    part_number = (data.get("part_number") or "").strip()
    if not part_number:
        return jsonify({"ok": False, "error": "Part number is required"}), 400

    # Дубль ищем только когда номер МЕНЯЕТСЯ. Правка парта с прежним номером
    # нового дубля не создаёт, а отказ запирал парт навсегда: стоило в базе
    # оказаться второму парту с тем же номером (двойной клик, старые данные,
    # деактивированная копия) — и ни цену, ни остаток, ни сам номер ни у
    # одного из них поправить было нельзя.
    if not same_text(part_number, part.get("part_number")):
        existing = find_duplicate_part(
            parts_coll.database, shop["_id"], part_number, exclude_id=pid
        )
        if existing:
            return jsonify({
                "ok": False,
                "error": duplicate_message("Part", existing.get("part_number"), existing),
            }), 409

    description = (data.get("description") or "").strip()
    reference = (data.get("reference") or "").strip()

    # Без parts.view_costs поле себестоимости в форме скрыто и клиент шлёт
    # 0 — сохраняем текущее значение, иначе правка описания обнуляла бы
    # средний cost.
    if has_permission("parts.view_costs"):
        average_cost = _parse_float(data.get("average_cost", 0.0), default=0.0)
        if average_cost < 0:
            return jsonify({"ok": False, "error": "Average cost cannot be negative"}), 400
    else:
        average_cost = _parse_float(part.get("average_cost"), default=0.0)

    has_selling_price = bool(data.get("has_selling_price", False))
    selling_price = _parse_float(data.get("selling_price", 0.0), default=0.0)
    if has_selling_price and selling_price < 0:
        return jsonify({"ok": False, "error": "Selling price cannot be negative"}), 400

    do_not_track_inventory = bool(data.get("do_not_track_inventory", False))
    in_stock = _parse_int(data.get("in_stock", 0), default=0)
    if not do_not_track_inventory and in_stock < 0:
        return jsonify({"ok": False, "error": "In stock cannot be negative"}), 400

    core_has_charge = data.get("core_has_charge", False)
    core_cost = _parse_float(data.get("core_cost", 0.0), default=0.0)
    if core_has_charge and core_cost < 0:
        return jsonify({"ok": False, "error": "Core cost cannot be negative"}), 400

    if do_not_track_inventory:
        core_has_charge = False
        core_cost = 0.0

    # Минимальный остаток + единица: поля, которых нет в payload, остаются
    # прежними (current=part), присланные — валидируются.
    stock_settings, err = _parse_part_stock_settings(data.get, do_not_track_inventory, current=part)
    if err:
        return jsonify({"ok": False, "error": err}), 400

    misc_has_charge = data.get("misc_has_charge", False)
    misc_charges = []
    if misc_has_charge:
        # Те же правила, что у формы и parts_api_create.
        misc_charges, err = _parse_misc_charges_json(data.get("misc_charges", []) or [])
        if err:
            return jsonify({"ok": False, "error": err}), 400

    # Validate references
    vendor_oid, err = (
        _validate_ref(vendors_coll, data.get("vendor_id", ""), "Vendor")
        if vendors_coll is not None
        else (None, None)
    )
    if err:
        return jsonify({"ok": False, "error": err}), 400

    category_oid, err = (
        _validate_ref(cats_coll, data.get("category_id", ""), "Category")
        if cats_coll is not None
        else (None, None)
    )
    if err:
        return jsonify({"ok": False, "error": err}), 400

    location_oid, err = (
        _validate_ref(locs_coll, data.get("location_id", ""), "Location")
        if locs_coll is not None
        else (None, None)
    )
    if err:
        return jsonify({"ok": False, "error": err}), 400

    # Update document
    now = utcnow()
    user_oid = _oid(session.get(SESSION_USER_ID))

    set_doc = {
            "part_number": part_number,
            "description": description or None,
            "reference": reference or None,
            "search_terms": build_parts_search_terms(part_number, description, reference),
            "vendor_id": vendor_oid,
            "category_id": category_oid,
            "location_id": location_oid,
            "do_not_track_inventory": bool(do_not_track_inventory),
            **stock_settings,
            "average_cost": float(average_cost),
            "has_selling_price": bool(has_selling_price),
            "selling_price": float(selling_price) if has_selling_price else None,
            "core_has_charge": bool(core_has_charge),
            "core_cost": float(core_cost) if core_has_charge else None,
            "misc_has_charge": bool(misc_has_charge),
            "misc_charges": misc_charges if misc_has_charge else [],
            "updated_at": now,
            "updated_by": user_oid,
    }
    was_tracked = not bool(part.get("do_not_track_inventory"))
    old_stock = int(part.get("in_stock") or 0)

    # Прямая правка остатка из формы (поле In stock) — отдельное право
    # parts.edit_stock_qty: по умолчанию только owner / general manager /
    # manager. Остальные меняют остаток через заказы, стоктейки, WO.
    if not do_not_track_inventory and in_stock != (old_stock if was_tracked else 0):
        if not has_permission("parts.edit_stock_qty"):
            return jsonify({
                "ok": False,
                "error": "You don't have permission to change the on-hand quantity. "
                         "Receive a parts order or run a stocktake, or ask a manager.",
                "required": "parts.edit_stock_qty",
            }), 403

    if do_not_track_inventory:
        if was_tracked:
            # Обнуляет раскладку по локациям и пишет движение tracking_off.
            disable_tracking(parts_coll.database, shop["_id"], part, user_id=user_oid)
        parts_coll.update_one({"_id": pid}, {"$set": set_doc, "$unset": {"in_stock": ""}})
    else:
        if not was_tracked:
            set_doc["in_stock"] = 0
        parts_coll.update_one({"_id": pid}, {"$set": set_doc})

        # Ручная правка остатка — дельтой через сервис (в primary-локацию).
        base_stock = old_stock if was_tracked else 0
        stock_delta = in_stock - base_stock
        if stock_delta:
            apply_stock_change(
                parts_coll.database, shop["_id"], pid, stock_delta,
                "manual_edit" if was_tracked else "initial",
                user_id=user_oid,
            )

    audit_log.log_event("update", "part", pid, label=audit_log.part_label(part),
                        changes=audit_log.diff_fields(part, set_doc, PART_AUDIT_FIELDS)
                        + ([audit_log.change("in_stock", old_stock, in_stock, "in stock")]
                           if (not do_not_track_inventory and in_stock != old_stock) else []),
                        details={"part_number": part_number})
    return jsonify({"ok": True, "message": "Part updated successfully"})


# -----------------------------
# Stock by location (раскладка остатка парта по локациям)
# -----------------------------

def _resolve_shop_location(locs_coll, shop, raw_id):
    """'' -> Unassigned (None); иначе ObjectId существующей локации магазина."""
    raw_id = str(raw_id or "").strip()
    if not raw_id:
        return None, None
    loc_oid = _oid(raw_id)
    if not loc_oid:
        return None, "Invalid location id"
    if locs_coll is None or not locs_coll.find_one({"_id": loc_oid, "shop_id": shop["_id"]}):
        return None, "Location not found"
    return loc_oid, None


@parts_bp.get("/api/<part_id>/locations")
@login_required
@permission_required("parts.view")
def parts_api_part_locations(part_id: str):
    """Раскладка остатка парта по локациям + дерево локаций для переноса."""
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop not configured"}), 400

    pid = _oid(part_id)
    if not pid:
        return jsonify({"ok": False, "error": "Invalid part id"}), 400

    part = parts_coll.find_one({"_id": pid, "shop_id": shop["_id"]})
    if not part:
        return jsonify({"ok": False, "error": "Part not found"}), 404

    shop_db = parts_coll.database
    paths = location_path_map(load_shop_locations(shop_db, shop["_id"], include_inactive=True))
    primary_id = str(part.get("location_id")) if part.get("location_id") else ""

    rows = []
    for row in get_location_breakdown(shop_db, shop["_id"], part):
        loc_id = row.get("location_id")
        loc_key = str(loc_id) if loc_id else ""
        rows.append({
            "location_id": loc_key,
            "location_name": paths.get(loc_key) or ("Unassigned" if not loc_key else "Deleted location"),
            "qty": int(row.get("qty") or 0),
            "is_primary": bool(loc_key) and loc_key == primary_id,
        })
    rows.sort(key=lambda r: (r["location_id"] == "", r["location_name"].lower()))

    tree = [
        {"id": item["id"], "path": item["path"], "depth": item["depth"]}
        for item in flatten_location_tree(load_shop_locations(shop_db, shop["_id"]))
    ]

    return jsonify({
        "ok": True,
        "part": {
            "id": str(pid),
            "part_number": str(part.get("part_number") or ""),
            "in_stock": int(part.get("in_stock") or 0),
            "do_not_track_inventory": bool(part.get("do_not_track_inventory")),
        },
        "rows": rows,
        "locations": tree,
    })


@parts_bp.post("/api/<part_id>/locations/transfer")
@login_required
@permission_required("parts.adjust_stock")
def parts_api_part_locations_transfer(part_id: str):
    """Перенос количества между локациями ('' = Unassigned). Итог in_stock не меняется."""
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop not configured"}), 400

    pid = _oid(part_id)
    if not pid:
        return jsonify({"ok": False, "error": "Invalid part id"}), 400
    if not parts_coll.find_one({"_id": pid, "shop_id": shop["_id"]}, {"_id": 1}):
        return jsonify({"ok": False, "error": "Part not found"}), 404

    data = request.get_json(silent=True) or {}
    qty = _parse_int(data.get("qty"), default=0)

    from_loc, err = _resolve_shop_location(locs_coll, shop, data.get("from_location_id"))
    if err:
        return jsonify({"ok": False, "error": err}), 400
    to_loc, err = _resolve_shop_location(locs_coll, shop, data.get("to_location_id"))
    if err:
        return jsonify({"ok": False, "error": err}), 400

    user_oid = _oid(session.get(SESSION_USER_ID))
    result = transfer_stock(
        parts_coll.database, shop["_id"], pid, qty, from_loc, to_loc, user_id=user_oid,
    )
    _moved = parts_coll.find_one({"_id": pid}, {"part_number": 1, "description": 1}) or {}
    if result.get("ok"):
        audit_log.log_event("update", "part", pid, label=audit_log.part_label(_moved),
                            summary=f"Stock moved between locations: {audit_log.part_label(_moved)} x {qty}",
                            details={"qty": qty, "from_location": str(from_loc or ""), "to_location": str(to_loc or ""), "part_number": _moved.get("part_number")})
    if not result["ok"]:
        return jsonify({"ok": False, "error": result.get("error") or "Transfer failed"}), 400
    return jsonify({"ok": True})


@parts_bp.post("/api/<part_id>/locations/adjust")
@login_required
@permission_required("parts.edit_stock_qty")
def parts_api_part_locations_adjust(part_id: str):
    """Установить фактическое количество в конкретной локации (ручная поправка)."""
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop not configured"}), 400

    pid = _oid(part_id)
    if not pid:
        return jsonify({"ok": False, "error": "Invalid part id"}), 400
    if not parts_coll.find_one({"_id": pid, "shop_id": shop["_id"]}, {"_id": 1}):
        return jsonify({"ok": False, "error": "Part not found"}), 404

    data = request.get_json(silent=True) or {}
    new_qty = _parse_int(data.get("qty"), default=None)
    if new_qty is None:
        return jsonify({"ok": False, "error": "Quantity is required"}), 400

    loc, err = _resolve_shop_location(locs_coll, shop, data.get("location_id"))
    if err:
        return jsonify({"ok": False, "error": err}), 400

    user_oid = _oid(session.get(SESSION_USER_ID))
    result = set_location_qty(
        parts_coll.database, shop["_id"], pid, loc, new_qty,
        movement_type="manual_edit", user_id=user_oid,
    )
    _adjusted = parts_coll.find_one({"_id": pid}, {"part_number": 1, "description": 1}) or {}
    if result.get("ok"):
        audit_log.log_event("update", "part", pid, label=audit_log.part_label(_adjusted),
                            summary=f"Stock adjusted manually: {audit_log.part_label(_adjusted)} -> {new_qty} in location (total {result.get('stock_after')})",
                            details={"new_qty": new_qty, "location": str(loc or ""), "stock_after": result.get("stock_after"), "part_number": _adjusted.get("part_number")})
    if not result["ok"]:
        return jsonify({"ok": False, "error": result.get("error") or "Adjust failed"}), 400
    return jsonify({"ok": True, "stock_after": result.get("stock_after")})


@parts_bp.post("/<part_id>/deactivate")
@login_required
@permission_required("parts.delete")
def parts_deactivate(part_id: str):
    """
    Удаление запчасти = деактивация (soft delete).
    """
    parts_coll, vendors_coll, cats_coll, locs_coll, orders_coll, shop, master = _parts_collections()
    if parts_coll is None or shop is None:
        flash("Shop database not configured for this shop.", "error")
        return redirect(url_for("parts.parts_page"))

    pid = _oid(part_id)
    if not pid:
        flash("Invalid part id.", "error")
        return redirect(url_for("parts.parts_page"))

    existing = parts_coll.find_one({"_id": pid})
    if not existing:
        flash("Part not found.", "error")
        return redirect(url_for("parts.parts_page"))

    if existing.get("is_active") is False:
        flash("Part is already deactivated.", "info")
        return redirect(url_for("parts.parts_page"))

    now = utcnow()
    user_oid = _oid(session.get(SESSION_USER_ID))

    parts_coll.update_one(
        {"_id": pid},
        {"$set": {
            "is_active": False,
            "updated_at": now,
            "updated_by": user_oid,
            "deactivated_at": now,
            "deactivated_by": user_oid,
        }},
    )

    flash("Part deactivated. It becomes active again when it is added to a parts order.", "success")
    audit_log.log_event("deactivate", "part", pid, label=audit_log.part_label(existing), details={"part_number": existing.get("part_number")})
    return redirect(url_for("parts.parts_page", status=request.form.get("status") or None))


# Ручного Restore для партов нет: неактивный парт возвращается в оборот
# только через парт-ордер (services/activation.py).
