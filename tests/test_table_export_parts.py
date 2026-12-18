# -*- coding: utf-8 -*-
"""
Экспорт таблиц страницы Parts в CSV / Excel: /parts/?tab=<вкладка>&export=csv|xlsx
(app/utils/table_export + app/blueprints/parts/services/list_export).

Файл отдаёт тот же роут, что рисует таблицу, поэтому для каждой вкладки
(Parts, Parts Orders, Parts Orders Payments, Cores, Cores Returns, Stocktakes):
- в файле все страницы текущего поиска, а не открытая;
- поиск и фильтры сужают файл так же, как таблицу;
- суммы и количества — числа, даты — даты, экранные заглушки «-» — пусто;
- вкладку выбирает параметр tab.

Права: без import_export.export — 403 и кнопки на странице нет; без
parts.view_costs колонок себестоимости в файле нет; учётные данные порталов
вендоров в файлы не попадают.
"""
from __future__ import annotations

import csv
import html as html_lib
import io
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import openpyxl
import pytest
from bson import ObjectId
from pymongo import MongoClient
from werkzeug.security import generate_password_hash

from app.utils import table_export as te
from app.utils.parts_search import build_parts_search_terms
from tests.conftest import SHOP_A_DB, TENANT_A_DB, TEST_MONGO_URI, login

PASSWORD = "password123"
NO_EXPORT_EMAIL = "pxe.noexport@test.local"
NO_EXPORT_ROLE = "pxe_no_export"
NO_COSTS_EMAIL = "pxe.nocosts@test.local"
NO_COSTS_ROLE = "pxe_no_costs"

VENDOR_ONE = "PXE Vendor One"
VENDOR_TWO = "PXE Vendor Two"
PORTAL_LOGIN = "pxe-portal@vendor.test"
PORTAL_PASSWORD_ENC = "PXE-ENC-TOKEN-0001"
RACK_A = "PXE Warehouse › PXE Rack A"
RACK_B = "PXE Warehouse › PXE Rack B"

TABS = ("parts", "orders", "payments", "cores", "cores_returns", "stocktakes")
OLD = datetime(2020, 1, 1, 12, tzinfo=timezone.utc)


def _now():
    return datetime.now(timezone.utc)


def _get(client, **params):
    return client.get("/parts/", query_string=params)


def _csv_rows(response):
    """Строки CSV-ответа как словари по заголовкам."""
    assert response.status_code == 200, response.get_data(as_text=True)[:300]
    assert response.mimetype == "text/csv"
    assert "attachment" in response.headers["Content-Disposition"]
    raw = response.get_data()
    assert raw.startswith(b"\xef\xbb\xbf"), "BOM: без него Excel ломает не-латиницу"
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig")))
    header = next(reader)
    return header, [dict(zip(header, line)) for line in reader]


def _xlsx_sheet(response):
    assert response.status_code == 200, response.get_data(as_text=True)[:300]
    assert response.mimetype == te.XLSX_MIME
    return openpyxl.load_workbook(io.BytesIO(response.get_data())).active


def _is_today_label(label: str) -> bool:
    """Подпись MM/DD/YYYY — сегодняшняя дата магазина (таймзона сдвигает не больше чем на день)."""
    parsed = datetime.strptime(label, "%m/%d/%Y").replace(tzinfo=timezone.utc)
    return abs(parsed - _now()) < timedelta(days=2)


def _export_links(page_html: str) -> list[dict]:
    """Ссылки кнопок Export на странице: [{path, params}]."""
    links = []
    for href in re.findall(r'class="dropdown-item js-table-export"[^>]*?href="([^"]+)"', page_html, flags=re.S):
        parts = urlsplit(html_lib.unescape(href))
        links.append({"path": parts.path, "params": {k: v[0] for k, v in parse_qs(parts.query).items()},
                      "href": html_lib.unescape(href)})
    return links


# ───────────────────────── данные ─────────────────────────


@pytest.fixture(scope="module")
def mongo():
    client = MongoClient(TEST_MONGO_URI, serverSelectionTimeoutMS=3000)
    yield client
    client.close()


@pytest.fixture(scope="module")
def limited_users(seed, mongo):
    """Двое с доступом к Parts: один без «Run data exports», второй без себестоимости."""
    roles = mongo[TENANT_A_DB].roles
    users = mongo["roobico_test_master"].users
    grants = {
        NO_EXPORT_ROLE: ["parts.view", "parts.view_costs", "parts.edit", "parts.adjust_stock", "parts_orders.view"],
        NO_COSTS_ROLE: ["parts.view", "parts_orders.view", "import_export.export"],
    }
    for key, permissions in grants.items():
        roles.update_one(
            {"key": key},
            {"$set": {"key": key, "name": key, "is_system": False, "permissions": permissions}},
            upsert=True,
        )
    docs = [
        {"_id": ObjectId(), "email": email, "password_hash": generate_password_hash(PASSWORD),
         "first_name": "Pxe", "last_name": role, "is_active": True, "tenant_id": seed["tenant_a"]["_id"],
         "shop_ids": [str(seed["shop_a"]["_id"])], "role": role, "created_at": _now()}
        for email, role in ((NO_EXPORT_EMAIL, NO_EXPORT_ROLE), (NO_COSTS_EMAIL, NO_COSTS_ROLE))
    ]
    users.insert_many(docs)
    yield docs
    users.delete_many({"_id": {"$in": [d["_id"] for d in docs]}})
    roles.delete_many({"key": {"$in": list(grants)}})


@pytest.fixture(scope="module")
def listed(seed, mongo):
    """Свои вендоры, категория, локации и строки для каждой вкладки — всё с префиксом PXE."""
    db = mongo[SHOP_A_DB]
    shop_id, tenant_id = seed["shop_a"]["_id"], seed["tenant_a"]["_id"]
    now = _now()
    base = {"shop_id": shop_id, "tenant_id": tenant_id, "is_active": True, "created_at": now, "updated_at": now}

    vendor_one = {**base, "_id": ObjectId(), "name": VENDOR_ONE,
                  "portal_login": PORTAL_LOGIN, "portal_password_enc": PORTAL_PASSWORD_ENC}
    vendor_two = {**base, "_id": ObjectId(), "name": VENDOR_TWO}
    db.vendors.insert_many([vendor_one, vendor_two])
    category = {**base, "_id": ObjectId(), "name": "PXE Filters", "slug": "pxe-filters"}
    db.parts_categories.insert_one(category)
    warehouse = {**base, "_id": ObjectId(), "name": "PXE Warehouse", "parent_id": None}
    rack_a = {**base, "_id": ObjectId(), "name": "PXE Rack A", "parent_id": warehouse["_id"]}
    rack_b = {**base, "_id": ObjectId(), "name": "PXE Rack B", "parent_id": warehouse["_id"]}
    db.parts_locations.insert_many([warehouse, rack_a, rack_b])

    def part(number, description, **extra):
        doc = {**base, "_id": ObjectId(), "part_number": number, "description": description, "reference": "",
               "in_stock": 0, "average_cost": None, "do_not_track_inventory": False,
               "search_terms": build_parts_search_terms(number, description, "")}
        doc.update(extra)
        return doc

    parts = {
        # остаток по двум локациям, ниже минимума, со всеми ценами и кросс-референсом
        "p1": part("PXE-P1", "PXE oil filter", reference="REF-1", in_stock=5, average_cost=12.5, last_price=13.25,
                   last_price_order_number=881001, vendor_id=vendor_one["_id"], category_id=category["_id"],
                   location_id=rack_a["_id"], min_stock_enabled=True, min_stock=10, unit_of_measure="gallon",
                   interchange_group="pxe-group"),
        # без учёта остатков, без вендора / категории / локации / себестоимости
        "p2": part("PXE-P2", "PXE shop labor kit", do_not_track_inventory=True),
        # неактивный, близко к минимуму, одна локация
        "p3": part("PXE-P3", "PXE old belt", in_stock=7, average_cost=2.0, is_active=False,
                   location_id=rack_b["_id"], min_stock_enabled=True, min_stock=6),
        "p4": part("PXE-P4", "PXE oil filter alt", in_stock=40, average_cost=1.1, vendor_id=vendor_two["_id"],
                   interchange_group="pxe-group"),
    }
    db.parts.insert_many(list(parts.values()))
    db.part_location_stock.insert_many([
        {"shop_id": shop_id, "part_id": parts["p1"]["_id"], "location_id": rack_a["_id"], "qty": 3},
        {"shop_id": shop_id, "part_id": parts["p1"]["_id"], "location_id": rack_b["_id"], "qty": 2},
    ])

    def order(number, vendor, items, **extra):
        doc = {**base, "_id": ObjectId(), "order_number": number, "vendor_id": vendor["_id"], "status": "ordered",
               "vendor_bill": f"PXE-BILL-{number}", "items": items, "non_inventory_amounts": [],
               "payment_status": "unpaid", "order_date": now}
        doc.update(extra)
        return doc

    def item(key, quantity, price, **extra):
        return {"part_id": parts[key]["_id"], "part_number": parts[key]["part_number"],
                "description": parts[key]["description"], "quantity": quantity, "price": price, **extra}

    orders = {
        # 2 × (10 + 5 core) + 20 + 7.50 shop supply = 57.50; внесено 20.00
        "received": order(881001, vendor_one, [item("p1", 2, 10.0, core_charge=5.0), item("p4", 1, 20.0)],
                          status="received", payment_status="partially_paid", work_order_number=4321,
                          work_order_id=ObjectId(), notes="PXE order note",
                          non_inventory_amounts=[{"type": "shop_supply", "description": "Rags", "amount": 7.5}]),
        "paid": order(881002, vendor_one, [item("p1", 1, 40.0)], payment_status="paid"),
        "unconfirmed": order(881003, vendor_two, [item("p4", 3, 3.33)], needs_confirmation=True,
                             source={"from_email": "sales@pxe-vendor.test"},
                             unmatched_items=[{"description": "Unknown line"}]),
        "return": order(881004, vendor_one, [item("p1", 1, 10.0, core_charge=5.0)], status="returned",
                        is_return=True, return_for_order_number=881001, payment_status="credit", credit_total=15.0),
        "old": order(881005, vendor_two, [item("p4", 1, 100.0)], order_date=OLD, created_at=OLD),
    }
    db.parts_orders.insert_many(list(orders.values()))

    def payment(order_id, amount, method, note, **extra):
        doc = {"_id": ObjectId(), "shop_id": shop_id, "parts_order_id": order_id, "amount": amount,
               "payment_method": method, "notes": note, "is_active": True, "payment_date": now, "created_at": now}
        doc.update(extra)
        return doc

    payments = [
        payment(orders["received"]["_id"], 20.0, "check", "PXE pay one"),
        payment(orders["paid"]["_id"], 40.0, "cash", "PXE pay two"),
        payment(orders["old"]["_id"], 5.0, "card", "PXE pay old", payment_date=OLD, created_at=OLD),
        payment(ObjectId(), 1.0, "cash", "PXE pay orphan"),                      # заказ удалён
        payment(orders["received"]["_id"], 999.0, "cash", "PXE pay deleted", is_active=False),
    ]
    db.parts_order_payments.insert_many(payments)

    cores = [
        {**base, "_id": ObjectId(), "part_id": parts["p1"]["_id"], "part_number": "PXE-CORE-1",
         "description": "PXE alternator core", "core_cost": 45.0, "quantity": 2, "updated_at": OLD},
        {**base, "_id": ObjectId(), "part_id": parts["p4"]["_id"], "part_number": "PXE-CORE-2",
         "description": "", "core_cost": 30.0, "quantity": 1},
        {**base, "_id": ObjectId(), "part_id": ObjectId(), "part_number": "PXE-CORE-3",
         "description": "PXE returned core", "core_cost": 10.0, "quantity": 0},    # на руках нет — в списке нет
    ]
    db.cores.insert_many(cores)

    core_returns = [
        {**base, "_id": ObjectId(), "part_number": "PXE-CORE-1", "description": "PXE alternator core",
         "quantity": 1, "core_cost": 45.0, "credit_total": 45.0, "vendor_name": VENDOR_ONE,
         "notes": "PXE return one", "returned_at": now},
        {**base, "_id": ObjectId(), "part_number": "PXE-CORE-2", "description": "", "quantity": 2,
         "core_cost": 30.0, "credit_total": 60.0, "vendor_name": "", "notes": "", "returned_at": now},
        {**base, "_id": ObjectId(), "part_number": "PXE-CORE-1", "description": "PXE alternator core",
         "quantity": 3, "core_cost": 45.0, "credit_total": 135.0, "vendor_name": VENDOR_ONE,
         "notes": "PXE return old", "returned_at": OLD, "created_at": OLD},
    ]
    db.core_returns.insert_many(core_returns)

    stocktakes = [
        {**base, "_id": ObjectId(), "number": 990001, "name": "PXE count one", "status": "completed",
         "scope": {"location_path": RACK_A, "category_name": "PXE Filters"}, "items_total": 10,
         "totals": {"items_counted": 8, "items_adjusted": 2, "shortage_value": 12.5, "overage_value": 3.0},
         "created_at": OLD},
        {**base, "_id": ObjectId(), "number": 990002, "name": "PXE count two", "status": "open",
         "scope": {}, "items_total": 4},
        {**base, "_id": ObjectId(), "number": 990003, "name": "PXE count three", "status": "cancelled",
         "scope": {}, "items_total": 2, "totals": {"shortage_value": 99.0, "overage_value": 77.0}},
        {**base, "_id": ObjectId(), "number": 990004, "name": "PXE count removed", "status": "open",
         "scope": {}, "items_total": 1, "is_active": False},
    ]
    db.stocktakes.insert_many(stocktakes)
    db.stocktake_items.insert_one({"_id": ObjectId(), "stocktake_id": stocktakes[1]["_id"],
                                   "part_id": parts["p1"]["_id"], "location_id": rack_a["_id"], "status": "counted"})

    yield {"parts": parts, "orders": orders}

    part_ids = [p["_id"] for p in parts.values()]
    stocktake_ids = [s["_id"] for s in stocktakes]
    db.stocktake_items.delete_many({"stocktake_id": {"$in": stocktake_ids}})
    db.stocktakes.delete_many({"_id": {"$in": stocktake_ids}})
    db.core_returns.delete_many({"_id": {"$in": [r["_id"] for r in core_returns]}})
    db.cores.delete_many({"_id": {"$in": [c["_id"] for c in cores]}})
    db.parts_order_payments.delete_many({"_id": {"$in": [p["_id"] for p in payments]}})
    db.parts_orders.delete_many({"_id": {"$in": [o["_id"] for o in orders.values()]}})
    db.part_location_stock.delete_many({"part_id": {"$in": part_ids}})
    db.parts.delete_many({"_id": {"$in": part_ids}})
    db.parts_locations.delete_many({"_id": {"$in": [warehouse["_id"], rack_a["_id"], rack_b["_id"]]}})
    db.parts_categories.delete_one({"_id": category["_id"]})
    db.vendors.delete_many({"_id": {"$in": [vendor_one["_id"], vendor_two["_id"]]}})


# ───────────────────────── вкладка Parts ─────────────────────────

PART_HEADER = ["Part #", "Description", "Reference", "Cross refs", "In stock", "Unit", "Tracks inventory",
               "Min stock", "Stock level", "Avg cost", "Last price", "Last price order #", "Vendor", "Category",
               "Location", "Status"]


def test_parts_export_has_every_page_of_the_current_search(client, listed):
    login(client)
    # одна строка на странице и открыта вторая: в файле — весь список
    shown = {"tab": "parts", "q": "PXE-P", "status": "all", "parts_per_page": 1, "parts_page": 2}
    assert "Page 2 of 4 · 4 total" in _get(client, **shown).get_data(as_text=True)

    response = _get(client, **shown, export="csv")
    header, rows = _csv_rows(response)
    assert response.headers["Content-Disposition"].startswith("attachment; filename=parts_")
    assert header == PART_HEADER
    assert [r["Part #"] for r in rows] == ["PXE-P1", "PXE-P2", "PXE-P3", "PXE-P4"]

    p1, p2, p3, p4 = rows
    assert (p1["Description"], p1["Reference"], p1["Cross refs"]) == ("PXE oil filter", "REF-1", "PXE-P4")
    # остаток, единица, минимум и бэдж — отдельными колонками, а не одной ячейкой
    assert (p1["In stock"], p1["Unit"], p1["Tracks inventory"], p1["Min stock"], p1["Stock level"]) == (
        "5", "Gallon", "Yes", "10", "Below min")
    assert (p1["Avg cost"], p1["Last price"], p1["Last price order #"]) == ("12.50", "13.25", "881001")
    assert (p1["Vendor"], p1["Category"], p1["Status"]) == (VENDOR_ONE, "PXE Filters", "Active")
    assert p1["Location"] == f"{RACK_A} × 3; {RACK_B} × 2"

    # «Not tracked», «-» и пустые ячейки экрана в файл не идут
    assert (p2["In stock"], p2["Tracks inventory"], p2["Min stock"], p2["Stock level"]) == ("", "No", "", "")
    assert (p2["Avg cost"], p2["Last price"], p2["Last price order #"]) == ("0.00", "", "")
    assert (p2["Vendor"], p2["Category"], p2["Location"], p2["Cross refs"], p2["Unit"]) == ("", "", "", "", "Each")

    assert (p3["Status"], p3["In stock"], p3["Min stock"], p3["Stock level"], p3["Location"]) == (
        "Inactive", "7", "6", "Near min", RACK_B)
    assert (p4["Cross refs"], p4["Vendor"], p4["In stock"]) == ("PXE-P1", VENDOR_TWO, "40")


def test_parts_export_follows_the_filters(client, listed):
    login(client)

    def numbers(**params):
        return [r["Part #"] for r in _csv_rows(_get(client, tab="parts", export="csv", **params))[1]]

    assert numbers(q="PXE-P") == ["PXE-P1", "PXE-P2", "PXE-P4"]                 # по умолчанию — только активные
    assert numbers(q="PXE-P", status="inactive") == ["PXE-P3"]
    assert numbers(q="PXE-P", status="all", stock_level="below") == ["PXE-P1"]
    assert numbers(q="PXE-P", status="all", stock_level="near") == ["PXE-P1", "PXE-P3"]
    assert numbers(q=VENDOR_TWO, status="all") == ["PXE-P4"]                    # поиск по имени вендора
    assert numbers(q="PXE-P", status="all", sort_by="in_stock", sort_dir="desc") == [
        "PXE-P4", "PXE-P3", "PXE-P1", "PXE-P2"]

    # без tab — вкладка Parts, как и сама страница
    response = client.get("/parts/", query_string={"q": "PXE-P2", "export": "csv"})
    assert response.headers["Content-Disposition"].startswith("attachment; filename=parts_")
    assert [r["Part #"] for r in _csv_rows(response)[1]] == ["PXE-P2"]

    # поиск ничего не нашёл — файл с одной шапкой, не ошибка
    header, none = _csv_rows(_get(client, tab="parts", q="zzzz-no-such-part", export="csv"))
    assert header == PART_HEADER and none == []


def test_parts_export_as_excel(client, listed):
    login(client)
    response = _get(client, tab="parts", q="PXE-P", status="all", export="xlsx")
    sheet = _xlsx_sheet(response)
    assert response.headers["Content-Disposition"].endswith(".xlsx")
    assert sheet.title == "Parts" and sheet.max_row == 5
    assert [c.value for c in sheet[1]] == PART_HEADER

    rows = {row[0].value: row for row in sheet.iter_rows(min_row=2)}
    stock, avg_cost = PART_HEADER.index("In stock"), PART_HEADER.index("Avg cost")
    assert rows["PXE-P1"][stock].value == 5 and rows["PXE-P1"][stock].data_type == "n"
    assert rows["PXE-P2"][stock].value is None                                   # пустая ячейка, а не «Not tracked»
    assert rows["PXE-P1"][avg_cost].value == 12.5 and rows["PXE-P1"][avg_cost].number_format == "#,##0.00"
    # колонку можно суммировать
    assert sum(row[avg_cost].value for row in rows.values()) == pytest.approx(12.5 + 0 + 2.0 + 1.1)


# ───────────────────────── вкладка Parts Orders ─────────────────────────

ORDER_HEADER = ["Order #", "Type", "Return for order #", "WO #", "Vendor Bill", "Vendor", "Items", "Total",
                "Paid", "Balance", "Invoice", "Status", "Date"]


def test_orders_export_has_every_page_of_the_current_search(client, listed):
    login(client)
    shown = {"tab": "orders", "q": "PXE-BILL", "date_preset": "this_month", "orders_per_page": 1, "orders_page": 2}
    assert "Page 2 of 4 · 4 total" in _get(client, **shown).get_data(as_text=True)

    response = _get(client, **shown, export="csv")
    header, rows = _csv_rows(response)
    assert response.headers["Content-Disposition"].startswith("attachment; filename=parts_orders_")
    assert header == ORDER_HEADER
    # давний заказ под фильтр дат не попал
    assert sorted(r["Order #"] for r in rows) == ["881001", "881002", "881003", "881004"]
    by_number = {r["Order #"]: r for r in rows}

    received = by_number["881001"]
    assert (received["Type"], received["Return for order #"], received["WO #"]) == ("Order", "", "4321")
    assert (received["Vendor Bill"], received["Vendor"], received["Items"]) == ("PXE-BILL-881001", VENDOR_ONE, "2")
    assert (received["Total"], received["Paid"], received["Balance"]) == ("57.50", "20.00", "37.50")
    assert (received["Invoice"], received["Status"]) == ("Partially Paid", "Received")
    assert _is_today_label(received["Date"])

    paid = by_number["881002"]
    assert (paid["Total"], paid["Paid"], paid["Balance"], paid["Invoice"], paid["Status"]) == (
        "40.00", "40.00", "0.00", "Paid", "Ordered")
    unconfirmed = by_number["881003"]
    assert (unconfirmed["Total"], unconfirmed["Invoice"], unconfirmed["Status"], unconfirmed["Vendor"]) == (
        "9.99", "Unpaid", "Not confirmed", VENDOR_TWO)
    # возврат — кредит вендора: сумма с минусом, Paid / Balance пустые (на экране «-»)
    returned = by_number["881004"]
    assert (returned["Type"], returned["Return for order #"], returned["Total"]) == ("Return", "881001", "-15.00")
    assert (returned["Paid"], returned["Balance"], returned["Invoice"], returned["Status"]) == (
        "", "", "Credit", "Returned")

    # суммы файла — те же, что в таблице на экране (в файл заказ читается без полных позиций)
    screen = _get(client, tab="orders", q="PXE-BILL", date_preset="this_month", orders_per_page=100)
    screen_html = screen.get_data(as_text=True)
    for money in ("$57.50", "$37.50", "$40.00", "$9.99", "-$15.00"):
        assert money in screen_html, money


def test_orders_export_follows_the_filters(client, listed):
    login(client)

    def numbers(**params):
        rows = _csv_rows(_get(client, tab="orders", export="csv", **params))[1]
        return [r["Order #"] for r in rows]

    everything = _csv_rows(_get(client, tab="orders", q="PXE-BILL", date_preset="all_time", export="csv"))[1]
    assert sorted(r["Order #"] for r in everything) == ["881001", "881002", "881003", "881004", "881005"]
    assert {r["Order #"]: r["Date"] for r in everything}["881005"] == "01/01/2020"

    assert numbers(q="PXE-BILL", date_preset="all_time", paid_status="returns") == ["881004"]
    assert numbers(q="PXE-BILL", date_preset="all_time", paid_status="paid") == ["881002"]
    assert numbers(q="PXE-BILL", date_preset="all_time", paid_status="not_confirmed") == ["881003"]
    assert sorted(numbers(q="PXE-BILL", date_preset="all_time", paid_status="unpaid")) == [
        "881001", "881003", "881005"]
    # поиск по имени вендора; без дат поиск идёт по всему времени — как на экране
    assert sorted(numbers(q=VENDOR_TWO)) == ["881003", "881005"]
    assert numbers(q="PXE-BILL", date_preset="all_time", sort_by="order_number", sort_dir="desc") == [
        "881005", "881004", "881003", "881002", "881001"]
    assert numbers(q="zzzz-no-such-order") == []


def test_orders_export_as_excel(client, listed):
    login(client)
    response = _get(client, tab="orders", q="PXE-BILL", date_preset="all_time", export="xlsx")
    sheet = _xlsx_sheet(response)
    assert sheet.title == "Parts Orders" and sheet.max_row == 6

    rows = {row[0].value: row for row in sheet.iter_rows(min_row=2)}
    total, paid, date = ORDER_HEADER.index("Total"), ORDER_HEADER.index("Paid"), ORDER_HEADER.index("Date")
    assert rows[881001][total].value == 57.5 and rows[881001][total].data_type == "n"
    assert rows[881004][total].value == -15.0 and rows[881004][paid].value is None
    assert rows[881005][date].is_date and rows[881005][date].value.date().isoformat() == "2020-01-01"
    # возврат уменьшает сумму закупок — как в итогах под таблицей
    assert sum(row[total].value for row in rows.values()) == pytest.approx(57.5 + 40.0 + 9.99 - 15.0 + 100.0)


# ───────────────────────── вкладка Parts Orders Payments ─────────────────────────

PAYMENT_HEADER = ["Order #", "Vendor", "Order Status", "Amount", "Method", "Date", "Notes"]


def test_payments_export(client, listed):
    login(client)
    shown = {"tab": "payments", "q": "PXE pay", "date_preset": "this_month", "payments_per_page": 1,
             "payments_page": 2}
    assert "Page 2 of 3 · 3 total" in _get(client, **shown).get_data(as_text=True)

    response = _get(client, **shown, export="csv")
    header, rows = _csv_rows(response)
    assert response.headers["Content-Disposition"].startswith("attachment; filename=parts_order_payments_")
    assert header == PAYMENT_HEADER
    by_note = {r["Notes"]: r for r in rows}
    # удалённый платёж и давний (вне дат) в файл не попали
    assert sorted(by_note) == ["PXE pay one", "PXE pay orphan", "PXE pay two"]

    one = by_note["PXE pay one"]
    assert (one["Order #"], one["Vendor"], one["Order Status"], one["Amount"], one["Method"]) == (
        "881001", VENDOR_ONE, "Received", "20.00", "check")
    assert _is_today_label(one["Date"])
    assert (by_note["PXE pay two"]["Order #"], by_note["PXE pay two"]["Amount"]) == ("881002", "40.00")
    # заказа уже нет: на экране «-», в файле пусто
    assert (by_note["PXE pay orphan"]["Order #"], by_note["PXE pay orphan"]["Vendor"]) == ("", "")

    # фильтры: всё время, поиск по заметке, сортировка по сумме
    _h, everything = _csv_rows(_get(client, tab="payments", q="PXE pay", date_preset="all_time",
                                    sort_by="amount", sort_dir="desc", export="csv"))
    assert [r["Amount"] for r in everything] == ["40.00", "20.00", "5.00", "1.00"]
    assert {r["Notes"]: r["Date"] for r in everything}["PXE pay old"] == "01/01/2020"
    _h, two = _csv_rows(_get(client, tab="payments", q="PXE pay two", export="csv"))
    assert [r["Notes"] for r in two] == ["PXE pay two"]

    sheet = _xlsx_sheet(_get(client, tab="payments", q="PXE pay", date_preset="all_time", export="xlsx"))
    assert sheet.title == "Parts Order Payments" and sheet.max_row == 5
    amounts = [row[PAYMENT_HEADER.index("Amount")] for row in sheet.iter_rows(min_row=2)]
    assert all(cell.data_type == "n" for cell in amounts)
    assert sum(cell.value for cell in amounts) == pytest.approx(66.0)


# ───────────────────────── вкладки Cores и Cores Returns ─────────────────────────


def test_cores_export(client, listed):
    login(client)
    shown = {"tab": "cores", "q": "PXE-CORE", "cores_per_page": 1, "cores_page": 2}
    assert "Page 2 of 2 · 2 total" in _get(client, **shown).get_data(as_text=True)

    response = _get(client, **shown, export="csv")
    header, rows = _csv_rows(response)
    assert response.headers["Content-Disposition"].startswith("attachment; filename=cores_")
    assert header == ["Part #", "Description", "Core Cost", "Quantity", "Updated"]
    # кор с нулевым количеством в списке не показывается — нет его и в файле
    assert [(r["Part #"], r["Description"], r["Core Cost"], r["Quantity"]) for r in rows] == [
        ("PXE-CORE-1", "PXE alternator core", "45.00", "2"), ("PXE-CORE-2", "", "30.00", "1")]
    assert rows[0]["Updated"] == "01/01/2020" and _is_today_label(rows[1]["Updated"])

    _h, one = _csv_rows(_get(client, tab="cores", q="PXE-CORE-2", export="csv"))
    assert [r["Part #"] for r in one] == ["PXE-CORE-2"]
    _h, by_qty = _csv_rows(_get(client, tab="cores", q="PXE-CORE", sort_by="quantity", sort_dir="asc", export="csv"))
    assert [r["Part #"] for r in by_qty] == ["PXE-CORE-2", "PXE-CORE-1"]

    sheet = _xlsx_sheet(_get(client, tab="cores", q="PXE-CORE", export="xlsx"))
    assert sheet.title == "Cores" and sheet.max_row == 3
    assert sheet["C2"].value == 45.0 and sheet["C2"].data_type == "n" and sheet["D2"].value == 2


def test_core_returns_export(client, listed):
    login(client)
    shown = {"tab": "cores_returns", "q": "PXE-CORE", "date_preset": "this_month", "core_returns_per_page": 1,
             "core_returns_page": 2}
    assert "Page 2 of 2 · 2 total" in _get(client, **shown).get_data(as_text=True)

    response = _get(client, **shown, export="csv")
    header, rows = _csv_rows(response)
    assert response.headers["Content-Disposition"].startswith("attachment; filename=core_returns_")
    assert header == ["Part #", "Description", "Qty", "Core Cost", "Credit", "Vendor", "Notes", "Returned"]
    by_part = {r["Part #"]: r for r in rows}
    assert sorted(by_part) == ["PXE-CORE-1", "PXE-CORE-2"]
    one = by_part["PXE-CORE-1"]
    assert (one["Qty"], one["Core Cost"], one["Credit"], one["Vendor"], one["Notes"]) == (
        "1", "45.00", "45.00", VENDOR_ONE, "PXE return one")
    assert _is_today_label(one["Returned"])
    # вендор не указан: на экране «-», в файле пусто
    assert (by_part["PXE-CORE-2"]["Vendor"], by_part["PXE-CORE-2"]["Credit"]) == ("", "60.00")

    _h, everything = _csv_rows(_get(client, tab="cores_returns", q="PXE-CORE", date_preset="all_time",
                                    sort_by="credit_total", sort_dir="desc", export="csv"))
    assert [(r["Credit"], r["Returned"] == "01/01/2020") for r in everything] == [
        ("135.00", True), ("60.00", False), ("45.00", False)]
    _h, old = _csv_rows(_get(client, tab="cores_returns", q="PXE return old", export="csv"))
    assert [r["Qty"] for r in old] == ["3"]

    sheet = _xlsx_sheet(_get(client, tab="cores_returns", q="PXE-CORE", date_preset="all_time", export="xlsx"))
    assert sheet.title == "Core Returns" and sheet.max_row == 4
    credits = [row[4] for row in sheet.iter_rows(min_row=2)]
    assert all(cell.data_type == "n" for cell in credits) and sum(c.value for c in credits) == pytest.approx(240.0)


# ───────────────────────── вкладка Stocktakes ─────────────────────────


def test_stocktakes_export(client, listed):
    login(client)
    # у вкладки нет поиска: в файле все инвентаризации магазина, со всех страниц
    page = _get(client, tab="stocktakes", stocktakes_per_page=1).get_data(as_text=True)
    total = int(re.search(r"Page 1 of (\d+) · (\d+) total", page).group(2))
    assert total >= 3

    response = _get(client, tab="stocktakes", stocktakes_per_page=1, stocktakes_page=2, export="csv")
    header, rows = _csv_rows(response)
    assert response.headers["Content-Disposition"].startswith("attachment; filename=stocktakes_")
    assert header == ["Stocktake #", "Name", "Scope location", "Scope category", "Status", "Counted", "Items",
                      "Shortage", "Overage", "Created"]
    assert len(rows) == total
    mine = {r["Name"]: r for r in rows if r["Name"].startswith("PXE count")}
    assert sorted(mine) == ["PXE count one", "PXE count three", "PXE count two"]      # удалённой нет

    one = mine["PXE count one"]
    assert (one["Stocktake #"], one["Scope location"], one["Scope category"], one["Status"]) == (
        "ST-990001", RACK_A, "PXE Filters", "Completed")
    # «8 / 10» экрана — двумя числами
    assert (one["Counted"], one["Items"], one["Shortage"], one["Overage"], one["Created"]) == (
        "8", "10", "12.50", "3.00", "01/01/2020")
    two = mine["PXE count two"]
    # открытая: посчитано — по строкам на сейчас; суммы появятся при завершении (на экране «-»)
    assert (two["Status"], two["Counted"], two["Items"], two["Shortage"], two["Overage"]) == ("Open", "1", "4", "", "")
    assert (two["Scope location"], two["Scope category"]) == ("", "")
    three = mine["PXE count three"]
    assert (three["Status"], three["Shortage"], three["Overage"]) == ("Cancelled", "", "")

    sheet = _xlsx_sheet(_get(client, tab="stocktakes", export="xlsx"))
    assert sheet.title == "Stocktakes" and sheet.max_row == total + 1
    completed = next(row for row in sheet.iter_rows(min_row=2) if row[1].value == "PXE count one")
    assert completed[7].value == 12.5 and completed[7].data_type == "n" and completed[9].is_date


# ───────────────────────── кнопка и права ─────────────────────────


def test_export_button_is_on_every_tab_and_keeps_the_filters(client, listed):
    login(client)
    shown = {"tab": "orders", "q": "PXE-BILL", "date_preset": "all_time", "paid_status": "unpaid",
             "sort_by": "order_number", "sort_dir": "desc"}
    links = _export_links(_get(client, **shown).get_data(as_text=True))
    # шесть вкладок — шесть меню по два формата; каждое ведёт на свою таблицу
    assert len(links) == 12
    assert sorted(link["params"]["tab"] for link in links) == sorted(TABS * 2)
    assert {link["path"] for link in links} == {"/parts/"}
    assert sorted(link["params"]["export"] for link in links) == ["csv"] * 6 + ["xlsx"] * 6

    # ссылка открытой вкладки несёт её поиск, фильтры и сортировку — и отдаёт ровно этот список
    link = next(l for l in links if l["params"]["tab"] == "orders" and l["params"]["export"] == "csv")
    assert {k: link["params"][k] for k in shown} == shown
    _h, rows = _csv_rows(client.get(link["href"]))
    assert [r["Order #"] for r in rows] == ["881005", "881003", "881001"]

    for tab in TABS:
        page = _get(client, tab=tab)
        assert page.status_code == 200 and page.get_data(as_text=True).count("data-table-export") == 6, tab

    bad = _get(client, tab="parts", export="pdf")
    assert bad.status_code == 400 and bad.get_json()["ok"] is False


def test_export_needs_the_export_permission(client, listed, limited_users):
    login(client, email=NO_EXPORT_EMAIL, password=PASSWORD)
    for tab in TABS:
        page = _get(client, tab=tab)
        text = page.get_data(as_text=True)
        # страница открывается как раньше, кнопки нет
        assert page.status_code == 200, tab
        assert "js-table-export" not in text and "data-table-export" not in text, tab
        for fmt in ("csv", "xlsx"):
            refused = _get(client, tab=tab, q="PXE", export=fmt)
            assert refused.status_code == 403, (tab, fmt)
            assert refused.get_json() == {"ok": False, "error": "forbidden", "required": "import_export.export"}
    # себестоимость на экране у него есть — дело только в праве на экспорт
    assert "Avg cost" in _get(client, tab="parts", q="PXE-P").get_data(as_text=True)


def test_export_hides_costs_without_view_costs(client, listed, limited_users):
    login(client, email=NO_COSTS_EMAIL, password=PASSWORD)
    # на экране колонок себестоимости у него нет…
    assert "Avg cost" not in _get(client, tab="parts", q="PXE-P", status="all").get_data(as_text=True)

    # …и в файлах тоже: ни колонок, ни самих чисел
    response = _get(client, tab="parts", q="PXE-P", status="all", export="csv")
    header, rows = _csv_rows(response)
    assert header == [h for h in PART_HEADER if h not in ("Avg cost", "Last price", "Last price order #")]
    assert [r["Part #"] for r in rows] == ["PXE-P1", "PXE-P2", "PXE-P3", "PXE-P4"]
    assert rows[0]["In stock"] == "5" and rows[0]["Vendor"] == VENDOR_ONE
    raw = response.get_data(as_text=True)
    assert "12.50" not in raw and "13.25" not in raw and "881001" not in raw

    response = _get(client, tab="cores", q="PXE-CORE", export="csv")
    header, rows = _csv_rows(response)
    assert header == ["Part #", "Description", "Quantity", "Updated"]
    assert [r["Quantity"] for r in rows] == ["2", "1"] and "45.00" not in response.get_data(as_text=True)

    response = _get(client, tab="cores_returns", q="PXE-CORE", date_preset="all_time", export="csv")
    header, rows = _csv_rows(response)
    assert header == ["Part #", "Description", "Qty", "Vendor", "Notes", "Returned"]
    assert len(rows) == 3
    raw = response.get_data(as_text=True)
    assert "45.00" not in raw and "135.00" not in raw and "60.00" not in raw

    sheet = _xlsx_sheet(_get(client, tab="parts", q="PXE-P", status="all", export="xlsx"))
    assert "Avg cost" not in [c.value for c in sheet[1]]
    assert 12.5 not in [cell.value for row in sheet.iter_rows(min_row=2) for cell in row]

    # остальные вкладки страница показывает ему как всем — они и выгружаются
    for tab in ("orders", "payments", "stocktakes"):
        assert _get(client, tab=tab, q="PXE", export="csv").status_code == 200, tab


def test_vendor_portal_credentials_never_reach_a_file(client, listed):
    login(client)
    for tab in TABS:
        for query in ({"q": "PXE"}, {"q": VENDOR_ONE}, {}):
            params = {"tab": tab, "status": "all", "date_preset": "all_time", **query}
            raw = _get(client, export="csv", **params).get_data(as_text=True)
            assert PORTAL_LOGIN not in raw and PORTAL_PASSWORD_ENC not in raw, (tab, query)
            assert "portal" not in raw.splitlines()[0].lower(), (tab, query)
