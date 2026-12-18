"""
Экспорт списков страницы Work Orders в CSV / Excel: колонки файлов и сбор
строк вкладок Work Orders и Estimates (вкладка Payments собирает строки в
своём роуте — там лёгкие документы).

Строки — те же, что рисует таблица (services/listing.py), поэтому в файле
ровно то, что выдал поиск. Work orders несут в документах labors, поэтому
собираются порциями (table_export.collect_pages), а не одной «страницей».
"""
from __future__ import annotations

from bson import ObjectId

from app.blueprints.work_orders.services.listing import (
    get_estimates_list,
    get_in_work_orders,
    get_work_orders_list,
)
from app.utils import table_export
from app.utils.table_export import col


def _no_dash(key: str):
    """Значение строки списка без экранной заглушки «-» (нет клиента / юнита)."""
    def getter(row: dict):
        value = row.get(key)
        return "" if value == "-" else value
    return getter


def work_order_status(row: dict) -> str:
    """Статус строки, как его показывает бэдж списка."""
    if row.get("is_paid"):
        return "Paid"
    if row.get("mechanic_done"):
        return "Mechanic done"
    if row.get("is_in_progress"):
        return "In Progress"
    return "Unpaid"


def _parts_orders(row: dict) -> str:
    numbers = [str(po.get("order_number")) for po in row.get("parts_orders") or [] if po.get("order_number")]
    return ", ".join(f"#{n}" for n in numbers)


# Labor + Parts + Tax − Discount = Total; Total − Paid = Balance.
WORK_ORDER_COLUMNS = [
    col("WO #", "wo_number", "int"),
    col("Date", _no_dash("date"), "date"),
    col("Customer", _no_dash("customer")),
    col("Unit", _no_dash("unit")),
    col("Mileage", "mileage", "int"),
    col("Labor", "labor_total", "money"),
    col("Parts", "parts_total", "money"),
    col("Tax", "sales_tax_total", "money"),
    col("Discount", "discount_total", "money"),
    col("Total", "grand_total", "money"),
    col("Paid", "paid_amount", "money"),
    col("Balance", "balance", "money"),
    col("Status", work_order_status),
    col("Mechanics", "mechanics"),
    col("Parts Orders", _parts_orders),
]

ESTIMATE_COLUMNS = [
    col("Estimate #", "wo_number", "int"),
    col("Date", _no_dash("date"), "date"),
    col("Customer", _no_dash("customer")),
    col("Unit", _no_dash("unit")),
    col("Status", lambda row: str(row.get("status") or "estimate").replace("_", " ").title()),
    col("Labor", "labor_total", "money"),
    col("Parts", "parts_total", "money"),
    col("Tax", "sales_tax_total", "money"),
    col("Discount", "discount_total", "money"),
    col("Total", "grand_total", "money"),
]

# Строки вкладки Payments (api_get_all_payments).
PAYMENT_COLUMNS = [
    col("WO #", _no_dash("wo_number"), "int"),
    col("Customer", _no_dash("customer")),
    col("Amount", "amount", "money"),
    col("Method", "payment_method"),
    col("Date", lambda row: row.get("payment_date") or row.get("created_at"), "date"),
    col("Notes", "notes"),
]


def work_orders_rows(
    shop_db,
    shop_id: ObjectId,
    *,
    q: str = "",
    paid_status: str = "all",
    created_from=None,
    created_to_exclusive=None,
    group_cond: dict | None = None,
) -> list:
    """
    Строки вкладки Work Orders в порядке экрана: сначала группа «In Work»
    (она не знает фильтра дат — как и на странице), затем основной список
    со всех страниц.
    """
    rows = list(get_in_work_orders(shop_db, shop_id, q=q, paid_status=paid_status, group_cond=group_cond))

    def fetch_page(page: int, per_page: int):
        items, pagination, _totals = get_work_orders_list(
            shop_db,
            shop_id,
            page,
            per_page,
            q=q,
            paid_status=paid_status,
            created_from=created_from,
            created_to_exclusive=created_to_exclusive,
            exclude_in_work=True,
            group_cond=group_cond,
            with_totals=False,
        )
        return items, pagination

    return rows + table_export.collect_pages(fetch_page)


def estimates_rows(
    shop_db,
    shop_id: ObjectId,
    *,
    q: str = "",
    created_from=None,
    created_to_exclusive=None,
    group_cond: dict | None = None,
) -> list:
    """Строки вкладки Estimates со всех страниц."""
    def fetch_page(page: int, per_page: int):
        return get_estimates_list(
            shop_db,
            shop_id,
            page,
            per_page,
            q=q,
            created_from=created_from,
            created_to_exclusive=created_to_exclusive,
            group_cond=group_cond,
        )

    return table_export.collect_pages(fetch_page)
