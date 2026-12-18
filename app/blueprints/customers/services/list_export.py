"""
Экспорт списков раздела Customers в CSV / Excel: колонки файлов и имена.

Строки собирают сами роуты (routes.py: customers_page,
customer_details_page, customer_unit_details_page) — те же, что рисует
таблица, поэтому в файле ровно то, что выдал поиск. Здесь только описание
файла: какие колонки, какого типа, как назвать.

Деньги: колонки сумм и вкладки Payments / Estimates отдаются только с
work_orders.view_costs — так же, как их показывает страница (show_costs
приходит из роута).
"""
from __future__ import annotations

import re
from typing import NamedTuple

from app.utils.table_export import col


class ListFile(NamedTuple):
    """Файл одной таблицы: основа имени, колонки, имя листа Excel."""

    name: str
    columns: list
    sheet_title: str


def _no_dash(key: str):
    """Значение строки без экранной заглушки «-» (нет юнита / даты / пробега)."""
    def getter(row: dict):
        value = row.get(key)
        return "" if value == "-" else value
    return getter


def wo_status_label(row: dict) -> str:
    """Статус WO, как его показывает бэдж wo_status_badge (components/ui.html):
    in_progress → «In Progress», пусто → «Open»."""
    status = str(row.get("status") or "").lower().replace("_", " ").strip()
    return status.title() if status else "Open"


def file_name(label, suffix: str, fallback: str) -> str:
    """
    Основа имени файла списка одного клиента / юнита:
    «Trucking Empire CO» + work_orders → trucking_empire_co_work_orders.
    Имя не из латиницы и цифр — fallback («customer», «unit»).
    """
    slug = re.sub(r"[^a-z0-9]+", "_", str(label or "").lower()).strip("_")[:40].strip("_")
    return f"{slug or fallback}_{suffix}"


# ── список клиентов (/customers) ──────────────────────────────────────


def customer_columns(show_balance: bool) -> list:
    """Колонки списка клиентов. Current Balance — только с правом на цены
    (на странице эту колонку без него тоже не рисуют)."""
    columns = [
        col("Company", "company_name"),
        col("Group", "group_name"),
        col("Contact", "main_contact_name"),
        col("Phone", "main_contact_phone"),
        col("Email", "main_contact_email"),
        col("Address", "address"),
        # Документ без is_active — активный клиент (как в фильтре статуса).
        col("Active", lambda row: row.get("is_active") is not False, "bool"),
    ]
    if show_balance:
        columns.append(col("Current Balance", "current_balance", "money"))
    return columns


# ── карточка клиента и карточка юнита ─────────────────────────────────


def work_order_columns(show_costs: bool, with_unit: bool = True) -> list:
    """Work orders клиента (with_unit) или одного юнита. Суммы — только с
    правом на цены."""
    columns = [
        col("WO #", _no_dash("wo_number"), "int"),
        col("Status", wo_status_label),
    ]
    if with_unit:
        columns.append(col("Unit", _no_dash("unit")))
    if show_costs:
        # Grand Total − Paid = Remaining (не меньше нуля).
        columns += [
            col("Grand Total", "grand_total", "money"),
            col("Paid", "paid_amount", "money"),
            col("Remaining", "remaining_balance", "money"),
        ]
    columns.append(col("Date", _no_dash("created_at"), "date"))
    return columns


# Юниты клиента: на экране год / марка / модель / VIN свёрнуты в одну
# ячейку «Unit» — в файле это отдельные колонки.
UNIT_COLUMNS = [
    col("Unit #", _no_dash("unit_number")),
    col("Year", "year", "int"),
    col("Make", "make"),
    col("Model", "model"),
    col("VIN", _no_dash("vin")),
    col("Mileage", _no_dash("mileage"), "int"),
    col("Active", "is_active", "bool"),
    col("Created", _no_dash("created_at"), "date"),
]

PAYMENT_COLUMNS = [
    col("WO #", _no_dash("wo_number"), "int"),
    col("Amount", "amount", "money"),
    col("Method", "payment_method"),
    col("Notes", "notes"),
    col("Date", _no_dash("created_at"), "date"),
]

ESTIMATE_COLUMNS = [
    col("Estimate #", _no_dash("wo_number"), "int"),
    col("Status", wo_status_label),
    col("Unit", _no_dash("unit")),
    col("Total", "grand_total", "money"),
    col("Date", _no_dash("created_at"), "date"),
]


def customer_tab_file(tab: str, customer_label: str, show_costs: bool) -> ListFile | None:
    """
    Файл активной вкладки карточки клиента; None — у вкладки нет таблицы
    (Details). Payments и Estimates — деньги: без права на цены роут эти
    вкладки не открывает, а здесь они не отдаются и при ошибке в роуте.
    """
    def name(suffix: str) -> str:
        return file_name(customer_label, suffix, "customer")

    if tab == "work_orders":
        return ListFile(name("work_orders"), work_order_columns(show_costs), "Work Orders")
    if tab == "units":
        return ListFile(name("units"), UNIT_COLUMNS, "Units")
    if tab == "payments" and show_costs:
        return ListFile(name("payments"), PAYMENT_COLUMNS, "Payments")
    if tab == "estimates" and show_costs:
        return ListFile(name("estimates"), ESTIMATE_COLUMNS, "Estimates")
    return None


def unit_tab_file(tab: str, unit_label: str, show_costs: bool) -> ListFile | None:
    """Файл вкладки Work Orders карточки юнита (unit_label — номер юнита или
    VIN: unit_tx_7_work_orders); None — у вкладки нет таблицы (Details)."""
    if tab != "work_orders":
        return None
    return ListFile(
        file_name(f"unit {unit_label or ''}", "work_orders", "unit"),
        work_order_columns(show_costs, with_unit=False),
        "Work Orders",
    )
