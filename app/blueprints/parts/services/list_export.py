"""
Экспорт списков страницы Parts в CSV / Excel (app/utils/table_export.py):
колонки файлов вкладок Parts, Parts Orders, Parts Orders Payments, Cores,
Cores Returns и Stocktakes.

Строки собирает сам parts_page — те же словари, что уходят в таблицу вкладки
(тот же поиск, фильтры и сортировка, только без пагинации), поэтому в файле
ровно то, что выдал поиск. Здесь только то, как строка ложится в колонки:
экранные заглушки «-» в файл не идут, а значения, которые на экране свёрнуты
в одну ячейку (остаток + минимум + бэдж, «Return · #N», «3 / 10»), разложены
по отдельным колонкам.

Себестоимость (Avg cost, Last price, Core Cost, Credit возврата коров) — только
с правом parts.view_costs, как и на странице. Учётных данных порталов вендоров
в строках вкладок нет и в файлы они не попадают.
"""
from __future__ import annotations

from app.utils import table_export
from app.utils.permissions import can_view_part_costs
from app.utils.table_export import col

# Документ парта для файла: всё, кроме поискового индекса — он нужен только
# запросу и на тысячах партов занимает больше памяти, чем остальные поля.
PART_EXPORT_PROJECTION = {"search_terms": 0}

# Документ заказа для файла. Из позиций — только то, из чего считается сумма
# заказа (routes._parts_order_amounts: quantity, price, core_charge): заказов
# в выборке могут быть тысячи, а полные позиции нужны лишь окну заказа.
# Начнёт сумма зависеть от нового поля позиции — добавить его сюда.
ORDER_EXPORT_PROJECTION = {
    "_id": 1,
    "vendor_id": 1,
    "order_number": 1,
    "status": 1,
    "vendor_bill": 1,
    "order_date": 1,
    "created_at": 1,
    "items.quantity": 1,
    "items.price": 1,
    "items.core_charge": 1,
    "non_inventory_amounts": 1,
    "is_return": 1,
    "return_for_order_number": 1,
    "work_order_number": 1,
    "needs_confirmation": 1,
}


# ── значения ──────────────────────────────────────────────────────────


def _no_dash(key: str):
    """Значение строки без экранной заглушки «-» (нет вендора / номера / даты)."""
    def getter(row: dict):
        value = row.get(key)
        return "" if value == "-" else value
    return getter


def _label(value) -> str:
    """Ключ статуса подписью: partially_paid → Partially Paid."""
    return str(value or "").replace("_", " ").strip().title()


def _part_in_stock(row: dict):
    """Остаток парта; у парта без учёта остатков (на экране «Not tracked») — пусто."""
    if row.get("do_not_track_inventory"):
        return ""
    stock = row.get("in_stock")
    return 0 if stock is None else stock


def _part_min_stock(row: dict):
    return row.get("min_stock") if row.get("min_stock_enabled") else ""


def _part_stock_level(row: dict) -> str:
    """Бэдж минимального остатка: Below min / Near min."""
    if row.get("do_not_track_inventory") or not row.get("min_stock_enabled"):
        return ""
    return {"below": "Below min", "near": "Near min"}.get(row.get("stock_state") or "", "")


def _part_location(row: dict) -> str:
    """Локация парта; остаток, разложенный по нескольким, — «A × 3; B × 2»."""
    breakdown = row.get("locations_breakdown") or []
    if len(breakdown) > 1:
        return "; ".join(f"{b.get('name')} × {b.get('qty')}" for b in breakdown)
    if len(breakdown) == 1:
        return breakdown[0].get("name") or ""
    return row.get("location_name") or ""


def _order_only(key: str):
    """Paid / Balance заказа; у возврата вендору (кредит) их нет — пусто."""
    def getter(row: dict):
        return "" if row.get("is_return") else row.get(key)
    return getter


def order_invoice_label(row: dict) -> str:
    """Колонка Invoice, как её показывает бэдж: Paid / Partially Paid / Unpaid / Credit."""
    if row.get("is_return"):
        return "Credit"
    status = str(row.get("payment_status") or "").lower()
    if status == "paid":
        return "Paid"
    if status == "partially_paid":
        return "Partially Paid"
    return "Unpaid"


def order_status_label(row: dict) -> str:
    """Колонка Status в порядке экрана: возврат, получен, ждёт подтверждения, статус заказа."""
    if row.get("is_return"):
        return "Returned"
    if row.get("status") == "received":
        return "Received"
    if row.get("needs_confirmation"):
        return "Not confirmed"
    return _label(row.get("status") or "ordered")


def _stocktake_value(key: str):
    """Shortage / Overage считаются при завершении; у открытой и отменённой — пусто."""
    def getter(row: dict):
        return row.get(key) if row.get("status") == "completed" else ""
    return getter


def _stocktake_status(row: dict) -> str:
    status = row.get("status")
    if status == "open":
        return "Open"
    if status == "completed":
        return "Completed"
    return "Cancelled"


# ── колонки вкладок ───────────────────────────────────────────────────


def part_columns(view_costs: bool) -> list:
    """Вкладка Parts. Avg cost / Last price — только с parts.view_costs."""
    columns = [
        col("Part #", "part_number"),
        col("Description", "description"),
        col("Reference", "reference"),
        col("Cross refs", "cross_ref_numbers"),
        col("In stock", _part_in_stock, "number"),
        col("Unit", "unit_label"),
        col("Tracks inventory", lambda row: not row.get("do_not_track_inventory"), "bool"),
        col("Min stock", _part_min_stock, "number"),
        col("Stock level", _part_stock_level),
    ]
    if view_costs:
        columns += [
            # На экране у парта без себестоимости стоит 0.00.
            col("Avg cost", lambda row: row.get("average_cost") or 0, "money"),
            col("Last price", "last_price", "money"),
            col("Last price order #", "last_price_order_number", "int"),
        ]
    columns += [
        col("Vendor", "vendor_name"),
        col("Category", "category_name"),
        col("Location", _part_location),
        col("Status", lambda row: "Inactive" if row.get("is_active") is False else "Active"),
    ]
    return columns


# Вкладка Parts Orders. Total возврата — со знаком минус, как на экране.
ORDER_COLUMNS = [
    col("Order #", "order_number", "int"),
    col("Type", lambda row: "Return" if row.get("is_return") else "Order"),
    col("Return for order #", "return_for_order_number", "int"),
    col("WO #", "work_order_number", "int"),
    col("Vendor Bill", "vendor_bill"),
    col("Vendor", _no_dash("vendor")),
    col("Items", "items_count", "int"),
    col("Total", "total_amount", "money"),
    col("Paid", _order_only("paid_amount"), "money"),
    col("Balance", _order_only("remaining_balance"), "money"),
    col("Invoice", order_invoice_label),
    col("Status", order_status_label),
    col("Date", _no_dash("created_at"), "date"),
]

# Вкладка Parts Orders Payments (таблица платежей; справочная таблица
# «Vendor credits» под ней в файл не входит).
PAYMENT_COLUMNS = [
    col("Order #", _no_dash("order_number"), "int"),
    col("Vendor", _no_dash("vendor")),
    col("Order Status", lambda row: _label(row.get("order_status") or "ordered")),
    col("Amount", "amount", "money"),
    col("Method", "payment_method"),
    col("Date", _no_dash("created_at"), "date"),
    col("Notes", "notes"),
]


def core_columns(view_costs: bool) -> list:
    """Вкладка Cores. Core Cost — только с parts.view_costs."""
    columns = [
        col("Part #", _no_dash("part_number")),
        col("Description", "description"),
    ]
    if view_costs:
        columns.append(col("Core Cost", "core_cost", "money"))
    columns += [
        col("Quantity", "quantity", "number"),
        col("Updated", _no_dash("updated_at"), "date"),
    ]
    return columns


def core_return_columns(view_costs: bool) -> list:
    """Вкладка Cores Returns. Core Cost и Credit — только с parts.view_costs."""
    columns = [
        col("Part #", _no_dash("part_number")),
        col("Description", "description"),
        col("Qty", "quantity", "number"),
    ]
    if view_costs:
        columns += [
            col("Core Cost", "core_cost", "money"),
            col("Credit", "credit_total", "money"),
        ]
    columns += [
        col("Vendor", _no_dash("vendor")),
        col("Notes", "notes"),
        col("Returned", _no_dash("returned_at"), "date"),
    ]
    return columns


# Вкладка Stocktakes. Scope: пустые Location и Category — весь склад.
STOCKTAKE_COLUMNS = [
    col("Stocktake #", lambda row: f"ST-{row.get('number')}" if row.get("number") is not None else ""),
    col("Name", "name"),
    col("Scope location", "scope_location"),
    col("Scope category", "scope_category"),
    col("Status", _stocktake_status),
    col("Counted", "items_counted", "int"),
    col("Items", "items_total", "int"),
    col("Shortage", _stocktake_value("shortage_value"), "money"),
    col("Overage", _stocktake_value("overage_value"), "money"),
    col("Created", _no_dash("created_label"), "date"),
]

# Вкладка (?tab=) → основа имени файла.
FILE_NAMES = {
    "parts": "parts",
    "orders": "parts_orders",
    "payments": "parts_order_payments",
    "cores": "cores",
    "cores_returns": "core_returns",
    "stocktakes": "stocktakes",
}


def tab_columns(tab: str, view_costs: bool) -> list:
    """Колонки файла вкладки; view_costs — есть ли у пользователя parts.view_costs."""
    if tab == "parts":
        return part_columns(view_costs)
    if tab == "orders":
        return ORDER_COLUMNS
    if tab == "payments":
        return PAYMENT_COLUMNS
    if tab == "cores":
        return core_columns(view_costs)
    if tab == "cores_returns":
        return core_return_columns(view_costs)
    if tab == "stocktakes":
        return STOCKTAKE_COLUMNS
    raise ValueError(f"Parts page has no list to export for tab {tab!r}")


def send_tab(fmt: str, tab: str, rows: list):
    """Файл активной вкладки из её строк; колонки себестоимости — по праву пользователя."""
    return table_export.send(fmt, FILE_NAMES[tab], tab_columns(tab, can_view_part_costs()), rows)
