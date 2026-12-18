"""
Списки work orders / estimates: сборка запроса (поиск, фильтры дат, сортировка),
пагинация и подготовка строк для таблиц.

Единственный сервисный модуль, читающий flask.request (query-параметры
сортировки) — функции по природе request-scoped.
"""
from __future__ import annotations

from bson import ObjectId
from flask import request

from app.utils.entity_search import search_customer_ids, search_unit_ids
from app.utils.mongo_search import build_regex_search_filter
from app.utils.pagination import get_pagination_params, get_sort_params, paginate_find
from app.blueprints.work_orders.services.common import (
    append_and_filter,
    build_created_at_range_filter,
    build_preferred_date_range_filter,
    f64,
    format_dt_label,
    format_preferred_date_label,
    get_date_range_filters,
    oid,
    round2,
)
from app.blueprints.work_orders.services.lookups import customer_label, unit_label
from app.blueprints.work_orders.services.mechanic_done import done_marks
from app.blueprints.work_orders.services.payments import _sum_active_work_order_payments
from app.utils.user_names import display_name_for, load_user_names


def get_work_orders_totals(shop_db, query: dict):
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
                "_tax": {"$ifNull": ["$totals.sales_tax_total", {"$ifNull": ["$sales_tax_total", 0]}]},
                "_discount": {"$ifNull": ["$totals.discount_total", 0]},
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
                "sales_tax_total": {"$sum": "$_tax"},
                "discount_total": {"$sum": "$_discount"},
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
            "sales_tax_total": 0.0,
            "discount_total": 0.0,
            "grand_total": 0.0,
            "paid_total": 0.0,
            "unpaid_total": 0.0,
        }

    row = rows[0] if isinstance(rows[0], dict) else {}
    return {
        "labor_total": round2(row.get("labor_total") or 0),
        "parts_total": round2(row.get("parts_total") or 0),
        "sales_tax_total": round2(row.get("sales_tax_total") or 0),
        # Скидки на WO: Labor + Parts + Tax − Discount = Total.
        "discount_total": round2(row.get("discount_total") or 0),
        "grand_total": round2(row.get("grand_total") or 0),
        "paid_total": round2(row.get("paid_total") or 0),
        "unpaid_total": round2(row.get("unpaid_total") or 0),
    }


# WO «взят механиком в работу и не отмечен done» — условие группы In Work.
IN_WORK_FILTER = {"status": "in_progress", "mechanic_done": {"$ne": True}}


def _build_work_orders_query(
    shop_db,
    shop_id: ObjectId,
    q: str = "",
    paid_status: str = "all",
    created_from=None,
    created_to_exclusive=None,
    customer_id: ObjectId | None = None,
    unit_id: ObjectId | None = None,
    group_cond: dict | None = None,
) -> dict:
    # Сметы живут на своей вкладке Estimates — из основного списка и его
    # тоталов исключаются (тот же список статусов, что в bulk_payments).
    estimate_statuses = ["estimate", "estimated", "quote", "quoted"]
    query = {"shop_id": shop_id, "is_active": True}
    if customer_id:
        query["customer_id"] = customer_id
    if unit_id:
        query["unit_id"] = unit_id

    if paid_status == "paid":
        query["status"] = "paid"
    elif paid_status == "unpaid":
        query["status"] = {"$ne": "paid", "$nin": estimate_statuses}
    elif paid_status == "in_progress":
        query["status"] = "in_progress"
    else:
        query["status"] = {"$nin": estimate_statuses}

    search_filter = build_regex_search_filter(
        q,
        text_fields=["status"],
        numeric_fields=["wo_number", "grand_total", "totals.grand_total", "totals.parts_total", "totals.labor_total"],
        object_id_fields=["_id", "customer_id", "unit_id", "shop_id", "tenant_id"],
    )

    if q:
        customer_ids = search_customer_ids(shop_db.customers, q)
        unit_ids = search_unit_ids(shop_db.units, q)

        extra = []
        if customer_ids:
            extra.append({"customer_id": {"$in": customer_ids}})
        if unit_ids:
            extra.append({"unit_id": {"$in": unit_ids}})

        if search_filter and extra:
            query = {"$and": [query, {"$or": [search_filter, *extra]}]}
        elif search_filter:
            query = {"$and": [query, search_filter]}
        elif extra:
            query = {"$and": [query, {"$or": extra}]}
    elif search_filter:
        query = {"$and": [query, search_filter]}

    created_at_filter = build_preferred_date_range_filter("work_order_date", created_from, created_to_exclusive)
    if created_at_filter:
        query = append_and_filter(query, created_at_filter)

    # Фильтр по группам клиентов (customers/services/groups.work_orders_condition).
    if group_cond:
        query = append_and_filter(query, group_cond)

    return query


def get_work_orders_list(
    shop_db,
    shop_id: ObjectId,
    page: int,
    per_page: int,
    q: str = "",
    paid_status: str = "all",
    created_from=None,
    created_to_exclusive=None,
    customer_id: ObjectId | None = None,
    unit_id: ObjectId | None = None,
    exclude_in_work: bool = False,
    group_cond: dict | None = None,
    with_totals: bool = True,
):
    query = _build_work_orders_query(
        shop_db,
        shop_id,
        q=q,
        paid_status=paid_status,
        created_from=created_from,
        created_to_exclusive=created_to_exclusive,
        customer_id=customer_id,
        unit_id=unit_id,
        group_cond=group_cond,
    )

    if exclude_in_work:
        query = {"$and": [query, {"$nor": [IN_WORK_FILTER]}]}

    # Тоталы — по тем же WO, что и строки списка (все его страницы). Когда
    # in-work WO вынесены в закреплённую группу сверху, в сводку они не
    # входят: работа ещё идёт, суммы в них не окончательные и к оплате не
    # предъявлены. Где группы нет (мобильный список) — сводка по всему списку.
    # with_totals=False — экспорт списка порциями: сводка там не нужна, а её
    # агрегат шёл бы по всей выборке на каждую порцию.
    totals_summary = get_work_orders_totals(shop_db, query) if with_totals else {}

    sort_params = get_sort_params(
        request.args,
        [("work_order_date", -1), ("created_at", -1)],
        ["wo_number", "status", "work_order_date", "grand_total", "created_at", "customer"],
    )

    if sort_params and sort_params[0][0] == "customer":
        rows, pagination = _paginate_by_customer(
            shop_db,
            shop_db.work_orders,
            query,
            page,
            per_page,
            sort_params[0][1],
        )
    else:
        rows, pagination = paginate_find(
            shop_db.work_orders,
            query,
            sort_params,
            page,
            per_page,
        )

    items = _build_work_order_items(shop_db, shop_id, rows)

    return items, pagination, totals_summary


def get_in_work_orders(
    shop_db,
    shop_id: ObjectId,
    q: str = "",
    paid_status: str = "all",
    group_cond: dict | None = None,
):
    """
    WO, которые механики взяли в работу и ещё не отметили «done» — верхняя
    выделенная группа списка. Уважает поиск, статус-фильтр и фильтр по группам
    клиентов, но НЕ фильтр дат: то, что сейчас в работе на полу цеха, видно
    всегда, даже если WO старше выбранного диапазона. Без пагинации — таких
    WO единицы.
    """
    base_query = _build_work_orders_query(
        shop_db,
        shop_id,
        q=q,
        paid_status=paid_status,
        group_cond=group_cond,
    )
    rows = list(
        shop_db.work_orders.find({"$and": [base_query, IN_WORK_FILTER]})
        .sort([("work_order_date", -1), ("created_at", -1)])
    )
    return _build_work_order_items(shop_db, shop_id, rows)


def _wo_assigned_people(wo_doc: dict) -> list[tuple[str, str]]:
    """(user_id, снимок имени) из assigned_mechanics всех строк WO."""
    people: list[tuple[str, str]] = []
    for block in wo_doc.get("labors") or []:
        if not isinstance(block, dict):
            continue
        labor = block.get("labor") if isinstance(block.get("labor"), dict) else {}
        assigned = labor.get("assigned_mechanics") or block.get("assigned_mechanics") or []
        for a in assigned:
            if isinstance(a, dict):
                people.append((str(a.get("user_id") or "").strip(), str(a.get("name") or "").strip()))
    return people


def _people_labels(people: list[tuple[str, str]], names: dict, fallback: str = "") -> list[str]:
    """
    Подписи людей для строки списка: живое имя по user_id (снимок в WO /
    тайм-логе / отметке Done — лишь запас для удалённых пользователей и
    легаси-записей без id), иначе fallback; пустые отбрасываются. Дубли
    снимаются сначала по id (один человек под старым и новым именем — одна
    подпись), затем по самой подписи — три списка строки (назначенные,
    работают сейчас, Done) клиенты сравнивают как строки.
    """
    labels: list[str] = []
    seen_ids: set[str] = set()
    for user_id, snapshot in people:
        if user_id:
            if user_id in seen_ids:
                continue
            seen_ids.add(user_id)
        label = display_name_for(names, user_id, snapshot, default=fallback)
        if label and label not in labels:
            labels.append(label)
    return labels


def _labor_block_is_job(block: dict) -> bool:
    """Строка работ «настоящая» (есть описание, часы или запчасти), а не
    пустая заготовка, которую оставили в WO."""
    labor = block.get("labor") if isinstance(block.get("labor"), dict) else {}
    if str(labor.get("description") or block.get("description") or "").strip():
        return True
    try:
        if float(labor.get("hours") or block.get("hours") or 0) > 0:
            return True
    except (TypeError, ValueError):
        pass
    return bool(block.get("parts"))


def has_unassigned_labor(wo_doc: dict, tracked_labor_ids=None) -> bool:
    """
    Есть ли в WO строка работ, которая никому не назначена.

    Строка с затреканным временем (tracked_labor_ids — labor_id строк, по
    которым есть тайм-логи) считается назначенной: механика по ней
    определяет таймер, как и на странице WO, даже если assigned_mechanics
    ещё не синхронизированы (таймер идёт, менеджер ещё не сохранял).
    """
    tracked = {str(x) for x in (tracked_labor_ids or ())}
    for block in wo_doc.get("labors") or []:
        if not isinstance(block, dict) or not _labor_block_is_job(block):
            continue
        if str(block.get("labor_id") or "") in tracked:
            continue
        labor = block.get("labor") if isinstance(block.get("labor"), dict) else {}
        assigned = labor.get("assigned_mechanics") or block.get("assigned_mechanics") or []
        if not any(isinstance(a, dict) and (a.get("user_id") or str(a.get("name") or "").strip()) for a in assigned):
            return True
    return False


def _build_work_order_items(shop_db, shop_id: ObjectId, rows: list) -> list:
    """Строки таблицы WO из raw-документов: лейблы, суммы, оплаты, таймеры."""
    customer_ids = [x.get("customer_id") for x in rows if x.get("customer_id")]
    unit_ids = [x.get("unit_id") for x in rows if x.get("unit_id")]
    wo_ids = [x.get("_id") for x in rows if x.get("_id")]

    customers_map = {}
    inactive_customer_ids: set = set()
    if customer_ids:
        for c in shop_db.customers.find({"_id": {"$in": customer_ids}}):
            customers_map[c.get("_id")] = customer_label(c)
            if c.get("is_active") is False:
                inactive_customer_ids.add(c.get("_id"))

    units_map = {}
    units_mileage_map = {}
    if unit_ids:
        for u in shop_db.units.find({"_id": {"$in": unit_ids}}):
            units_map[u.get("_id")] = unit_label(u)
            units_mileage_map[u.get("_id")] = u.get("mileage")

    paid_map: dict = {}
    if wo_ids:
        pay_pipeline = [
            {"$match": {"work_order_id": {"$in": wo_ids}, "is_active": True}},
            {"$group": {"_id": "$work_order_id", "paid": {"$sum": {"$ifNull": ["$amount", 0]}}}},
        ]
        for r in shop_db.work_order_payments.aggregate(pay_pipeline):
            paid_map[r.get("_id")] = float(r.get("paid") or 0)

    # Кто прямо сейчас работает над WO (открытые таймеры механиков):
    # (user_id, снимок имени) — подписи ниже, живыми именами.
    working_people: dict = {}
    if wo_ids:
        open_logs = shop_db.wo_time_logs.find(
            {"shop_id": shop_id, "work_order_id": {"$in": wo_ids}, "stopped_at": None},
            {"work_order_id": 1, "user_id": 1, "user_name": 1},
        )
        for log in open_logs:
            working_people.setdefault(log.get("work_order_id"), []).append(
                (str(log.get("user_id") or "").strip(), str(log.get("user_name") or "").strip())
            )

    # Имена людей строк (назначенные, работают сейчас, отметки Done) — живые
    # из master.users одним запросом на страницу: снимки в документах
    # устаревают после переименования пользователя.
    assigned_people = {x.get("_id"): _wo_assigned_people(x) for x in rows}
    done_people = {
        x.get("_id"): [(str(m.get("user_id")), str(m.get("name") or "").strip()) for m in done_marks(x)]
        for x in rows
    }
    people_ids = {
        user_id
        for group in (assigned_people, working_people, done_people)
        for people in group.values()
        for user_id, _snapshot in people
        if user_id
    }
    names = load_user_names(people_ids)

    # Строки с затреканным временем: механик по ним определяется таймером
    # (как на странице WO) — такие строки не считаются «без механика».
    tracked_map: dict = {}
    if wo_ids:
        tracked_rows = shop_db.wo_time_logs.aggregate([
            {"$match": {"shop_id": shop_id, "work_order_id": {"$in": wo_ids}, "labor_id": {"$nin": [None, ""]}}},
            {"$group": {"_id": {"wo": "$work_order_id", "labor": "$labor_id"}}},
        ])
        for r in tracked_rows:
            tracked_map.setdefault(r["_id"]["wo"], set()).add(str(r["_id"]["labor"]))

    # Привязанные парт-ордера — бейдж "PO #" в строке (зеркало бейджа
    # "WO #" в таблице Parts Orders).
    parts_orders_map: dict = {}
    if wo_ids:
        linked_orders = shop_db.parts_orders.find(
            {
                "shop_id": shop_id,
                "work_order_id": {"$in": wo_ids},
                "is_active": {"$ne": False},
                "is_return": {"$ne": True},
            },
            {"work_order_id": 1, "order_number": 1},
        ).sort("order_number", 1)
        for o in linked_orders:
            parts_orders_map.setdefault(o.get("work_order_id"), []).append(
                {"id": str(o["_id"]), "order_number": o.get("order_number")}
            )

    items = []
    for x in rows:
        totals = x.get("totals") if isinstance(x.get("totals"), dict) else {}

        labor_total = round2(totals.get("labor_total") if totals.get("labor_total") is not None else x.get("labor_total"))
        parts_total = round2(totals.get("parts_total") if totals.get("parts_total") is not None else x.get("parts_total"))
        sales_tax_total = round2(totals.get("sales_tax_total") if totals.get("sales_tax_total") is not None else x.get("sales_tax_total"))
        discount_total = round2(totals.get("discount_total") or 0)
        grand_total = round2(totals.get("grand_total") if totals.get("grand_total") is not None else x.get("grand_total"))

        status = (x.get("status") or "open").strip().lower()
        paid_amount = round2(paid_map.get(x.get("_id"), 0))
        balance = round2(max(0.0, grand_total - paid_amount))

        items.append(
            {
                "id": str(x.get("_id")),
                "wo_number": x.get("wo_number"),
                "customer": customers_map.get(x.get("customer_id")) or "-",
                "customer_inactive": x.get("customer_id") in inactive_customer_ids,
                "date": format_preferred_date_label(x.get("work_order_date"), x.get("created_at")),
                "unit": units_map.get(x.get("unit_id")) or "-",
                "mileage": x.get("mileage") or units_mileage_map.get(x.get("unit_id")),
                "labor_total": labor_total,
                "parts_total": parts_total,
                "sales_tax_total": sales_tax_total,
                "discount_total": discount_total,
                "grand_total": grand_total,
                "paid_amount": paid_amount,
                "balance": balance,
                "is_paid": status == "paid",
                "status": status,
                "is_in_progress": status == "in_progress",
                "working_now": _people_labels(working_people.get(x.get("_id")) or [], names, fallback="Mechanic"),
                "parts_orders": parts_orders_map.get(x.get("_id")) or [],
                "mechanics": _people_labels(assigned_people.get(x.get("_id")) or [], names),
                # Строка работ без механика — пометка в списке, пока WO не оплачен.
                "has_unassigned_labor": status != "paid" and has_unassigned_labor(x, tracked_map.get(x.get("_id"))),
                # Флаг «механик закончил» имеет смысл только пока WO в работе.
                # mechanic_done — все работавшие механики поставили Done;
                # mechanics_done — кто уже поставил (частичный Done).
                "mechanic_done": bool(x.get("mechanic_done")) and status == "in_progress",
                "mechanics_done": (
                    _people_labels(done_people.get(x.get("_id")) or [], names) if status == "in_progress" else []
                ),
                "mechanic_done_user_ids": (
                    [str(m.get("user_id")) for m in done_marks(x)] if status == "in_progress" else []
                ),
                "manager_confirmed": bool(x.get("manager_confirmed")),
            }
        )

    return items


def get_estimates_list(
    shop_db,
    shop_id: ObjectId,
    page: int,
    per_page: int,
    q: str = "",
    created_from=None,
    created_to_exclusive=None,
    group_cond: dict | None = None,
):
    estimate_statuses = ["estimate", "estimated", "quote", "quoted"]
    query = {"shop_id": shop_id, "status": {"$in": estimate_statuses}, "is_active": True}

    search_filter = build_regex_search_filter(
        q,
        text_fields=["status"],
        numeric_fields=["wo_number", "grand_total", "totals.grand_total", "totals.parts_total", "totals.labor_total"],
        object_id_fields=["_id", "customer_id", "unit_id", "shop_id", "tenant_id"],
    )

    if q:
        customer_ids = search_customer_ids(shop_db.customers, q)
        unit_ids = search_unit_ids(shop_db.units, q)

        extra = []
        if customer_ids:
            extra.append({"customer_id": {"$in": customer_ids}})
        if unit_ids:
            extra.append({"unit_id": {"$in": unit_ids}})

        if search_filter and extra:
            query = {"$and": [query, {"$or": [search_filter, *extra]}]}
        elif search_filter:
            query = {"$and": [query, search_filter]}
        elif extra:
            query = {"$and": [query, {"$or": extra}]}
    elif search_filter:
        query = {"$and": [query, search_filter]}

    created_at_filter = build_preferred_date_range_filter("work_order_date", created_from, created_to_exclusive)
    if created_at_filter:
        query = append_and_filter(query, created_at_filter)

    if group_cond:
        query = append_and_filter(query, group_cond)

    sort_params = get_sort_params(
        request.args,
        [("work_order_date", -1), ("created_at", -1)],
        ["wo_number", "status", "work_order_date", "grand_total", "created_at", "customer"],
    )

    if sort_params and sort_params[0][0] == "customer":
        rows, pagination = _paginate_by_customer(
            shop_db,
            shop_db.work_orders,
            query,
            page,
            per_page,
            sort_params[0][1],
        )
    else:
        rows, pagination = paginate_find(
            shop_db.work_orders,
            query,
            sort_params,
            page,
            per_page,
        )

    customer_ids = [x.get("customer_id") for x in rows if x.get("customer_id")]
    unit_ids = [x.get("unit_id") for x in rows if x.get("unit_id")]

    customers_map = {}
    inactive_customer_ids: set = set()
    if customer_ids:
        for c in shop_db.customers.find({"_id": {"$in": customer_ids}}):
            customers_map[c.get("_id")] = customer_label(c)
            if c.get("is_active") is False:
                inactive_customer_ids.add(c.get("_id"))

    units_map = {}
    units_mileage_map = {}
    if unit_ids:
        for u in shop_db.units.find({"_id": {"$in": unit_ids}}):
            units_map[u.get("_id")] = unit_label(u)
            units_mileage_map[u.get("_id")] = u.get("mileage")

    items = []
    for x in rows:
        totals = x.get("totals") if isinstance(x.get("totals"), dict) else {}

        labor_total = round2(totals.get("labor_total") if totals.get("labor_total") is not None else x.get("labor_total"))
        parts_total = round2(totals.get("parts_total") if totals.get("parts_total") is not None else x.get("parts_total"))
        sales_tax_total = round2(totals.get("sales_tax_total") if totals.get("sales_tax_total") is not None else x.get("sales_tax_total"))
        discount_total = round2(totals.get("discount_total") or 0)
        grand_total = round2(totals.get("grand_total") if totals.get("grand_total") is not None else x.get("grand_total"))

        status = (x.get("status") or "estimate").strip().lower()

        items.append(
            {
                "id": str(x.get("_id")),
                "wo_number": x.get("wo_number"),
                "customer": customers_map.get(x.get("customer_id")) or "-",
                "customer_inactive": x.get("customer_id") in inactive_customer_ids,
                "date": format_preferred_date_label(x.get("work_order_date"), x.get("created_at")),
                "unit": units_map.get(x.get("unit_id")) or "-",
                "mileage": x.get("mileage"),
                "labor_total": labor_total,
                "parts_total": parts_total,
                "sales_tax_total": sales_tax_total,
                "discount_total": discount_total,
                "grand_total": grand_total,
                "status": status,
            }
        )

    return items, pagination


def _paginate_by_customer(
    shop_db,
    collection,
    base_query: dict,
    page: int,
    per_page: int,
    direction: int,
    *,
    customer_id_resolver=None,
    indirect_lookup=None,
):
    """Paginate a collection by customer label (case-insensitive).

    - customer_id_resolver(doc) -> ObjectId|None. If None, defaults to doc["customer_id"].
    - indirect_lookup: optional tuple (target_collection, link_field_on_doc, customer_field_on_target).
      When provided, the lite docs include only _id and link_field_on_doc; we look up the
      target_collection to obtain customer_id (e.g. payments -> work_orders.customer_id).
    """
    import math as _math

    if indirect_lookup is not None:
        target_collection, link_field, target_customer_field = indirect_lookup
        projection = {"_id": 1, link_field: 1}
    else:
        projection = {"_id": 1, "customer_id": 1}

    lite_docs = list(collection.find(base_query, projection))

    if indirect_lookup is not None:
        link_ids = list({d.get(link_field) for d in lite_docs if d.get(link_field)})
        link_map = {}
        if link_ids:
            for t in target_collection.find(
                {"_id": {"$in": link_ids}}, {"_id": 1, target_customer_field: 1}
            ):
                link_map[t.get("_id")] = t.get(target_customer_field)
        get_customer_id = lambda d: link_map.get(d.get(link_field))
    elif customer_id_resolver is not None:
        get_customer_id = customer_id_resolver
    else:
        get_customer_id = lambda d: d.get("customer_id")

    cust_ids = list({get_customer_id(d) for d in lite_docs if get_customer_id(d)})
    label_map: dict = {}
    if cust_ids:
        for c in shop_db.customers.find(
            {"_id": {"$in": cust_ids}},
            {"company_name": 1, "first_name": 1, "last_name": 1, "contacts": 1},
        ):
            label_map[c.get("_id")] = (customer_label(c) or "").strip().lower()

    reverse = direction == -1
    lite_docs.sort(
        key=lambda d: (label_map.get(get_customer_id(d), ""), str(d.get("_id"))),
        reverse=reverse,
    )

    total = len(lite_docs)
    pages = max(1, _math.ceil(total / per_page)) if total else 1
    if page > pages:
        page = pages
    start = (page - 1) * per_page
    page_lite = lite_docs[start:start + per_page]
    page_ids = [d["_id"] for d in page_lite]

    docs_map: dict = {}
    if page_ids:
        for d in collection.find({"_id": {"$in": page_ids}}):
            docs_map[d.get("_id")] = d
    rows = [docs_map[_id] for _id in page_ids if _id in docs_map]

    meta = {
        "page": page,
        "per_page": per_page,
        "total": total,
        "pages": pages,
        "has_prev": page > 1,
        "has_next": page < pages,
        "prev_page": page - 1 if page > 1 else 1,
        "next_page": page + 1 if page < pages else pages,
    }
    return rows, meta
