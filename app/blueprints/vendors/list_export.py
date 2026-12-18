"""
Списки раздела Vendors для экспорта в CSV / Excel (app/utils/table_export.py):
колонки файла вендоров и файла заказов вендора, плюс расчёт баланса вендора —
общий для колонки Balance на странице (/vendors/api/balances) и для файла.

Учётные данные порталов (логин, пароль) в файлы не попадают никогда: вид
«Portal logins» экспорта не имеет, а в списке вендоров этих колонок нет.
"""
from __future__ import annotations

from app.utils.table_export import col


def unpaid_balances(orders_coll, shop_id, vendor_ids) -> dict:
    """
    Баланс вендора = сумма remaining_balance его парт-ордеров: {vendor_id: сумма}.
    Заказы из почты до подтверждения человеком — ещё не долг.
    """
    vendor_ids = [v for v in vendor_ids if v]
    if not vendor_ids:
        return {}
    pipeline = [
        {
            "$match": {
                "shop_id": shop_id,
                "vendor_id": {"$in": vendor_ids},
                "is_active": {"$ne": False},
                "needs_confirmation": {"$ne": True},
            }
        },
        {
            "$group": {
                "_id": "$vendor_id",
                "balance_total": {"$sum": {"$ifNull": ["$remaining_balance", 0]}},
            }
        },
    ]
    balances = {}
    for row in orders_coll.aggregate(pipeline):
        vendor_id = row.get("_id") if isinstance(row, dict) else None
        if not vendor_id:
            continue
        try:
            balances[vendor_id] = round(float(row.get("balance_total") or 0), 2)
        except (TypeError, ValueError):
            balances[vendor_id] = 0.0
    return balances


def vendor_columns(with_balance: bool) -> list:
    """
    Колонки списка вендоров. Balance — долг по заказам: только тому, кто
    видит парт-ордера (parts_orders.view), как и на странице.
    """
    columns = [
        col("Name", "name"),
        col("Phone", "main_contact_phone"),
        col("Email", "main_contact_email"),
        col("Website", "website"),
        col("Primary Contact", "main_contact_name"),
        col("Address", "address"),
        col("Notes", "notes"),
    ]
    if with_balance:
        columns.append(col("Balance", "export_balance", "money"))
    columns.append(col("Status", lambda row: "Inactive" if row.get("is_active") is False else "Active"))
    return columns


# Строки окна «Part Orders» вендора (vendors_api_part_orders).
VENDOR_ORDER_COLUMNS = [
    col("Order #", lambda row: "" if row.get("order_number") == "-" else row.get("order_number"), "int"),
    col("Created", "created_at", "date"),
    col("Status", lambda row: str(row.get("status") or "").replace("_", " ").title()),
    col("Items", "items_count", "int"),
    col("Amount", "total_amount", "money"),
]
