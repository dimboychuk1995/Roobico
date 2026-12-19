from __future__ import annotations

from datetime import datetime, timedelta, timezone

from bson import ObjectId
from flask import current_app, request, redirect, url_for, flash, session, jsonify

from app.utils import audit_log, table_export
from app.blueprints.customers import customers_bp
from app.blueprints.customers.services import groups as customer_groups
from app.blueprints.customers.services import list_export
from app.blueprints.main.routes import _render_app_page
from app.extensions import get_master_db, get_mongo_client
from app.utils.auth import (
    login_required,
    SESSION_TENANT_ID,
    SESSION_USER_ID,
)
from app.utils.pagination import get_sort_params, paginate_find
from app.utils.mongo_search import build_regex_search_filter
from app.utils.entity_search import build_customer_search_terms, build_unit_search_terms
from app.utils.duplicates import (
    customer_display_name,
    duplicate_message,
    find_duplicate_customer,
    find_duplicate_unit,
    unit_duplicate_message,
)
from app.utils.permissions import has_permission, permission_required
from app.utils.display_datetime import format_date_mmddyyyy, format_preferred_shop_date
from app.utils.date_filters import build_date_range_filters
from app.utils.contacts import (
    build_contacts_from_form,
    build_contacts_from_payload,
    build_customer_legacy_contact_fields,
    contact_full_name,
    get_contacts,
    get_main_contact,
    get_main_contact_email,
    get_main_contact_phone,
    has_contact_name,
)


def utcnow():
    return datetime.now(timezone.utc)


def _round2(value):
    try:
        return round(float(value or 0) + 1e-12, 2)
    except Exception:
        return 0.0


def _fmt_dt_label(dt):
    return format_date_mmddyyyy(dt)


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


def _append_and_filter(query: dict, extra_filter: dict):
    if not extra_filter:
        return query
    return {"$and": [query, extra_filter]}


def _build_created_at_range_filter(created_from=None, created_to_exclusive=None):
    created_filter = {}
    if created_from:
        created_filter["$gte"] = created_from
    if created_to_exclusive:
        created_filter["$lt"] = created_to_exclusive
    if not created_filter:
        return None
    return {"created_at": created_filter}


def _build_preferred_date_range_filter(date_field: str, created_from=None, created_to_exclusive=None):
    created_filter = _build_created_at_range_filter(created_from, created_to_exclusive)
    if not created_filter:
        return None

    range_filter = created_filter["created_at"]
    return {
        "$or": [
            {date_field: range_filter},
            {date_field: {"$exists": False}, "created_at": range_filter},
            {date_field: None, "created_at": range_filter},
        ]
    }


def _fmt_preferred_dt_label(primary_dt, fallback_dt):
    return format_preferred_shop_date(primary_dt, fallback=fallback_dt)


def _get_customer_work_orders_totals(shop_db, query: dict):
    pipeline = [
        {"$match": query},
        {
            "$lookup": {
                "from": "work_order_payments",
                "let": {"wid": "$_id"},
                "pipeline": [
                    {
                        "$match": {
                            "$expr": {
                                "$and": [
                                    {"$eq": ["$work_order_id", "$$wid"]},
                                    {"$eq": ["$is_active", True]},
                                ]
                            }
                        }
                    },
                    {"$group": {"_id": None, "paid": {"$sum": {"$ifNull": ["$amount", 0]}}}},
                ],
                "as": "_pay",
            }
        },
        {
            "$addFields": {
                "_grand": {"$ifNull": ["$totals.grand_total", {"$ifNull": ["$grand_total", 0]}]},
                "_labor": {"$ifNull": ["$totals.labor_total", {"$ifNull": ["$labor_total", 0]}]},
                "_parts": {"$ifNull": ["$totals.parts_total", {"$ifNull": ["$parts_total", 0]}]},
                "_paid": {"$ifNull": [{"$arrayElemAt": ["$_pay.paid", 0]}, 0]},
            }
        },
        {
            "$addFields": {
                # Per-WO floor: unpaid never goes below 0 even if a WO is overpaid.
                "_unpaid": {"$max": [0, {"$subtract": ["$_grand", "$_paid"]}]},
                # Cap paid at grand total to keep paid + unpaid == grand.
                "_paidc": {"$min": ["$_grand", "$_paid"]},
            }
        },
        {
            "$group": {
                "_id": None,
                "labor_total": {"$sum": "$_labor"},
                "parts_total": {"$sum": "$_parts"},
                "grand_total": {"$sum": "$_grand"},
                "paid_total": {"$sum": "$_paidc"},
                "unpaid_total": {"$sum": "$_unpaid"},
            }
        },
    ]

    rows = list(shop_db.work_orders.aggregate(pipeline))
    if not rows:
        return {
            "labor_total": 0.0,
            "parts_total": 0.0,
            "grand_total": 0.0,
            "paid_total": 0.0,
            "unpaid_total": 0.0,
        }

    row = rows[0] if isinstance(rows[0], dict) else {}
    return {
        "labor_total": _round2(row.get("labor_total") or 0),
        "parts_total": _round2(row.get("parts_total") or 0),
        "grand_total": _round2(row.get("grand_total") or 0),
        "paid_total": _round2(row.get("paid_total") or 0),
        "unpaid_total": _round2(row.get("unpaid_total") or 0),
    }


def _get_customer_payments_totals(shop_db, query: dict):
    pipeline = [
        {"$match": query},
        {
            "$group": {
                "_id": None,
                "amount_total": {"$sum": {"$ifNull": ["$amount", 0]}},
            }
        },
    ]

    rows = list(shop_db.work_order_payments.aggregate(pipeline))
    if not rows:
        return {"amount_total": 0.0}

    row = rows[0] if isinstance(rows[0], dict) else {}
    return {"amount_total": _round2(row.get("amount_total") or 0)}


def _customer_label(customer: dict) -> str:
    company = (customer.get("company_name") or "").strip()
    if company:
        return company
    full_name = contact_full_name(get_main_contact(customer, entity_type="customer"))
    return full_name or "-"


def _decorate_customer(customer: dict) -> dict:
    contacts = get_contacts(customer, entity_type="customer")
    main_contact = get_main_contact(customer, entity_type="customer") or {}
    customer["contacts"] = contacts
    customer["main_contact_name"] = contact_full_name(main_contact) or ""
    customer["main_contact_phone"] = get_main_contact_phone(customer, entity_type="customer")
    customer["main_contact_email"] = get_main_contact_email(customer, entity_type="customer")
    return customer


def _unit_label(unit: dict) -> str:
    bits = []
    if unit.get("unit_number"):
        bits.append(str(unit.get("unit_number")))
    if unit.get("year"):
        bits.append(str(unit.get("year")))
    if unit.get("make"):
        bits.append(str(unit.get("make")))
    if unit.get("model"):
        bits.append(str(unit.get("model")))
    if unit.get("vin"):
        bits.append(f"VIN {unit.get('vin')}")
    return " • ".join([x for x in bits if x]) or "-"


def _resolve_default_labor_rate_id(shop_db, shop_id: ObjectId) -> ObjectId | None:
    """
    Resolve the shop default labor rate for a customer.
    Order:
      1) active "standard" rate for the shop
      2) first active rate (sorted by name)
      3) only for a shop without a single labor_rates document (never seeded):
         seed the default rates and re-pick "standard"
    Returns None when the shop deliberately deactivated all of its rates — such a
    shop is left untouched (no write on every GET /customers).
    """
    if shop_db is None or not shop_id:
        return None

    doc = shop_db.labor_rates.find_one(
        {"shop_id": shop_id, "is_active": True, "code": "standard"},
        {"_id": 1},
    )
    if doc:
        return doc["_id"]

    doc = shop_db.labor_rates.find_one(
        {"shop_id": shop_id, "is_active": True},
        {"_id": 1},
        sort=[("name", 1)],
    )
    if doc:
        return doc["_id"]

    # Last-resort, only for a shop without a single labor rate (never seeded):
    # seed the defaults so customers always have a rate. A shop that deactivated
    # all of its rates on purpose must not get a write on every GET /customers.
    if shop_db.labor_rates.count_documents({"shop_id": shop_id}, limit=1) == 0:
        try:
            from app.blueprints.tenant.routes import seed_labor_rates
            seed_labor_rates(shop_db, shop_id)
        except Exception:
            current_app.logger.exception("seed_labor_rates failed for shop %s", shop_id)

    doc = shop_db.labor_rates.find_one(
        {"shop_id": shop_id, "is_active": True, "code": "standard"},
        {"_id": 1},
    ) or shop_db.labor_rates.find_one(
        {"shop_id": shop_id, "is_active": True},
        {"_id": 1},
        sort=[("name", 1)],
    )
    return doc["_id"] if doc else None


def _get_pricing_scales(shop_db, shop_id: ObjectId) -> list[dict]:
    """List all pricing-rule scales for a shop, sorted by created_at."""
    if shop_db is None or not shop_id:
        return []
    out = []
    for d in shop_db.parts_pricing_rules.find({"shop_id": shop_id}).sort("created_at", 1):
        out.append({
            "id": str(d.get("_id")),
            "name": d.get("name") or "Default",
            "is_default": bool(d.get("is_default", False)),
        })
    return out


def _resolve_default_pricing_rule_id(shop_db, shop_id: ObjectId):
    """Return the ObjectId of the shop's default pricing scale (or any first one)."""
    if shop_db is None or not shop_id:
        return None
    doc = (
        shop_db.parts_pricing_rules.find_one({"shop_id": shop_id, "is_default": True}, {"_id": 1})
        or shop_db.parts_pricing_rules.find_one({"shop_id": shop_id, "is_active": True}, {"_id": 1}, sort=[("created_at", 1)])
        or shop_db.parts_pricing_rules.find_one({"shop_id": shop_id}, {"_id": 1}, sort=[("created_at", 1)])
    )
    return doc["_id"] if doc else None


def _validate_customer_pricing_rule_id(shop_db, shop_id: ObjectId, raw_value: str):
    """
    Resolve a submitted pricing_rule_id form value to a valid ObjectId for this shop,
    or fall back to the shop's default scale. Returns (object_id_or_None, error_message_or_None).
    """
    raw = (raw_value or "").strip()
    if raw:
        oid_val = _oid(raw)
        if not oid_val:
            return None, "Selected pricing scale is invalid."
        exists = shop_db.parts_pricing_rules.count_documents({"_id": oid_val, "shop_id": shop_id})
        if not exists:
            return None, "Selected pricing scale is invalid."
        return oid_val, None
    return _resolve_default_pricing_rule_id(shop_db, shop_id), None


def _validate_customer_labor_rate_id(shop_db, shop_id: ObjectId, raw_value, current=None):
    """
    Resolve a submitted default_labor_rate value to an ACTIVE labor rate of this shop.
    An empty value keeps ``current`` (when it is an ObjectId) or falls back to the
    shop default rate — a customer's default labor rate is never empty.
    Returns (object_id_or_None, error_message_or_None).
    """
    raw = str(raw_value or "").strip()
    if raw:
        oid_val = _oid(raw)
        if not oid_val:
            return None, "Selected default labor rate is invalid."
        exists = shop_db.labor_rates.count_documents(
            {"_id": oid_val, "shop_id": shop_id, "is_active": True}
        )
        if not exists:
            return None, "Selected default labor rate is invalid."
        return oid_val, None

    rate_id = current if isinstance(current, ObjectId) else None
    if not rate_id:
        rate_id = _resolve_default_labor_rate_id(shop_db, shop_id)
    if not rate_id:
        return None, "No labor rates configured for this shop. Please create at least one labor rate first."
    return rate_id, None


def _get_labor_rates(shop_db, shop_id: ObjectId) -> list[dict]:
    rows = list(
        shop_db.labor_rates.find({"shop_id": shop_id, "is_active": True}).sort([("name", 1)])
    )
    out = []
    for r in rows:
        code = str(r.get("code") or "").strip()
        if not code:
            continue
        out.append(
            {
                "id": str(r.get("_id")),
                "code": code,
                "name": str(r.get("name") or code).strip(),
                "hourly_rate": _round2(r.get("hourly_rate")),
            }
        )
    return out


def _order_grand_total(order: dict) -> float:
    totals = order.get("totals") if isinstance(order.get("totals"), dict) else {}
    if totals.get("grand_total") is not None:
        return _round2(totals.get("grand_total"))
    return _round2(order.get("grand_total"))


def _build_paid_map(payments_coll, work_order_ids: list[ObjectId]) -> dict[ObjectId, float]:
    if not work_order_ids:
        return {}

    pipeline = [
        {
            "$match": {
                "work_order_id": {"$in": work_order_ids},
                "is_active": True,
            }
        },
        {
            "$group": {
                "_id": "$work_order_id",
                "paid_total": {"$sum": "$amount"},
            }
        },
    ]

    out = {}
    for row in payments_coll.aggregate(pipeline):
        out[row.get("_id")] = _round2(row.get("paid_total"))
    return out


def _attach_customers_current_balances(customers: list[dict], shop_db, shop_id: ObjectId):
    if not customers:
        return

    customer_ids = [c.get("_id") for c in customers if c.get("_id")]
    if not customer_ids:
        return

    work_orders = list(
        shop_db.work_orders.find(
            {
                "shop_id": shop_id,
                "customer_id": {"$in": customer_ids},
                "is_active": True,
            },
            {
                "_id": 1,
                "customer_id": 1,
                "totals": 1,
                "grand_total": 1,
            },
        )
    )

    work_order_ids = [wo.get("_id") for wo in work_orders if wo.get("_id")]
    paid_map = _build_paid_map(shop_db.work_order_payments, work_order_ids)

    balances_by_customer = {cid: 0.0 for cid in customer_ids}
    for wo in work_orders:
        cid = wo.get("customer_id")
        wo_id = wo.get("_id")
        if not cid or not wo_id:
            continue

        grand_total = _order_grand_total(wo)
        paid_amount = _round2(paid_map.get(wo_id, 0.0))
        remaining = _round2(grand_total - paid_amount)
        if remaining > 0:
            balances_by_customer[cid] = _round2(balances_by_customer.get(cid, 0.0) + remaining)

    for customer in customers:
        customer["current_balance"] = _round2(balances_by_customer.get(customer.get("_id"), 0.0))


def _customer_current_balance(shop_db, shop_id: ObjectId, customer_id: ObjectId) -> float:
    query = {
        "shop_id": shop_id,
        "customer_id": customer_id,
        "is_active": True,
    }
    all_orders = list(
        shop_db.work_orders.find(
            query,
            {"_id": 1, "totals": 1, "grand_total": 1},
        )
    )
    all_order_ids = [wo.get("_id") for wo in all_orders if wo.get("_id")]
    all_paid_map = _build_paid_map(shop_db.work_order_payments, all_order_ids)

    current_balance = 0.0
    for wo in all_orders:
        wo_id = wo.get("_id")
        grand_total = _order_grand_total(wo)
        paid_amount = _round2(all_paid_map.get(wo_id, 0.0))
        remaining = _round2(grand_total - paid_amount)
        if remaining > 0:
            current_balance = _round2(current_balance + remaining)

    return current_balance


def _empty_pagination(page: int, per_page: int):
    return {
        "page": max(1, int(page or 1)),
        "per_page": max(1, int(per_page or 20)),
        "total": 0,
        "pages": 1,
        "has_prev": False,
        "has_next": False,
        "prev_page": 1,
        "next_page": 1,
    }


from app.utils.tenant import (
    oid as _oid,
    tenant_id_variants as _tenant_id_variants,
    get_active_shop as _get_active_shop,
    get_shop_db as _get_shop_db,
)


def _customers_collection():
    master = get_master_db()
    db, shop = _get_shop_db(master)
    if db is None:
        return None, None, None
    return db.customers, shop, master


def _parse_status_filter(raw) -> str:
    """Общий фильтр списков: active (по умолчанию) / inactive / all."""
    status = (raw or "active").strip().lower()
    return status if status in ("active", "inactive", "all") else "active"


def _status_query(status: str) -> dict:
    """Mongo-условие по is_active для значения фильтра. Документы без поля
    is_active считаются активными."""
    if status == "inactive":
        return {"is_active": False}
    if status == "all":
        return {}
    return {"is_active": {"$ne": False}}


@customers_bp.get("/customers")
@login_required
@permission_required("customers.view")
def customers_page():
    coll, shop, master = _customers_collection()
    if coll is None or shop is None:
        flash("Shop database not configured for this shop.", "error")
        return redirect(url_for("dashboard.dashboard"))

    q = (request.args.get("q") or "").strip()
    # ?export=csv|xlsx — тот же список файлом: вся выборка одной «страницей».
    export_fmt = table_export.requested()
    page, per_page = table_export.list_pagination(request.args, default_per_page=20, max_per_page=100)

    # Общий фильтр статуса: active (по умолчанию) / inactive / all.
    status = _parse_status_filter(request.args.get("status"))
    query = _status_query(status)
    search_filter = build_regex_search_filter(
        q,
        text_fields=[
            "company_name",
            "first_name",
            "last_name",
            "phone",
            "email",
            "contacts.first_name",
            "contacts.last_name",
            "contacts.phone",
            "contacts.email",
            "address",
            "default_labor_rate",
        ],
        object_id_fields=["_id", "shop_id", "tenant_id", "created_by", "updated_by"],
    )
    if search_filter:
        query = {"$and": [query, search_filter]} if query else search_filter

    # Фильтр по группам клиентов (показать только / скрыть). Групп в магазине
    # нет — group_filter None, и фильтр на странице не рисуется.
    group_filt, groups, group_filter = customer_groups.load_group_filter(coll.database, shop["_id"], request.args)
    group_cond = customer_groups.customers_condition(group_filt, groups)
    if group_cond:
        query = {"$and": [query, group_cond]} if query else group_cond

    customers, pagination = paginate_find(
        coll,
        query,
        get_sort_params(request.args, [("is_active", -1), ("company_name", 1), ("last_name", 1), ("first_name", 1), ("created_at", -1)], ["company_name", "last_name", "first_name", "created_at", "is_active"]),
        page,
        per_page,
    )

    group_names = {g["id"]: g["name"] for g in groups}
    for customer in customers:
        _decorate_customer(customer)
        customer["group_name"] = group_names.get(str(customer.get("group_id") or ""), "")

    if export_fmt:
        # Баланс — деньги: в файле он есть только у того, кому страница
        # показывает колонку Current Balance (work_orders.view_costs).
        show_balance = has_permission("work_orders.view_costs")
        if show_balance:
            _attach_customers_current_balances(customers, coll.database, shop["_id"])
        return table_export.send(export_fmt, "customers", list_export.customer_columns(show_balance), customers)

    sort_by = (request.args.get("sort_by") or "").strip()
    sort_dir = (request.args.get("sort_dir") or "").strip()

    pricing_scales = _get_pricing_scales(coll.database, shop["_id"])
    default_pricing_rule_id = _resolve_default_pricing_rule_id(coll.database, shop["_id"])
    default_pricing_rule_id_str = str(default_pricing_rule_id) if default_pricing_rule_id else ""

    # Add Customer dialog: the shop default rate ("standard") is preselected.
    # Resolve it first — it seeds the default rates when the shop has none yet.
    default_labor_rate_id = _resolve_default_labor_rate_id(coll.database, shop["_id"])
    labor_rates = _get_labor_rates(coll.database, shop["_id"])

    return _render_app_page(
        "public/customers.html",
        active_page="customers",
        customers=customers,
        pagination=pagination,
        q=q,
        status=status,
        sort_by=sort_by,
        sort_dir=sort_dir,
        pricing_scales=pricing_scales,
        default_pricing_rule_id=default_pricing_rule_id_str,
        labor_rates=labor_rates,
        default_labor_rate_id=str(default_labor_rate_id or ""),
        customer_groups=groups,
        group_filter=group_filter,
    )


@customers_bp.get("/customers/api/balances")
@login_required
@permission_required("work_orders.view_costs")
def customers_balances_api():
    """Баланс клиента = неоплаченные тоталы WO: это деньги, поэтому право то
    же, что на просмотр цен в WO (customers.view без view_costs его не даёт)."""
    coll, shop, master = _customers_collection()
    if coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop not configured"}), 400

    raw_ids = request.args.getlist("ids")
    if not raw_ids:
        raw_ids = request.args.get("ids", "").split(",")

    customer_ids = []
    for raw in raw_ids:
        cid = _oid(raw.strip())
        if cid:
            customer_ids.append(cid)

    if not customer_ids:
        return jsonify({"ok": True, "balances": {}})

    shop_db = coll.database
    work_orders = list(
        shop_db.work_orders.find(
            {
                "shop_id": shop["_id"],
                "customer_id": {"$in": customer_ids},
                "is_active": True,
            },
            {"_id": 1, "customer_id": 1, "totals": 1, "grand_total": 1},
        )
    )

    work_order_ids = [wo.get("_id") for wo in work_orders if wo.get("_id")]
    paid_map = _build_paid_map(shop_db.work_order_payments, work_order_ids)

    balances = {str(cid): 0.0 for cid in customer_ids}
    for wo in work_orders:
        cid = wo.get("customer_id")
        wo_id = wo.get("_id")
        if not cid or not wo_id:
            continue
        grand_total = _order_grand_total(wo)
        paid_amount = _round2(paid_map.get(wo_id, 0.0))
        remaining = _round2(grand_total - paid_amount)
        if remaining > 0:
            balances[str(cid)] = _round2(balances.get(str(cid), 0.0) + remaining)

    return jsonify({"ok": True, "balances": balances})


@customers_bp.get("/customers/<customer_id>")
@login_required
@permission_required("customers.view")
def customer_details_page(customer_id):
    coll, shop, master = _customers_collection()
    if coll is None or shop is None:
        flash("Shop database not configured for this shop.", "error")
        return redirect(url_for("customers.customers_page"))

    cid = _oid(customer_id)
    if not cid:
        flash("Invalid customer id.", "error")
        return redirect(url_for("customers.customers_page"))

    customer = coll.find_one({"_id": cid, "shop_id": shop["_id"]})
    if not customer:
        flash("Customer not found.", "error")
        return redirect(url_for("customers.customers_page"))

    tab = (request.args.get("tab") or "work_orders").strip().lower()
    allowed_tabs = {"work_orders", "units", "payments", "estimates", "details"}
    # Платежи и сметы — деньги: без work_orders.view_costs этих вкладок нет
    # (шаблон прячет и суммы в остальных вкладках по тому же флагу).
    can_view_costs = has_permission("work_orders.view_costs")
    if not can_view_costs:
        allowed_tabs -= {"payments", "estimates"}
    # Фильтр статуса для вкладки Units: active (по умолчанию) / inactive / all.
    unit_status = _parse_status_filter(request.args.get("status"))
    if tab not in allowed_tabs:
        tab = "work_orders"

    q = (request.args.get("q") or "").strip()
    paid_status = (request.args.get("paid_status") or "all").strip().lower()
    if paid_status not in ("all", "paid", "unpaid"):
        paid_status = "all"

    date_filters = _get_date_range_filters(request.args)
    date_from = date_filters["date_from"]
    date_to = date_filters["date_to"]
    date_preset = date_filters["date_preset"]
    created_from = date_filters["created_from"]
    created_to_exclusive = date_filters["created_to_exclusive"]

    # ?export=csv|xlsx — таблица активной вкладки файлом: вся выборка одной
    # «страницей» (документы WO идут с проекцией, без labors — они лёгкие).
    export_fmt = table_export.requested()
    page, per_page = table_export.list_pagination(request.args, default_per_page=20, max_per_page=100)
    shop_db = coll.database
    labor_rates = _get_labor_rates(shop_db, shop["_id"])
    labor_rates_by_id = {x.get("id"): x for x in labor_rates if x.get("id")}
    labor_rates_by_code = {x.get("code"): x for x in labor_rates if x.get("code")}

    selected_rate = None
    raw_default_rate = customer.get("default_labor_rate")
    if isinstance(raw_default_rate, ObjectId):
        selected_rate = labor_rates_by_id.get(str(raw_default_rate))
    else:
        # Backward compatibility for legacy string values stored before migration.
        legacy_code = str(raw_default_rate or "").strip().lower()
        if legacy_code == "standart":
            legacy_code = "standard"
        selected_rate = labor_rates_by_code.get(legacy_code)

    selected_rate_name = (selected_rate or {}).get("name") or "-"
    selected_rate_id = (selected_rate or {}).get("id") or ""

    pricing_scales = _get_pricing_scales(shop_db, shop["_id"])
    raw_pricing_rule_id = customer.get("pricing_rule_id")
    if isinstance(raw_pricing_rule_id, ObjectId):
        selected_pricing_rule_id = str(raw_pricing_rule_id)
    else:
        selected_pricing_rule_id = ""
    if not selected_pricing_rule_id or not any(s["id"] == selected_pricing_rule_id for s in pricing_scales):
        # Fall back to shop default for display purposes (so the dropdown is never empty).
        default_id = _resolve_default_pricing_rule_id(shop_db, shop["_id"])
        selected_pricing_rule_id = str(default_id) if default_id else ""
    selected_pricing_rule_name = next(
        (s["name"] for s in pricing_scales if s["id"] == selected_pricing_rule_id),
        "-",
    )

    customer_view = {
        "id": str(customer.get("_id")),
        "label": _customer_label(customer),
        "company_name": customer.get("company_name") or "",
        "first_name": (main_contact := (get_main_contact(customer, entity_type="customer") or {})).get("first_name") or "",
        "last_name": main_contact.get("last_name") or "",
        "phone": get_main_contact_phone(customer, entity_type="customer") or "",
        "email": get_main_contact_email(customer, entity_type="customer") or "",
        "contacts": get_contacts(customer, entity_type="customer"),
        "address": customer.get("address") or "",
        "taxable": bool(customer.get("taxable", False)),
        "default_labor_rate": str(customer.get("default_labor_rate")) if isinstance(customer.get("default_labor_rate"), ObjectId) else "",
        "default_labor_rate_id": selected_rate_id,
        "is_active": customer.get("is_active", True),
        "created_at": _fmt_dt_label(customer.get("created_at")),
        "updated_at": _fmt_dt_label(customer.get("updated_at")),
        "current_balance": None,
        "default_labor_rate_name": selected_rate_name,
        "pricing_rule_id": selected_pricing_rule_id,
        "pricing_rule_name": selected_pricing_rule_name,
        "override_part_selling_price": bool(customer.get("override_part_selling_price", False)),
    }
    groups = customer_groups.list_groups(shop_db, shop["_id"])
    group_names = {g["id"]: g["name"] for g in groups}
    customer_view["group_id"] = str(customer.get("group_id") or "") if str(customer.get("group_id") or "") in group_names else ""
    customer_view["group_name"] = group_names.get(customer_view["group_id"], "")

    tab_items = []
    tab_pagination = None
    work_orders_totals = {"labor_total": 0.0, "parts_total": 0.0, "grand_total": 0.0}
    payments_totals = {"amount_total": 0.0}
    estimates_totals = {"labor_total": 0.0, "parts_total": 0.0, "grand_total": 0.0}

    if tab == "work_orders":
        wo_query = {
            "shop_id": shop["_id"],
            "customer_id": cid,
            "is_active": True,
        }
        if paid_status == "paid":
            wo_query["status"] = "paid"
        elif paid_status == "unpaid":
            wo_query["status"] = {"$ne": "paid"}

        wo_search = build_regex_search_filter(
            q,
            text_fields=["status"],
            numeric_fields=["wo_number", "grand_total", "totals.grand_total", "totals.parts_total", "totals.labor_total"],
            object_id_fields=["_id", "unit_id", "customer_id", "shop_id", "tenant_id"],
        )
        if wo_search:
            wo_query = {"$and": [wo_query, wo_search]}

        created_at_filter = _build_preferred_date_range_filter("work_order_date", created_from, created_to_exclusive)
        if created_at_filter:
            wo_query = _append_and_filter(wo_query, created_at_filter)

        if not export_fmt:  # тоталы нужны только подвалу таблицы
            work_orders_totals = _get_customer_work_orders_totals(shop_db, wo_query)

        work_orders, tab_pagination = paginate_find(
            shop_db.work_orders,
            wo_query,
            get_sort_params(request.args, [("work_order_date", -1), ("created_at", -1)], ["wo_number", "status", "work_order_date", "grand_total", "created_at"]),
            page,
            per_page,
            projection={
                "wo_number": 1,
                "status": 1,
                "work_order_date": 1,
                "created_at": 1,
                "totals": 1,
                "grand_total": 1,
                "unit_id": 1,
            },
        )
        page_wo_ids = [wo.get("_id") for wo in work_orders if wo.get("_id")]
        paid_map = _build_paid_map(shop_db.work_order_payments, page_wo_ids)

        unit_ids = [wo.get("unit_id") for wo in work_orders if wo.get("unit_id")]
        units_map = {}
        if unit_ids:
            for unit in shop_db.units.find({"_id": {"$in": unit_ids}}):
                units_map[unit.get("_id")] = _unit_label(unit)

        for wo in work_orders:
            wo_id = wo.get("_id")
            grand_total = _order_grand_total(wo)
            paid_amount = _round2(paid_map.get(wo_id, 0.0))
            remaining = _round2(grand_total - paid_amount)
            if remaining < 0:
                remaining = 0.0
            tab_items.append(
                {
                    "id": str(wo_id),
                    "wo_number": wo.get("wo_number") or "-",
                    "status": (wo.get("status") or "open").strip().lower(),
                    "created_at": _fmt_preferred_dt_label(wo.get("work_order_date"), wo.get("created_at")),
                    "unit": units_map.get(wo.get("unit_id")) or "-",
                    "grand_total": grand_total,
                    "paid_amount": paid_amount,
                    "remaining_balance": remaining,
                }
            )

    elif tab == "units":
        units_query = {
            "shop_id": shop["_id"],
            "customer_id": cid,
            **_status_query(unit_status),
        }
        units_search = build_regex_search_filter(
            q,
            text_fields=["unit_number", "make", "model", "vin", "type"],
            numeric_fields=["year", "mileage"],
            object_id_fields=["_id", "customer_id", "shop_id", "tenant_id"],
        )
        if units_search:
            units_query = {"$and": [units_query, units_search]}

        units, tab_pagination = paginate_find(
            shop_db.units,
            units_query,
            get_sort_params(request.args, [("created_at", -1)], ["unit_number", "vin", "mileage", "created_at"]),
            page,
            per_page,
            projection={
                "unit_number": 1,
                "year": 1,
                "make": 1,
                "model": 1,
                "vin": 1,
                "mileage": 1,
                "created_at": 1,
                "is_active": 1,
            },
        )

        for u in units:
            tab_items.append(
                {
                    "id": str(u.get("_id")),
                    "unit_number": u.get("unit_number") or "-",
                    "label": _unit_label(u),
                    # Год / марка / модель на экране свёрнуты в label; отдельно
                    # они нужны файлу экспорта.
                    "year": u.get("year"),
                    "make": u.get("make") or "",
                    "model": u.get("model") or "",
                    "vin": u.get("vin") or "-",
                    # Без прочерков — для префилла диалога инспекции.
                    "raw_unit_number": u.get("unit_number") or "",
                    "raw_vin": u.get("vin") or "",
                    "mileage": u.get("mileage") if u.get("mileage") is not None else "-",
                    "created_at": _fmt_dt_label(u.get("created_at")),
                    "is_active": u.get("is_active") is not False,
                }
            )

    elif tab == "payments":
        wo_rows = list(
            shop_db.work_orders.find(
                {
                    "shop_id": shop["_id"],
                    "customer_id": cid,
                    "is_active": True,
                },
                {"_id": 1, "wo_number": 1},
            )
        )

        wo_ids = [wo.get("_id") for wo in wo_rows if wo.get("_id")]
        wo_map = {wo.get("_id"): wo.get("wo_number") for wo in wo_rows if wo.get("_id")}

        if wo_ids:
            payments_query = {
                "shop_id": shop["_id"],
                "work_order_id": {"$in": wo_ids},
                "is_active": True,
            }
            payments_search = build_regex_search_filter(
                q,
                text_fields=["payment_method", "notes"],
                numeric_fields=["amount"],
                object_id_fields=["_id", "work_order_id", "shop_id", "created_by"],
            )
            if q:
                wo_id_matches = [wo_id for wo_id, wo_num in wo_map.items() if q.lower() in str(wo_num or "").lower()]
                extra = []
                if wo_id_matches:
                    extra.append({"work_order_id": {"$in": wo_id_matches}})
                if payments_search and extra:
                    payments_query = {"$and": [payments_query, {"$or": [payments_search, *extra]}]}
                elif payments_search:
                    payments_query = {"$and": [payments_query, payments_search]}
                elif extra:
                    payments_query = {"$and": [payments_query, {"$or": extra}]}
            elif payments_search:
                payments_query = {"$and": [payments_query, payments_search]}

            created_at_filter = _build_preferred_date_range_filter("payment_date", created_from, created_to_exclusive)
            if created_at_filter:
                payments_query = _append_and_filter(payments_query, created_at_filter)

            if not export_fmt:
                payments_totals = _get_customer_payments_totals(shop_db, payments_query)

            payments, tab_pagination = paginate_find(
                shop_db.work_order_payments,
                payments_query,
                get_sort_params(request.args, [("payment_date", -1), ("created_at", -1)], ["amount", "payment_method", "payment_date", "created_at"]),
                page,
                per_page,
                projection={
                    "work_order_id": 1,
                    "amount": 1,
                    "payment_method": 1,
                    "notes": 1,
                    "payment_date": 1,
                    "created_at": 1,
                },
            )

            for p in payments:
                tab_items.append(
                    {
                        "id": str(p.get("_id")),
                        "work_order_id": str(p.get("work_order_id")) if p.get("work_order_id") else "",
                        "wo_number": wo_map.get(p.get("work_order_id")) or "-",
                        "amount": _round2(p.get("amount")),
                        "payment_method": (p.get("payment_method") or "cash").replace("_", " "),
                        "notes": p.get("notes") or "",
                        "created_at": _fmt_preferred_dt_label(p.get("payment_date"), p.get("created_at")),
                    }
                )
        else:
            tab_pagination = _empty_pagination(page, per_page)

    elif tab == "estimates":
        estimate_statuses = ["estimate", "estimated", "quote", "quoted"]
        estimate_query = {
            "shop_id": shop["_id"],
            "customer_id": cid,
            "is_active": True,
            "status": {"$in": estimate_statuses},
        }
        estimate_search = build_regex_search_filter(
            q,
            text_fields=["status"],
            numeric_fields=["wo_number", "grand_total", "totals.grand_total", "totals.parts_total", "totals.labor_total"],
            object_id_fields=["_id", "unit_id", "customer_id", "shop_id", "tenant_id"],
        )
        if estimate_search:
            estimate_query = {"$and": [estimate_query, estimate_search]}

        created_at_filter = _build_preferred_date_range_filter("work_order_date", created_from, created_to_exclusive)
        if created_at_filter:
            estimate_query = _append_and_filter(estimate_query, created_at_filter)

        if not export_fmt:
            estimates_totals = _get_customer_work_orders_totals(shop_db, estimate_query)

        estimates, tab_pagination = paginate_find(
            shop_db.work_orders,
            estimate_query,
            get_sort_params(request.args, [("work_order_date", -1), ("created_at", -1)], ["wo_number", "status", "work_order_date", "grand_total", "created_at"]),
            page,
            per_page,
            projection={
                "wo_number": 1,
                "status": 1,
                "work_order_date": 1,
                "created_at": 1,
                "totals": 1,
                "grand_total": 1,
                "unit_id": 1,
            },
        )

        unit_ids = [wo.get("unit_id") for wo in estimates if wo.get("unit_id")]
        units_map = {}
        if unit_ids:
            for unit in shop_db.units.find({"_id": {"$in": unit_ids}}):
                units_map[unit.get("_id")] = _unit_label(unit)

        for wo in estimates:
            tab_items.append(
                {
                    "id": str(wo.get("_id")),
                    "wo_number": wo.get("wo_number") or "-",
                    "status": (wo.get("status") or "estimate").strip().lower(),
                    "created_at": _fmt_preferred_dt_label(wo.get("work_order_date"), wo.get("created_at")),
                    "unit": units_map.get(wo.get("unit_id")) or "-",
                    "grand_total": _order_grand_total(wo),
                }
            )

    else:
        tab_pagination = _empty_pagination(page, per_page)

    # Годовая инспекция из списка юнитов — общая модалка (avi_*).
    from app.blueprints.work_orders.services.inspections import (
        VEHICLE_TYPE_COMPONENT_DEFAULTS,
        annual_inspection_checklist,
    )
    from app.utils.display_datetime import get_active_shop_today_iso

    # Механик-режим (нет view_costs) статус paid не видит нигде — в списке
    # WO клиента он показывается как completed.
    if not can_view_costs:
        for item in tab_items:
            if isinstance(item, dict) and item.get("status") == "paid":
                item["status"] = "completed"

    if export_fmt:
        # Файл — таблица активной вкладки; суммы и вкладки Payments /
        # Estimates — только с правом на цены, как на самой странице.
        export_file = list_export.customer_tab_file(tab, customer_view["label"], can_view_costs)
        if export_file is None:
            return jsonify({"ok": False, "error": "This tab has no list to export."}), 400
        return table_export.send(
            export_fmt, export_file.name, export_file.columns, tab_items, sheet_title=export_file.sheet_title
        )

    return _render_app_page(
        "public/customers/customer_details.html",
        active_page="customers",
        customer=customer_view,
        customer_id=str(cid),
        avi_checklist=annual_inspection_checklist(),
        avi_type_defaults=VEHICLE_TYPE_COMPONENT_DEFAULTS,
        today_date_input_value=get_active_shop_today_iso(),
        can_create_inspection=has_permission("work_orders.create"),
        can_add_unit=has_permission("customers.manage_units") and customer.get("is_active") is not False,
        can_view_costs=can_view_costs,
        active_tab=tab,
        q=q,
        unit_status=unit_status,
        tab_items=tab_items,
        pagination=tab_pagination,
        work_orders_totals=work_orders_totals,
        payments_totals=payments_totals,
        estimates_totals=estimates_totals,
        paid_status=paid_status,
        date_from=date_from,
        date_to=date_to,
        date_preset=date_preset,
        labor_rates=labor_rates,
        pricing_scales=pricing_scales,
        customer_groups=groups,
        sort_by=(request.args.get("sort_by") or "").strip(),
        sort_dir=(request.args.get("sort_dir") or "").strip(),
    )


@customers_bp.get("/customers/<customer_id>/units/<unit_id>")
@login_required
@permission_required("customers.view")
def customer_unit_details_page(customer_id, unit_id):
    coll, shop, master = _customers_collection()
    if coll is None or shop is None:
        flash("Shop database not configured for this shop.", "error")
        return redirect(url_for("customers.customers_page"))

    cid = _oid(customer_id)
    uid = _oid(unit_id)
    if not cid or not uid:
        flash("Invalid customer or unit id.", "error")
        return redirect(url_for("customers.customers_page"))

    customer = coll.find_one({"_id": cid, "shop_id": shop["_id"]})
    if not customer:
        flash("Customer not found.", "error")
        return redirect(url_for("customers.customers_page"))

    shop_db = coll.database
    unit = shop_db.units.find_one(
        {"_id": uid, "customer_id": cid, "shop_id": shop["_id"]}
    )
    if not unit:
        flash("Unit not found for this customer.", "error")
        return redirect(url_for("customers.customer_details_page", customer_id=str(cid), tab="units"))

    tab = (request.args.get("tab") or "work_orders").strip().lower()
    if tab not in {"work_orders", "details"}:
        tab = "work_orders"

    q = (request.args.get("q") or "").strip()
    date_filters = build_date_range_filters(request.args, default_preset="all_time")
    date_from = date_filters["date_from"]
    date_to = date_filters["date_to"]
    date_preset = date_filters["date_preset"]
    created_from = date_filters["created_from"]
    created_to_exclusive = date_filters["created_to_exclusive"]
    # ?export=csv|xlsx — work orders юнита файлом: вся выборка одной
    # «страницей» (документы WO идут с проекцией, без labors).
    export_fmt = table_export.requested()
    page, per_page = table_export.list_pagination(request.args, default_per_page=20, max_per_page=100)

    tab_items = []
    pagination = None
    work_orders_totals = {"labor_total": 0.0, "parts_total": 0.0, "grand_total": 0.0}

    if tab == "work_orders":
        wo_query = {
            "shop_id": shop["_id"],
            "customer_id": cid,
            "unit_id": uid,
            "is_active": True,
        }
        wo_search = build_regex_search_filter(
            q,
            text_fields=["status"],
            numeric_fields=["wo_number", "grand_total", "totals.grand_total", "totals.parts_total", "totals.labor_total"],
            object_id_fields=["_id", "unit_id", "customer_id", "shop_id", "tenant_id"],
        )
        if wo_search:
            wo_query = {"$and": [wo_query, wo_search]}

        created_at_filter = _build_preferred_date_range_filter("work_order_date", created_from, created_to_exclusive)
        if created_at_filter:
            wo_query = _append_and_filter(wo_query, created_at_filter)

        if not export_fmt:  # тоталы нужны только подвалу таблицы
            work_orders_totals = _get_customer_work_orders_totals(shop_db, wo_query)

            # Backwards-compat alias for the unit_details template (older field names).
            work_orders_totals.setdefault("paid_total", 0.0)
            work_orders_totals["remaining_total"] = work_orders_totals.get("unpaid_total", 0.0)

        rows, pagination = paginate_find(
            shop_db.work_orders,
            wo_query,
            get_sort_params(request.args, [("work_order_date", -1), ("created_at", -1)], ["wo_number", "status", "work_order_date", "grand_total", "created_at"]),
            page,
            per_page,
            projection={
                "wo_number": 1,
                "status": 1,
                "work_order_date": 1,
                "created_at": 1,
                "totals": 1,
                "grand_total": 1,
            },
        )

        row_ids = [x.get("_id") for x in rows if x.get("_id")]
        paid_map = _build_paid_map(shop_db.work_order_payments, row_ids)

        for row in rows:
            row_id = row.get("_id")
            grand_total = _order_grand_total(row)
            paid_amount = _round2(paid_map.get(row_id, 0.0))
            remaining = _round2(grand_total - paid_amount)
            if remaining < 0:
                remaining = 0.0

            tab_items.append(
                {
                    "id": str(row_id),
                    "wo_number": row.get("wo_number") or "-",
                    "status": (row.get("status") or "open").strip().lower(),
                    "created_at": _fmt_preferred_dt_label(row.get("work_order_date"), row.get("created_at")),
                    "grand_total": grand_total,
                    "paid_amount": paid_amount,
                    "remaining_balance": remaining,
                }
            )

    else:
        pagination = _empty_pagination(page, per_page)

    unit_view = {
        "id": str(unit.get("_id")),
        "unit_number": unit.get("unit_number") or "-",
        "label": _unit_label(unit),
        "vin": unit.get("vin") or "-",
        "year": unit.get("year") if unit.get("year") is not None else "-",
        "make": unit.get("make") or "-",
        "model": unit.get("model") or "-",
        "type": unit.get("type") or "-",
        "mileage": unit.get("mileage") if unit.get("mileage") is not None else "-",
        "created_at": _fmt_dt_label(unit.get("created_at")),
        "updated_at": _fmt_dt_label(unit.get("updated_at")),
        "raw_unit_number": unit.get("unit_number") or "",
        "raw_vin": unit.get("vin") or "",
        "raw_year": unit.get("year") if unit.get("year") is not None else "",
        "raw_make": unit.get("make") or "",
        "raw_model": unit.get("model") or "",
        "raw_type": unit.get("type") or "",
        "raw_mileage": unit.get("mileage") if unit.get("mileage") is not None else "",
        "is_active": bool(unit.get("is_active", True)),
    }

    # Annual vehicle inspections: полная история, последняя — действующая
    # (срок 12 месяцев: valid / expiring (≤30 дней) / expired).
    from app.blueprints.work_orders.services.inspections import (
        VEHICLE_TYPE_COMPONENT_DEFAULTS,
        annual_inspection_checklist,
        inspection_expiry,
        inspection_expiry_status,
    )
    from app.utils.display_datetime import get_active_shop_today_iso

    annual_inspection = None
    annual_inspection_history = []
    for i, inspection in enumerate(
        shop_db.annual_inspections.find(
            {"unit_id": uid, "shop_id": shop["_id"]}
        ).sort([("created_at", -1)])
    ):
        expires_at = inspection_expiry(inspection)
        row = {
            "id": str(inspection.get("_id")),
            "date": _fmt_preferred_dt_label(inspection.get("inspection_date"), inspection.get("created_at")),
            "created_at": _fmt_dt_label(inspection.get("created_at")),
            "inspector_name": inspection.get("inspector_name") or "-",
            "motor_carrier_operator": inspection.get("motor_carrier_operator") or "-",
            "inspection_agency": inspection.get("inspection_agency") or "-",
            "vin": inspection.get("vin") or "-",
            "expires": _fmt_dt_label(expires_at) if expires_at else "-",
            "expiry_status": inspection_expiry_status(expires_at) if i == 0 else "",
        }
        if i == 0:
            annual_inspection = row
        else:
            annual_inspection_history.append(row)

    can_view_costs = has_permission("work_orders.view_costs")
    if not can_view_costs:
        for item in tab_items:
            if isinstance(item, dict) and item.get("status") == "paid":
                item["status"] = "completed"

    if export_fmt:
        export_file = list_export.unit_tab_file(tab, unit.get("unit_number") or unit.get("vin"), can_view_costs)
        if export_file is None:
            return jsonify({"ok": False, "error": "This tab has no list to export."}), 400
        return table_export.send(
            export_fmt, export_file.name, export_file.columns, tab_items, sheet_title=export_file.sheet_title
        )

    return _render_app_page(
        "public/customers/unit_details.html",
        active_page="customers",
        customer_id=str(cid),
        customer_label=_customer_label(customer),
        customer_inactive=customer.get("is_active") is False,
        unit=unit_view,
        annual_inspection=annual_inspection,
        annual_inspection_history=annual_inspection_history,
        can_delete_inspection=has_permission("work_orders.delete"),
        can_edit_inspection=has_permission("work_orders.edit"),
        can_create_inspection=has_permission("work_orders.create"),
        can_view_costs=can_view_costs,
        avi_checklist=annual_inspection_checklist(),
        avi_type_defaults=VEHICLE_TYPE_COMPONENT_DEFAULTS,
        today_date_input_value=get_active_shop_today_iso(),
        customer_address=str(customer.get("address") or ""),
        customer_company=str(customer.get("company_name") or "") or _customer_label(customer),
        active_tab=tab,
        q=q,
        date_preset=date_preset,
        date_from=date_from,
        date_to=date_to,
        tab_items=tab_items,
        work_orders_totals=work_orders_totals if tab == "work_orders" else None,
        pagination=pagination,
        sort_by=(request.args.get("sort_by") or "").strip(),
        sort_dir=(request.args.get("sort_dir") or "").strip(),
    )


@customers_bp.post("/customers/<customer_id>/units/<unit_id>/update")
@login_required
@permission_required("customers.manage_units")
def customer_unit_update(customer_id, unit_id):
    coll, shop, master = _customers_collection()
    if coll is None or shop is None:
        flash("Shop database not configured for this shop.", "error")
        return redirect(url_for("customers.customers_page"))

    cid = _oid(customer_id)
    uid = _oid(unit_id)
    if not cid or not uid:
        flash("Invalid customer or unit id.", "error")
        return redirect(url_for("customers.customers_page"))

    customer = coll.find_one({"_id": cid, "shop_id": shop["_id"]})
    if not customer:
        flash("Customer not found.", "error")
        return redirect(url_for("customers.customers_page"))

    shop_db = coll.database
    unit = shop_db.units.find_one(
        {"_id": uid, "customer_id": cid, "shop_id": shop["_id"]}
    )
    if not unit:
        flash("Unit not found for this customer.", "error")
        return redirect(url_for("customers.customer_details_page", customer_id=str(cid), tab="units"))

    def _strip(key):
        return (request.form.get(key) or "").strip() or None

    def _int(key):
        raw = (request.form.get(key) or "").strip()
        if not raw:
            return None
        try:
            return int(raw)
        except (ValueError, TypeError):
            return None

    existing_dup = find_duplicate_unit(
        shop_db, shop["_id"], cid, _strip("vin"), exclude_id=uid
    )
    if existing_dup:
        flash(unit_duplicate_message(existing_dup), "error")
        return redirect(url_for("customers.customer_unit_details_page", customer_id=str(cid), unit_id=str(uid), tab="details"))

    update_fields = {
        "unit_number": _strip("unit_number"),
        "vin": _strip("vin"),
        "make": _strip("make"),
        "model": _strip("model"),
        "year": _int("year"),
        "type": _strip("type"),
        "mileage": _int("mileage"),
        "updated_at": utcnow(),
        "updated_by": _oid(session.get(SESSION_USER_ID)),
    }
    update_fields["search_terms"] = build_unit_search_terms(update_fields)

    shop_db.units.update_one({"_id": uid}, {"$set": update_fields})
    audit_log.log_event("update", "unit", uid, label=audit_log.unit_label(unit),
                        changes=audit_log.diff_fields(unit, update_fields, audit_log.UNIT_FIELDS),
                        details={"customer_id": str(cid), "customer": audit_log.customer_label(customer)})
    flash("Unit updated.", "success")
    return redirect(url_for("customers.customer_unit_details_page", customer_id=str(cid), unit_id=str(uid), tab="details"))


@customers_bp.post("/customers/<customer_id>/units/<unit_id>/deactivate")
@login_required
@permission_required("customers.manage_units")
def customer_unit_deactivate(customer_id, unit_id):
    coll, shop, master = _customers_collection()
    if coll is None or shop is None:
        flash("Shop database not configured for this shop.", "error")
        return redirect(url_for("customers.customers_page"))

    cid = _oid(customer_id)
    uid = _oid(unit_id)
    if not cid or not uid:
        flash("Invalid customer or unit id.", "error")
        return redirect(url_for("customers.customers_page"))

    shop_db = coll.database
    unit = shop_db.units.find_one(
        {"_id": uid, "customer_id": cid, "shop_id": shop["_id"], "is_active": True}
    )
    if not unit:
        flash("Unit not found or already deactivated.", "error")
        return redirect(url_for("customers.customer_details_page", customer_id=str(cid), tab="units"))

    now = utcnow()
    user_oid = _oid(session.get(SESSION_USER_ID))

    shop_db.units.update_one(
        {"_id": uid},
        {"$set": {
            "is_active": False,
            "updated_at": now,
            "updated_by": user_oid,
            "deactivated_at": now,
            "deactivated_by": user_oid,
        }},
    )

    audit_log.log_event("deactivate", "unit", uid, label=audit_log.unit_label(unit), details={"customer_id": str(cid)})
    flash("Unit deactivated.", "success")
    return redirect(url_for("customers.customer_details_page", customer_id=str(cid), tab="units"))


@customers_bp.post("/customers/<customer_id>/units/<unit_id>/activate")
@login_required
@permission_required("customers.manage_units")
def customer_unit_activate(customer_id, unit_id):
    coll, shop, master = _customers_collection()
    if coll is None or shop is None:
        flash("Shop database not configured for this shop.", "error")
        return redirect(url_for("customers.customers_page"))

    cid = _oid(customer_id)
    uid = _oid(unit_id)
    if not cid or not uid:
        flash("Invalid customer or unit id.", "error")
        return redirect(url_for("customers.customers_page"))

    customer = coll.find_one({"_id": cid, "shop_id": shop["_id"]})
    if not customer:
        flash("Customer not found.", "error")
        return redirect(url_for("customers.customers_page"))

    shop_db = coll.database
    unit = shop_db.units.find_one(
        {"_id": uid, "customer_id": cid, "shop_id": shop["_id"]}
    )
    if not unit:
        flash("Unit not found.", "error")
        return redirect(url_for("customers.customer_details_page", customer_id=str(cid), tab="units"))

    now = utcnow()
    user_oid = _oid(session.get(SESSION_USER_ID))

    shop_db.units.update_one(
        {"_id": uid},
        {
            "$set": {
                "is_active": True,
                "updated_at": now,
                "updated_by": user_oid,
            },
            "$unset": {
                "deactivated_at": "",
                "deactivated_by": "",
            },
        },
    )

    audit_log.log_event("activate", "unit", uid, label=audit_log.unit_label(unit),
                        details={"customer_id": str(cid), "customer": audit_log.customer_label(customer)})
    flash("Unit activated.", "success")
    return redirect(url_for("customers.customer_unit_details_page", customer_id=str(cid), unit_id=str(uid), tab="details"))


@customers_bp.post("/customers/<customer_id>/units/create")
@login_required
@permission_required("customers.manage_units")
def customer_unit_create(customer_id):
    """Новый юнит со страницы клиента (вкладка Units → Add Unit). Та же
    форма, что «+ Add Unit» на странице WO; деактивированному клиенту юниты
    не добавляем, VIN проверяем на дубль в пределах клиента."""
    coll, shop, master = _customers_collection()
    if coll is None or shop is None:
        flash("Shop database not configured for this shop.", "error")
        return redirect(url_for("customers.customers_page"))

    cid = _oid(customer_id)
    if not cid:
        flash("Invalid customer id.", "error")
        return redirect(url_for("customers.customers_page"))

    customer = coll.find_one({"_id": cid, "shop_id": shop["_id"]})
    if not customer:
        flash("Customer not found.", "error")
        return redirect(url_for("customers.customers_page"))

    units_tab = url_for("customers.customer_details_page", customer_id=str(cid), tab="units")
    if customer.get("is_active") is False:
        flash("This customer is deactivated. Activate it before adding units.", "error")
        return redirect(units_tab)

    def _strip(key):
        return (request.form.get(key) or "").strip() or None

    def _int(key):
        raw = (request.form.get(key) or "").strip().replace(",", "")
        if not raw:
            return None
        try:
            n = int(float(raw))
        except (ValueError, TypeError, OverflowError):
            return None
        return n if 0 <= n < 2**31 else None

    unit_number = _strip("unit_number")
    vin = _strip("vin")
    if not unit_number and not vin:
        flash("Enter a unit number or a VIN.", "error")
        return redirect(units_tab)

    shop_db = coll.database
    existing_dup = find_duplicate_unit(shop_db, shop["_id"], cid, vin)
    if existing_dup:
        flash(unit_duplicate_message(existing_dup), "error")
        return redirect(units_tab)

    now = utcnow()
    user_oid = _oid(session.get(SESSION_USER_ID))
    doc = {
        "customer_id": cid,
        "unit_number": unit_number,
        "vin": vin.upper() if vin else None,
        "make": _strip("make"),
        "model": _strip("model"),
        "year": _int("year"),
        "type": _strip("type"),
        "mileage": _int("mileage"),
        "shop_id": shop["_id"],
        "tenant_id": shop.get("tenant_id"),
        "is_active": True,
        "created_at": now,
        "updated_at": now,
        "created_by": user_oid,
        "updated_by": user_oid,
    }
    doc["search_terms"] = build_unit_search_terms(doc)
    res = shop_db.units.insert_one(doc)
    audit_log.log_event("create", "unit", res.inserted_id, label=audit_log.unit_label(doc),
                        details={"customer_id": str(cid), "customer": audit_log.customer_label(customer)})
    flash("Unit created.", "success")
    return redirect(url_for("customers.customer_unit_details_page", customer_id=str(cid), unit_id=str(res.inserted_id), tab="details"))


@customers_bp.post("/customers/create")
@login_required
@permission_required("customers.create")
def customers_create():
    coll, shop, master = _customers_collection()
    if coll is None or shop is None:
        flash("Shop database not configured for this shop.", "error")
        return redirect(url_for("customers.customers_page"))

    tenant_oid = _oid(session.get(SESSION_TENANT_ID))
    if not tenant_oid:
        flash("Tenant session missing. Please login again.", "error")
        session.clear()
        return redirect(url_for("main.index"))

    company_name = (request.form.get("company_name") or "").strip()
    contacts = build_contacts_from_form(request.form)
    address = (request.form.get("address") or "").strip()
    taxable = (request.form.get("taxable") or "").strip().lower() in {"1", "true", "on", "yes"}

    if not company_name and not has_contact_name(contacts):
        flash("Company name or at least one contact name is required.", "error")
        return redirect(url_for("customers.customers_page"))

    if len(address) < 5:
        flash("Customer address is required.", "error")
        return redirect(url_for("customers.customers_page"))

    existing = find_duplicate_customer(coll.database, shop["_id"], company_name, contacts)
    if existing:
        flash(
            duplicate_message("Customer", customer_display_name(existing), existing),
            "error",
        )
        return redirect(url_for("customers.customers_page"))

    now = utcnow()
    user_oid = _oid(session.get(SESSION_USER_ID))

    default_rate_id, rate_err = _validate_customer_labor_rate_id(
        coll.database, shop["_id"], request.form.get("default_labor_rate")
    )
    if rate_err:
        flash(rate_err, "error")
        return redirect(url_for("customers.customers_page"))

    pricing_rule_id, pricing_err = _validate_customer_pricing_rule_id(
        coll.database, shop["_id"], request.form.get("pricing_rule_id")
    )
    if pricing_err:
        flash(pricing_err, "error")
        return redirect(url_for("customers.customers_page"))

    override_part_selling_price = (
        (request.form.get("override_part_selling_price") or "").strip().lower() in {"1", "true", "on", "yes"}
    )

    # Группа — последней из проверок: новая группа создаётся только когда
    # сам клиент уже прошёл все остальные.
    group_id, group_err = customer_groups.resolve_group_from_form(
        coll.database, shop, request.form, user_id=user_oid
    )
    if group_err:
        flash(group_err, "error")
        return redirect(url_for("customers.customers_page"))

    doc = {
        "company_name": company_name or None,
        "contacts": contacts,
        "address": address or None,
        "taxable": taxable,
        "default_labor_rate": default_rate_id,
        "pricing_rule_id": pricing_rule_id,
        "override_part_selling_price": override_part_selling_price,
        "group_id": group_id,

        "is_active": True,

        "created_at": now,
        "updated_at": now,
        "created_by": user_oid,
        "updated_by": user_oid,
        "deactivated_at": None,
        "deactivated_by": None,

        # как и vendors — в SHOP DB, но храним ссылки
        "shop_id": shop["_id"],
        "tenant_id": tenant_oid,
    }
    doc.update(build_customer_legacy_contact_fields(contacts))
    doc["search_terms"] = build_customer_search_terms(doc)

    coll.insert_one(doc)
    audit_log.log_event("create", "customer", doc.get("_id"), label=audit_log.customer_label(doc))

    flash("Customer created successfully.", "success")
    return redirect(url_for("customers.customers_page"))


@customers_bp.post("/customers/<customer_id>/deactivate")
@login_required
@permission_required("customers.deactivate")
def customers_deactivate(customer_id):
    coll, shop, master = _customers_collection()
    if coll is None or shop is None:
        flash("Shop database not configured for this shop.", "error")
        return redirect(url_for("customers.customers_page"))

    cid = _oid(customer_id)
    if not cid:
        flash("Invalid customer id.", "error")
        return redirect(url_for("customers.customers_page"))

    existing = coll.find_one({"_id": cid})
    if not existing:
        flash("Customer not found.", "error")
        return redirect(url_for("customers.customers_page"))

    # "NEW Customer" — системный клиент для юнитов, отсканированных
    # механиком по VIN до выбора компании. Деактивировать его нельзя.
    if existing.get("is_system"):
        flash("This is a system customer used for VIN-scanned units — it cannot be deactivated. "
              "Move its units to real customers instead.", "error")
        return redirect(url_for("customers.customer_details_page", customer_id=str(cid)))

    if existing.get("is_active") is False:
        flash("Customer is already deactivated.", "info")
        return redirect(url_for("customers.customers_page"))

    now = utcnow()
    user_oid = _oid(session.get(SESSION_USER_ID))

    coll.update_one(
        {"_id": cid},
        {"$set": {
            "is_active": False,
            "updated_at": now,
            "updated_by": user_oid,
            "deactivated_at": now,
            "deactivated_by": user_oid,
        }},
    )

    audit_log.log_event("deactivate", "customer", cid, label=audit_log.customer_label(existing))
    flash("Customer deactivated. History is kept; you can activate them back anytime.", "success")
    return redirect(url_for("customers.customer_details_page", customer_id=str(cid)))


@customers_bp.post("/customers/<customer_id>/activate")
@login_required
@permission_required("customers.deactivate")
def customers_activate(customer_id):
    coll, shop, master = _customers_collection()
    if coll is None or shop is None:
        flash("Shop database not configured for this shop.", "error")
        return redirect(url_for("customers.customers_page"))

    cid = _oid(customer_id)
    if not cid:
        flash("Invalid customer id.", "error")
        return redirect(url_for("customers.customers_page"))

    existing = coll.find_one({"_id": cid, "shop_id": shop["_id"]})
    if not existing:
        flash("Customer not found.", "error")
        return redirect(url_for("customers.customers_page"))

    if existing.get("is_active") is not False:
        flash("Customer is already active.", "info")
        return redirect(url_for("customers.customer_details_page", customer_id=str(cid)))

    coll.update_one(
        {"_id": cid},
        {"$set": {
            "is_active": True,
            "updated_at": utcnow(),
            "updated_by": _oid(session.get(SESSION_USER_ID)),
            "deactivated_at": None,
            "deactivated_by": None,
        }},
    )

    audit_log.log_event("activate", "customer", cid, label=audit_log.customer_label(existing))
    flash("Customer activated.", "success")
    return redirect(url_for("customers.customer_details_page", customer_id=str(cid)))


@customers_bp.post("/customers/<customer_id>/update")
@login_required
@permission_required("customers.edit")
def customer_details_update(customer_id):
    coll, shop, master = _customers_collection()
    if coll is None or shop is None:
        flash("Shop database not configured for this shop.", "error")
        return redirect(url_for("customers.customers_page"))

    cid = _oid(customer_id)
    if not cid:
        flash("Invalid customer id.", "error")
        return redirect(url_for("customers.customers_page"))

    customer = coll.find_one({"_id": cid, "shop_id": shop["_id"]})
    if not customer:
        flash("Customer not found.", "error")
        return redirect(url_for("customers.customers_page"))

    company_name = (request.form.get("company_name") or "").strip()
    contacts = build_contacts_from_form(request.form)
    address = (request.form.get("address") or "").strip()
    taxable = (request.form.get("taxable") or "").strip().lower() in {"1", "true", "on", "yes"}
    # Never allow an empty default labor rate — keep the existing one or fall back to the shop default.
    default_labor_rate_id, rate_err = _validate_customer_labor_rate_id(
        coll.database, shop["_id"], request.form.get("default_labor_rate"),
        current=customer.get("default_labor_rate"),
    )
    if rate_err:
        flash(rate_err, "error")
        return redirect(url_for("customers.customer_details_page", customer_id=str(cid), tab="details"))

    if not company_name and not has_contact_name(contacts):
        flash("Company name or at least one contact name is required.", "error")
        return redirect(url_for("customers.customer_details_page", customer_id=str(cid), tab="details"))

    if len(address) < 5:
        flash("Customer address is required.", "error")
        return redirect(url_for("customers.customer_details_page", customer_id=str(cid), tab="details"))

    existing = find_duplicate_customer(
        coll.database, shop["_id"], company_name, contacts, exclude_id=cid
    )
    if existing:
        flash(
            duplicate_message("Customer", customer_display_name(existing), existing),
            "error",
        )
        return redirect(url_for("customers.customer_details_page", customer_id=str(cid), tab="details"))

    pricing_rule_id, pricing_err = _validate_customer_pricing_rule_id(
        coll.database, shop["_id"], request.form.get("pricing_rule_id")
    )
    if pricing_err:
        flash(pricing_err, "error")
        return redirect(url_for("customers.customer_details_page", customer_id=str(cid), tab="details"))

    override_part_selling_price = (
        (request.form.get("override_part_selling_price") or "").strip().lower() in {"1", "true", "on", "yes"}
    )

    now = utcnow()
    user_oid = _oid(session.get(SESSION_USER_ID))

    update_data = {
        "company_name": company_name or None,
        "contacts": contacts,
        "address": address or None,
        "taxable": taxable,
        "default_labor_rate": default_labor_rate_id,
        "pricing_rule_id": pricing_rule_id,
        "override_part_selling_price": override_part_selling_price,
        "updated_at": now,
        "updated_by": user_oid,
    }
    update_data.update(build_customer_legacy_contact_fields(contacts))
    update_data["search_terms"] = build_customer_search_terms(update_data)

    # Группа меняется только когда форма её прислала: страница, открытая до
    # появления поля, не должна молча снять группу с клиента.
    group_change = None
    if "group_id" in request.form:
        group_id, group_err = customer_groups.resolve_group_from_form(
            coll.database, shop, request.form, user_id=user_oid
        )
        if group_err:
            flash(group_err, "error")
            return redirect(url_for("customers.customer_details_page", customer_id=str(cid), tab="details"))
        update_data["group_id"] = group_id
        if (customer.get("group_id") or None) != group_id:
            group_change = audit_log.change(
                "group_id",
                customer_groups.group_name(coll.database, shop["_id"], customer.get("group_id")) or None,
                customer_groups.group_name(coll.database, shop["_id"], group_id) or None,
                label="Group",
            )

    coll.update_one({"_id": cid}, {"$set": update_data})

    changes = audit_log.diff_fields(customer, update_data, audit_log.CUSTOMER_FIELDS)
    if group_change:
        changes.append(group_change)
    audit_log.log_event("update", "customer", cid, label=audit_log.customer_label(customer),
                        changes=changes)
    flash("Customer updated successfully.", "success")
    return redirect(url_for("customers.customer_details_page", customer_id=str(cid), tab="details"))


# ── Группы клиентов: справочник (кнопка Groups на странице Customers) ──
# Роуты объявлены раньше /customers/api/<customer_id>, но и без этого не
# пересекаются с ним: "groups" — не ObjectId.


def _group_json(group: dict, counts: dict | None = None) -> dict:
    gid = str(group.get("_id") or group.get("id") or "")
    return {"id": gid, "name": group.get("name") or "", "customers": int((counts or {}).get(gid, 0))}


@customers_bp.get("/customers/api/groups")
@login_required
@permission_required("customers.view")
def customer_groups_api_list():
    coll, shop, master = _customers_collection()
    if coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop not configured"}), 400

    groups = customer_groups.list_groups(coll.database, shop["_id"])
    counts = customer_groups.group_customer_counts(coll.database, shop["_id"])
    return jsonify({"ok": True, "groups": [_group_json(g, counts) for g in groups]})


@customers_bp.post("/customers/api/groups")
@login_required
@permission_required("customers.edit")
def customer_groups_api_create():
    coll, shop, master = _customers_collection()
    if coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop not configured"}), 400

    data = request.get_json(silent=True) or {}
    name = customer_groups.clean_group_name(data.get("name"))
    if not name:
        return jsonify({"ok": False, "error": "Group name is required."}), 400

    group, created = customer_groups.get_or_create_group(
        coll.database, shop, name, user_id=_oid(session.get(SESSION_USER_ID))
    )
    if not created:
        return jsonify({"ok": False, "error": f'Group "{group.get("name")}" already exists.'}), 409

    audit_log.log_event("create", "customer_group", group.get("_id"), label=group.get("name"))
    return jsonify({"ok": True, "group": _group_json(group)})


@customers_bp.post("/customers/api/groups/<group_id>/rename")
@login_required
@permission_required("customers.edit")
def customer_groups_api_rename(group_id):
    coll, shop, master = _customers_collection()
    if coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop not configured"}), 400

    before = customer_groups.find_group(coll.database, shop["_id"], group_id)
    if not before:
        return jsonify({"ok": False, "error": "Group not found."}), 404

    data = request.get_json(silent=True) or {}
    group, error = customer_groups.rename_group(
        coll.database, shop["_id"], before["_id"], data.get("name"),
        user_id=_oid(session.get(SESSION_USER_ID)),
    )
    if error:
        return jsonify({"ok": False, "error": error}), 409 if "already exists" in error else 400

    if before.get("name") != group.get("name"):
        audit_log.log_event(
            "update", "customer_group", group["_id"], label=group.get("name"),
            changes=[audit_log.change("name", before.get("name"), group.get("name"), label="Name")],
        )
    return jsonify({"ok": True, "group": _group_json(group)})


@customers_bp.post("/customers/api/groups/<group_id>/delete")
@login_required
@permission_required("customers.edit")
def customer_groups_api_delete(group_id):
    coll, shop, master = _customers_collection()
    if coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop not configured"}), 400

    group, released = customer_groups.delete_group(coll.database, shop["_id"], group_id)
    if not group:
        return jsonify({"ok": False, "error": "Group not found."}), 404

    audit_log.log_event(
        "delete", "customer_group", group["_id"], label=group.get("name"),
        details={"customers_left_without_group": released},
    )
    return jsonify({"ok": True, "customers_released": released})


@customers_bp.get("/customers/api/<customer_id>")
@login_required
@permission_required("customers.view")
def customers_api_get(customer_id):
    coll, shop, master = _customers_collection()
    if coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop not configured"}), 400

    cid = _oid(customer_id)
    if not cid:
        return jsonify({"ok": False, "error": "Invalid customer id"}), 400

    customer = coll.find_one({"_id": cid, "shop_id": shop["_id"]})
    if not customer:
        return jsonify({"ok": False, "error": "Customer not found"}), 404

    return jsonify(
        {
            "ok": True,
            "item": {
                "_id": str(customer.get("_id")),
                "company_name": customer.get("company_name") or "",
                "first_name": (main_contact := (get_main_contact(customer, entity_type="customer") or {})).get("first_name") or "",
                "last_name": main_contact.get("last_name") or "",
                "phone": get_main_contact_phone(customer, entity_type="customer") or "",
                "email": get_main_contact_email(customer, entity_type="customer") or "",
                "contacts": get_contacts(customer, entity_type="customer"),
                "address": customer.get("address") or "",
                "taxable": bool(customer.get("taxable", False)),
                "is_active": customer.get("is_active", True),
            },
        }
    )


@customers_bp.post("/customers/api/<customer_id>/update")
@login_required
@permission_required("customers.edit")
def customers_api_update(customer_id):
    coll, shop, master = _customers_collection()
    if coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop not configured"}), 400

    cid = _oid(customer_id)
    if not cid:
        return jsonify({"ok": False, "error": "Invalid customer id"}), 400

    customer = coll.find_one({"_id": cid, "shop_id": shop["_id"]})
    if not customer:
        return jsonify({"ok": False, "error": "Customer not found"}), 404

    data = request.get_json(silent=True) or {}
    company_name = (data.get("company_name") or "").strip()
    contacts = build_contacts_from_payload(data)
    address = (data.get("address") or "").strip()
    taxable_raw = data.get("taxable", False)
    taxable = bool(taxable_raw) if isinstance(taxable_raw, bool) else str(taxable_raw).strip().lower() in {"1", "true", "on", "yes"}

    if not company_name and not has_contact_name(contacts):
        return jsonify({"ok": False, "error": "Company name or at least one contact name is required."}), 400

    if len(address) < 5:
        return jsonify({"ok": False, "error": "Customer address is required."}), 400

    existing = find_duplicate_customer(
        coll.database, shop["_id"], company_name, contacts, exclude_id=cid
    )
    if existing:
        return jsonify({
            "ok": False,
            "error": duplicate_message("Customer", customer_display_name(existing), existing),
        }), 409

    now = utcnow()
    user_oid = _oid(session.get(SESSION_USER_ID))

    update_data = {
        "company_name": company_name or None,
        "contacts": contacts,
        "address": address or None,
        "taxable": taxable,
        "updated_at": now,
        "updated_by": user_oid,
    }
    update_data.update(build_customer_legacy_contact_fields(contacts))
    update_data["search_terms"] = build_customer_search_terms(update_data)

    coll.update_one({"_id": cid}, {"$set": update_data})

    audit_log.log_event("update", "customer", cid, label=audit_log.customer_label(customer),
                        changes=audit_log.diff_fields(customer, update_data, audit_log.CUSTOMER_FIELDS))
    return jsonify({"ok": True, "message": "Customer updated successfully"})


@customers_bp.post("/customers/api/<customer_id>/deactivate")
@login_required
@permission_required("customers.deactivate")
def customers_api_deactivate(customer_id):
    coll, shop, master = _customers_collection()
    if coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop not configured"}), 400

    cid = _oid(customer_id)
    if not cid:
        return jsonify({"ok": False, "error": "Invalid customer id"}), 400

    customer = coll.find_one({"_id": cid, "shop_id": shop["_id"]})
    if not customer:
        return jsonify({"ok": False, "error": "Customer not found"}), 404

    # Системный "NEW Customer" (VIN-сканы механиков) не деактивируется.
    if customer.get("is_system"):
        return jsonify({"ok": False,
                        "error": "This is a system customer used for VIN-scanned units — it cannot be deactivated."}), 400

    if customer.get("is_active") is False:
        return jsonify({"ok": False, "error": "Customer is already deactivated"}), 400

    now = utcnow()
    user_oid = _oid(session.get(SESSION_USER_ID))

    coll.update_one(
        {"_id": cid},
        {
            "$set": {
                "is_active": False,
                "updated_at": now,
                "updated_by": user_oid,
                "deactivated_at": now,
                "deactivated_by": user_oid,
            }
        },
    )

    audit_log.log_event("deactivate", "customer", cid, label=audit_log.customer_label(customer))
    return jsonify({"ok": True, "message": "Customer deactivated"})


@customers_bp.get("/customers/api/work_orders/<wo_id>/labors")
@login_required
@permission_required("customers.view")
def customers_api_wo_labors(wo_id):
    """Return labors list for a work order (lightweight, for expand-in-place)."""
    coll, shop, master = _customers_collection()
    if coll is None or shop is None:
        return jsonify({"ok": False, "error": "Shop not configured"}), 400

    woid = _oid(wo_id)
    if not woid:
        return jsonify({"ok": False, "error": "Invalid work order id"}), 400

    db, _ = _get_shop_db(master)
    if db is None:
        return jsonify({"ok": False, "error": "Database not configured"}), 400

    wo = db.work_orders.find_one(
        {"_id": woid, "shop_id": shop["_id"], "is_active": {"$ne": False}},
        {"labors": 1},
    )
    if not wo:
        return jsonify({"ok": False, "error": "Work order not found"}), 404

    show_costs = has_permission("work_orders.view_costs")

    labors_out = []
    for labor_block in wo.get("labors") or []:
        if not isinstance(labor_block, dict):
            continue
        labor_info = labor_block.get("labor") or {}
        parts_list = labor_block.get("parts") or []

        parts_out = []
        for p in parts_list:
            if not isinstance(p, dict):
                continue
            part_row = {
                "part_number": str(p.get("part_number") or ""),
                "description": str(p.get("description") or ""),
                "qty": p.get("qty") or 0,
            }
            if show_costs:
                part_row["price"] = float(p.get("price") or 0)
            parts_out.append(part_row)

        labor_row = {
            "description": str(labor_info.get("description") or ""),
            "hours": str(labor_info.get("hours") or ""),
            "parts": parts_out,
        }
        if show_costs:
            labor_row["labor_total"] = float(labor_info.get("labor_full_total") or 0)
        labors_out.append(labor_row)

    return jsonify({"ok": True, "labors": labors_out, "show_costs": show_costs})


