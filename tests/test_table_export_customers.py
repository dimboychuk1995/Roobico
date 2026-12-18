# -*- coding: utf-8 -*-
"""
Экспорт списков раздела Customers в CSV / Excel (ядро — app/utils/table_export,
его тесты — tests/test_table_export.py).

Файл отдаёт тот же роут, что рисует таблицу:
- список клиентов /customers;
- вкладки карточки клиента: Work Orders, Units, Payments, Estimates;
- work orders карточки юнита.

Для каждой таблицы: в файле все страницы текущего поиска, а не открытая;
поиск / фильтры / сортировка те же; суммы — числа, даты — даты; вкладку
выбирает параметр tab. Деньги: без work_orders.view_costs в файле нет ни
колонок сумм, ни вкладок Payments / Estimates — как на странице. Без права
import_export.export — 403 и кнопки на странице нет.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime, timezone

import openpyxl
import pytest
from bson import ObjectId
from pymongo import MongoClient
from werkzeug.security import generate_password_hash

from app.utils import table_export as te
from tests.conftest import SHOP_A_DB, TENANT_A_DB, TEST_MASTER, TEST_MONGO_URI, login

PREFIX = "TXC "  # все клиенты модуля — с этим префиксом; q=TXC находит только их
PASSWORD = "password123"
NO_EXPORT_EMAIL = "txc.noexport@test.local"
NO_EXPORT_ROLE = "txc_no_export"
NO_COSTS_EMAIL = "txc.nocosts@test.local"
NO_COSTS_ROLE = "txc_no_costs"
PAYMENT_NOTE = "TXC export payment"
FORBIDDEN = {"ok": False, "error": "forbidden", "required": "import_export.export"}

CUSTOMER_HEADER = ["Company", "Group", "Contact", "Phone", "Email", "Address", "Active", "Current Balance"]
WO_HEADER = ["WO #", "Status", "Unit", "Grand Total", "Paid", "Remaining", "Date"]
UNIT_HEADER = ["Unit #", "Year", "Make", "Model", "VIN", "Mileage", "Active", "Created"]
PAYMENT_HEADER = ["WO #", "Amount", "Method", "Notes", "Date"]
ESTIMATE_HEADER = ["Estimate #", "Status", "Unit", "Total", "Date"]
UNIT_WO_HEADER = ["WO #", "Status", "Grand Total", "Paid", "Remaining", "Date"]


def _now():
    return datetime.now(timezone.utc)


def _csv_rows(response):
    """Строки CSV-ответа как словари по заголовкам."""
    assert response.status_code == 200, response.get_data(as_text=True)[:300]
    assert response.mimetype == "text/csv"
    assert "attachment" in response.headers["Content-Disposition"]
    raw = response.get_data()
    assert raw.startswith(b"\xef\xbb\xbf")
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig")))
    header = next(reader)
    return header, [dict(zip(header, line)) for line in reader]


def _xlsx_sheet(response):
    assert response.status_code == 200, response.get_data(as_text=True)[:300]
    assert response.mimetype == te.XLSX_MIME
    return openpyxl.load_workbook(io.BytesIO(response.get_data())).active


def _file_name(response) -> str:
    return response.headers["Content-Disposition"].split("filename=")[1].strip('"')


@pytest.fixture(scope="module")
def mongo():
    client = MongoClient(TEST_MONGO_URI, serverSelectionTimeoutMS=3000)
    yield client
    client.close()


def _user(mongo, seed, email, role, permissions):
    mongo[TENANT_A_DB].roles.update_one(
        {"key": role},
        {"$set": {"key": role, "name": role, "is_system": False, "permissions": permissions}},
        upsert=True,
    )
    user = {
        "_id": ObjectId(), "email": email, "password_hash": generate_password_hash(PASSWORD),
        "first_name": "Txc", "last_name": "Tester", "is_active": True,
        "tenant_id": seed["tenant_a"]["_id"], "shop_ids": [str(seed["shop_a"]["_id"])],
        "role": role, "created_at": _now(),
    }
    mongo[TEST_MASTER].users.insert_one(user)
    return user


@pytest.fixture(scope="module")
def no_export_user(seed, mongo):
    """Видит клиентов и деньги, но права «Run data exports» у него нет."""
    user = _user(mongo, seed, NO_EXPORT_EMAIL, NO_EXPORT_ROLE,
                 ["customers.view", "work_orders.view", "work_orders.view_costs"])
    yield user
    mongo[TEST_MASTER].users.delete_one({"_id": user["_id"]})
    mongo[TENANT_A_DB].roles.delete_one({"key": NO_EXPORT_ROLE})


@pytest.fixture(scope="module")
def no_costs_user(seed, mongo):
    """Выгружает списки, но денег не видит (нет work_orders.view_costs)."""
    user = _user(mongo, seed, NO_COSTS_EMAIL, NO_COSTS_ROLE, ["customers.view", "import_export.export"])
    yield user
    mongo[TEST_MASTER].users.delete_one({"_id": user["_id"]})
    mongo[TENANT_A_DB].roles.delete_one({"key": NO_COSTS_ROLE})


def _customer(shop_db, seed, name, **extra):
    doc = {
        "_id": ObjectId(), "shop_id": seed["shop_a"]["_id"], "tenant_id": seed["tenant_a"]["_id"],
        "company_name": PREFIX + name, "contacts": [], "address": "1 Export Way, Springfield",
        "taxable": False, "default_labor_rate": seed["labor_rate"]["_id"], "is_active": True,
        "created_at": _now(), "updated_at": _now(),
    }
    doc.update(extra)
    shop_db.customers.insert_one(doc)
    return doc


def _unit(shop_db, seed, customer, number, **extra):
    doc = {
        "_id": ObjectId(), "shop_id": seed["shop_a"]["_id"], "tenant_id": seed["tenant_a"]["_id"],
        "customer_id": customer["_id"], "unit_number": number, "is_active": True,
        "created_at": _now(), "updated_at": _now(),
    }
    doc.update(extra)
    shop_db.units.insert_one(doc)
    return doc


def _wo(shop_db, seed, customer, number, total, status="open", unit=None, **extra):
    doc = {
        "_id": ObjectId(), "shop_id": seed["shop_a"]["_id"], "tenant_id": seed["tenant_a"]["_id"],
        "wo_number": number, "customer_id": customer["_id"], "unit_id": unit["_id"] if unit else None,
        "status": status, "labors": [], "labors_rev": 1, "is_active": True,
        "totals": {"labor_total": total, "parts_total": 0.0, "sales_tax_total": 0.0, "grand_total": total},
        "work_order_date": _now(), "created_at": _now(), "updated_at": _now(),
    }
    doc.update(extra)
    shop_db.work_orders.insert_one(doc)
    return doc


@pytest.fixture(scope="module")
def listed(seed, mongo):
    """Три клиента (флит с контактами, клиент со старыми полями контакта,
    неактивный); у флита — три юнита, пять WO (открытые, оплаченный, в работе
    с давней датой, смета) и два платежа."""
    shop_db = mongo[SHOP_A_DB]
    shop_id = seed["shop_a"]["_id"]

    fleet = _customer(shop_db, seed, "Fleet One", contacts=[
        {"first_name": "Fiona", "last_name": "Fleet", "phone": "+1 (773) 555-0101",
         "email": "fiona@txc.test", "is_main": True},
        {"first_name": "Second", "last_name": "Contact", "phone": "555-0199", "email": "", "is_main": False},
    ])
    # контакт в старых полях документа — на экране и в файле он тот же
    walkin = _customer(shop_db, seed, "Walk-in Two", first_name="Wally", last_name="Walker",
                       phone="555-0102", email="Wally@TXC.test", address="2 Export Way, Springfield")
    closed = _customer(shop_db, seed, "Closed Three", is_active=False)

    truck = _unit(shop_db, seed, fleet, "TXC-7", year=2020, make="Volvo", model="VNL",
                  vin="TXCEXPORT00000017", mileage=123456, type="Truck")
    trailer = _unit(shop_db, seed, fleet, "TXC-8", vin="TXCEXPORT00000028")
    retired = _unit(shop_db, seed, fleet, "TXC-9", is_active=False)

    old = datetime(2020, 1, 1, 12, tzinfo=timezone.utc)
    wos = {
        "open": _wo(shop_db, seed, fleet, 940001, 100.0, unit=truck),
        "partly_paid": _wo(shop_db, seed, fleet, 940002, 250.5, unit=truck),
        "paid": _wo(shop_db, seed, fleet, 940003, 80.0, status="paid", unit=trailer),
        "in_work_old": _wo(shop_db, seed, fleet, 940004, 40.0, status="in_progress", work_order_date=old),
        "estimate": _wo(shop_db, seed, fleet, 940005, 70.0, status="estimate", unit=truck),
    }
    payments = [
        {"_id": ObjectId(), "shop_id": shop_id, "work_order_id": wos[key]["_id"], "amount": amount,
         "payment_method": method, "is_active": True, "notes": PAYMENT_NOTE,
         "payment_date": _now(), "created_at": _now()}
        for key, amount, method in (("partly_paid", 50.5, "check"), ("paid", 80.0, "credit_card"))
    ]
    shop_db.work_order_payments.insert_many(payments)

    customers = [fleet, walkin, closed]
    yield {
        "fleet": fleet, "walkin": walkin, "closed": closed,
        "truck": truck, "trailer": trailer, "retired": retired, "wos": wos,
        "customer_url": f"/customers/{fleet['_id']}",
        "unit_url": f"/customers/{fleet['_id']}/units/{truck['_id']}",
    }

    wo_ids = [w["_id"] for w in wos.values()]
    customer_ids = [c["_id"] for c in customers]
    shop_db.work_order_payments.delete_many({"work_order_id": {"$in": wo_ids}})
    shop_db.work_orders.delete_many({"_id": {"$in": wo_ids}})
    shop_db.units.delete_many({"customer_id": {"$in": customer_ids}})
    shop_db.customers.delete_many({"_id": {"$in": customer_ids}})


# ───────────────────────── список клиентов ─────────────────────────


def test_customers_export_has_every_page_of_the_current_search(client, listed):
    login(client)
    # per_page=1 и вторая страница: на экране один клиент, в файле — все найденные
    url = "/customers?q=TXC&status=all&per_page=1&page=2"
    assert "Page 2 of 3 · 3 total" in client.get(url).get_data(as_text=True)

    header, rows = _csv_rows(client.get(url + "&export=csv"))
    assert header == CUSTOMER_HEADER
    # порядок экрана: активные по названию, неактивные в конце
    assert [r["Company"] for r in rows] == ["TXC Fleet One", "TXC Walk-in Two", "TXC Closed Three"]

    fleet, walkin, closed = rows
    # основной контакт — отдельными колонками; «+» телефона — не формула
    assert (fleet["Contact"], fleet["Phone"], fleet["Email"]) == ("Fiona Fleet", "+1 (773) 555-0101", "fiona@txc.test")
    assert fleet["Address"] == "1 Export Way, Springfield" and fleet["Active"] == "Yes"
    # баланс = неоплаченные остатки WO: 100 + (250.50 − 50.50) + 40 + 70; оплаченный — 0
    assert fleet["Current Balance"] == "410.00"
    assert (walkin["Contact"], walkin["Phone"], walkin["Email"]) == ("Wally Walker", "555-0102", "wally@txc.test")
    assert walkin["Current Balance"] == "0.00" and walkin["Group"] == ""
    assert (closed["Active"], closed["Contact"], closed["Phone"]) == ("No", "", "")   # «-» с экрана в файл не идёт


def test_customers_export_follows_search_status_and_sort(client, listed):
    login(client)

    # статус по умолчанию — только активные
    _h, active = _csv_rows(client.get("/customers?q=TXC&export=csv"))
    assert [r["Company"] for r in active] == ["TXC Fleet One", "TXC Walk-in Two"]

    _h, inactive = _csv_rows(client.get("/customers?q=TXC&status=inactive&export=csv"))
    assert [r["Company"] for r in inactive] == ["TXC Closed Three"]

    # поиск по полю контакта сужает файл так же, как экран
    _h, found = _csv_rows(client.get("/customers?q=fiona@txc&status=all&export=csv"))
    assert [r["Company"] for r in found] == ["TXC Fleet One"]

    _h, desc = _csv_rows(client.get("/customers?q=TXC&status=all&sort_by=company_name&sort_dir=desc&export=csv"))
    assert [r["Company"] for r in desc] == ["TXC Walk-in Two", "TXC Fleet One", "TXC Closed Three"]

    # ничего не нашлось — файл из одной шапки, не ошибка
    header, none = _csv_rows(client.get("/customers?q=txc-no-such-customer&export=csv"))
    assert header == CUSTOMER_HEADER and none == []

    assert client.get("/customers?q=TXC&export=pdf").status_code == 400


def test_customers_export_as_excel(client, listed):
    login(client)
    response = client.get("/customers?q=TXC&status=all&per_page=1&export=xlsx")
    sheet = _xlsx_sheet(response)
    assert _file_name(response).startswith("customers_") and _file_name(response).endswith(".xlsx")
    assert sheet.title == "Customers" and sheet.max_row == 4
    assert [c.value for c in sheet[1]] == CUSTOMER_HEADER

    rows = {row[0].value: row for row in sheet.iter_rows(min_row=2)}
    balance = rows["TXC Fleet One"][7]
    assert balance.value == 410.0 and balance.data_type == "n" and balance.number_format == "#,##0.00"
    assert rows["TXC Closed Three"][7].value == 0 and rows["TXC Closed Three"][2].value is None


def test_customers_export_group_column_and_filter(client, listed, seed, mongo):
    """Группа создаётся и убирается внутри теста: другие модули чистят
    customer_groups целиком."""
    shop_db = mongo[SHOP_A_DB]
    group = {"_id": ObjectId(), "shop_id": seed["shop_a"]["_id"], "tenant_id": seed["tenant_a"]["_id"],
             "name": "TXC Export Group", "name_key": "txc export group", "created_at": _now(), "updated_at": _now()}
    shop_db.customer_groups.insert_one(group)
    shop_db.customers.update_one({"_id": listed["fleet"]["_id"]}, {"$set": {"group_id": group["_id"]}})
    try:
        login(client)
        base = f"/customers?q=TXC&status=all&groups={group['_id']}"

        _h, only = _csv_rows(client.get(base + "&export=csv"))
        assert [(r["Company"], r["Group"]) for r in only] == [("TXC Fleet One", "TXC Export Group")]

        _h, rest = _csv_rows(client.get(base + "&groups_mode=exclude&export=csv"))
        assert [(r["Company"], r["Group"]) for r in rest] == [("TXC Walk-in Two", ""), ("TXC Closed Three", "")]

        # ссылка кнопки несёт фильтр групп — файл совпадёт с экраном
        html = client.get(base + "&groups_mode=exclude").get_data(as_text=True)
        assert f"groups={group['_id']}" in html.split("data-table-export")[1].split("</ul>")[0]
    finally:
        shop_db.customers.update_one({"_id": listed["fleet"]["_id"]}, {"$unset": {"group_id": ""}})
        shop_db.customer_groups.delete_one({"_id": group["_id"]})


# ───────────────────────── карточка клиента ─────────────────────────


def test_customer_work_orders_tab_export(client, listed):
    login(client)
    url = listed["customer_url"] + "?tab=work_orders&date_preset=all_time&per_page=1"
    assert "Page 1 of 5 · 5 total" in client.get(url).get_data(as_text=True)

    header, rows = _csv_rows(client.get(url + "&sort_by=wo_number&export=csv"))
    assert header == WO_HEADER
    assert [r["WO #"] for r in rows] == ["940001", "940002", "940003", "940004", "940005"]

    by_number = {r["WO #"]: r for r in rows}
    partly = by_number["940002"]
    assert (partly["Grand Total"], partly["Paid"], partly["Remaining"]) == ("250.50", "50.50", "200.00")
    paid = by_number["940003"]
    assert (paid["Status"], paid["Paid"], paid["Remaining"]) == ("Paid", "80.00", "0.00")
    assert by_number["940001"]["Status"] == "Open" and by_number["940005"]["Status"] == "Estimate"
    assert "TXCEXPORT00000017" in by_number["940001"]["Unit"] and "TXC-8" in paid["Unit"]
    in_work = by_number["940004"]
    assert (in_work["Status"], in_work["Unit"], in_work["Date"]) == ("In Progress", "", "01/01/2020")

    base = listed["customer_url"] + "?tab=work_orders"
    # фильтр дат по умолчанию (этот месяц) действует и на файл: давний WO не попал
    _h, this_month = _csv_rows(client.get(base + "&sort_by=wo_number&sort_dir=desc&export=csv"))
    assert [r["WO #"] for r in this_month] == ["940005", "940003", "940002", "940001"]

    _h, only_paid = _csv_rows(client.get(base + "&date_preset=all_time&paid_status=paid&export=csv"))
    assert [r["WO #"] for r in only_paid] == ["940003"]

    _h, found = _csv_rows(client.get(base + "&q=940002&export=csv"))
    assert [r["WO #"] for r in found] == ["940002"]

    # без параметра tab страница открывает Work Orders — и файл тот же
    header, default_tab = _csv_rows(client.get(listed["customer_url"] + "?date_preset=all_time&export=csv"))
    assert header == WO_HEADER and len(default_tab) == 5


def test_customer_work_orders_tab_as_excel(client, listed):
    login(client)
    response = client.get(listed["customer_url"] + "?tab=work_orders&date_preset=all_time&per_page=1&export=xlsx")
    sheet = _xlsx_sheet(response)
    assert _file_name(response).startswith("txc_fleet_one_work_orders_")
    assert sheet.title == "Work Orders" and sheet.max_row == 6

    rows = {row[0].value: row for row in sheet.iter_rows(min_row=2)}
    total = rows[940002][3]
    assert total.value == 250.5 and total.data_type == "n" and total.number_format == "#,##0.00"
    assert rows[940004][6].is_date and rows[940004][6].value.date() == date(2020, 1, 1)
    assert sum(row[5].value for row in rows.values()) == pytest.approx(100.0 + 200.0 + 0.0 + 40.0 + 70.0)


def test_customer_units_tab_export(client, listed):
    login(client)
    url = listed["customer_url"] + "?tab=units&per_page=1"
    assert "Page 1 of 2 · 2 total" in client.get(url).get_data(as_text=True)

    response = client.get(url + "&sort_by=unit_number&export=csv")
    header, rows = _csv_rows(response)
    assert header == UNIT_HEADER and _file_name(response).startswith("txc_fleet_one_units_")
    # статус по умолчанию — активные юниты
    assert [r["Unit #"] for r in rows] == ["TXC-7", "TXC-8"]
    truck, trailer = rows
    # год / марка / модель / VIN — отдельными колонками, а не одной подписью
    assert (truck["Year"], truck["Make"], truck["Model"], truck["VIN"]) == ("2020", "Volvo", "VNL", "TXCEXPORT00000017")
    assert truck["Mileage"] == "123456" and truck["Active"] == "Yes"
    assert re.fullmatch(r"\d{2}/\d{2}/\d{4}", truck["Created"])
    assert (trailer["Year"], trailer["Make"], trailer["Mileage"]) == ("", "", "")

    base = listed["customer_url"] + "?tab=units"
    _h, everything = _csv_rows(client.get(base + "&status=all&sort_by=unit_number&export=csv"))
    assert [(r["Unit #"], r["Active"]) for r in everything] == [("TXC-7", "Yes"), ("TXC-8", "Yes"), ("TXC-9", "No")]

    _h, found = _csv_rows(client.get(base + "&q=TXCEXPORT00000028&export=csv"))
    assert [r["Unit #"] for r in found] == ["TXC-8"]

    sheet = _xlsx_sheet(client.get(base + "&status=all&export=xlsx"))
    cells = {row[0].value: row for row in sheet.iter_rows(min_row=2)}
    assert sheet.title == "Units" and sheet.max_row == 4
    assert cells["TXC-7"][1].value == 2020 and cells["TXC-7"][5].value == 123456
    assert cells["TXC-7"][7].is_date and cells["TXC-8"][1].value is None


def test_customer_payments_and_estimates_tabs_export(client, listed):
    login(client)

    url = listed["customer_url"] + "?tab=payments&date_preset=all_time&per_page=1"
    assert "Page 1 of 2 · 2 total" in client.get(url).get_data(as_text=True)
    response = client.get(url + "&sort_by=amount&export=csv")
    header, payments = _csv_rows(response)
    assert header == PAYMENT_HEADER and _file_name(response).startswith("txc_fleet_one_payments_")
    assert [(p["WO #"], p["Amount"], p["Method"], p["Notes"]) for p in payments] == [
        ("940002", "50.50", "check", PAYMENT_NOTE), ("940003", "80.00", "credit card", PAYMENT_NOTE)]
    assert all(p["Date"] for p in payments)

    _h, checks = _csv_rows(client.get(listed["customer_url"] + "?tab=payments&q=check&export=csv"))
    assert [p["WO #"] for p in checks] == ["940002"]

    sheet = _xlsx_sheet(client.get(url + "&export=xlsx"))
    amounts = [row[1] for row in sheet.iter_rows(min_row=2)]
    assert sheet.title == "Payments" and sorted(a.value for a in amounts) == [50.5, 80.0]
    assert all(a.data_type == "n" for a in amounts)

    response = client.get(listed["customer_url"] + "?tab=estimates&date_preset=all_time&per_page=1&export=csv")
    header, estimates = _csv_rows(response)
    assert header == ESTIMATE_HEADER and _file_name(response).startswith("txc_fleet_one_estimates_")
    assert [(e["Estimate #"], e["Status"], e["Total"]) for e in estimates] == [("940005", "Estimate", "70.00")]
    assert "TXCEXPORT00000017" in estimates[0]["Unit"]

    # у вкладки Details таблицы нет — понятный отказ, а не страница вместо файла
    refused = client.get(listed["customer_url"] + "?tab=details&export=csv")
    assert refused.status_code == 400 and refused.get_json()["ok"] is False


# ───────────────────────── карточка юнита ─────────────────────────


def test_unit_work_orders_export(client, listed):
    login(client)
    url = listed["unit_url"] + "?per_page=1"
    # фильтр дат карточки юнита по умолчанию — всё время
    assert "Page 1 of 3 · 3 total" in client.get(url).get_data(as_text=True)

    response = client.get(url + "&sort_by=wo_number&export=csv")
    header, rows = _csv_rows(response)
    assert header == UNIT_WO_HEADER and _file_name(response).startswith("unit_txc_7_work_orders_")
    # только WO этого юнита: оплаченный WO другого юнита и WO без юнита не попали
    assert [(r["WO #"], r["Status"]) for r in rows] == [("940001", "Open"), ("940002", "Open"), ("940005", "Estimate")]
    assert (rows[1]["Grand Total"], rows[1]["Paid"], rows[1]["Remaining"]) == ("250.50", "50.50", "200.00")

    _h, found = _csv_rows(client.get(listed["unit_url"] + "?q=940005&export=csv"))
    assert [r["WO #"] for r in found] == ["940005"]

    sheet = _xlsx_sheet(client.get(url + "&export=xlsx"))
    cells = {row[0].value: row for row in sheet.iter_rows(min_row=2)}
    assert sheet.title == "Work Orders" and sorted(cells) == [940001, 940002, 940005]
    assert cells[940002][2].value == 250.5 and cells[940002][2].data_type == "n" and cells[940002][5].is_date

    refused = client.get(listed["unit_url"] + "?tab=details&export=csv")
    assert refused.status_code == 400 and refused.get_json()["ok"] is False


# ───────────────────────── права ─────────────────────────


def test_money_columns_and_tabs_follow_view_costs(client, listed, no_costs_user):
    """Без work_orders.view_costs страница не показывает суммы и вкладки
    Payments / Estimates — и файл их не отдаёт."""
    login(client, email=NO_COSTS_EMAIL, password=PASSWORD)

    header, customers = _csv_rows(client.get("/customers?q=TXC&status=all&export=csv"))
    assert header == CUSTOMER_HEADER[:-1] and len(customers) == 3      # без Current Balance

    no_money_header = ["WO #", "Status", "Unit", "Date"]
    wo_url = listed["customer_url"] + "?date_preset=all_time&sort_by=wo_number"
    response = client.get(wo_url + "&tab=work_orders&export=csv")
    header, rows = _csv_rows(response)
    assert header == no_money_header and len(rows) == 5
    # статус paid такому пользователю не показывают — как на странице
    assert [r["Status"] for r in rows] == ["Open", "Open", "Completed", "In Progress", "Estimate"]
    body = response.get_data(as_text=True)
    assert "250.50" not in body and "80.00" not in body

    # закрытые вкладки страница заменяет на Work Orders — файл тот же, без сумм
    for tab in ("payments", "estimates"):
        page = client.get(f"{wo_url}&tab={tab}").get_data(as_text=True)
        assert "Search work orders by any field" in page and PAYMENT_NOTE not in page
        response = client.get(f"{wo_url}&tab={tab}&export=csv")
        header, rows = _csv_rows(response)
        assert header == no_money_header and len(rows) == 5, tab
        assert PAYMENT_NOTE not in response.get_data(as_text=True)
        assert _file_name(response).startswith("txc_fleet_one_work_orders_")

    header, rows = _csv_rows(client.get(listed["unit_url"] + "?sort_by=wo_number&export=csv"))
    assert header == ["WO #", "Status", "Date"] and [r["WO #"] for r in rows] == ["940001", "940002", "940005"]

    sheet = _xlsx_sheet(client.get(wo_url + "&tab=work_orders&export=xlsx"))
    assert [c.value for c in sheet[1]] == no_money_header


def test_export_buttons_and_permission(client, listed, no_export_user):
    login(client)

    def menus(url):
        """Ссылки меню Export на странице (href'ы без HTML-экранирования)."""
        html = client.get(url).get_data(as_text=True)
        assert html.count("data-table-export") == html.count('data-export-format="csv"')
        return [chunk.split('href="')[1].split('"')[0].replace("&amp;", "&")
                for chunk in html.split('class="dropdown-item js-table-export"')[1:]]

    links = menus("/customers?q=TXC&status=all&sort_by=company_name")
    assert len(links) == 2 and all(link.startswith("/customers?") for link in links)
    for needle in ("q=TXC", "status=all", "sort_by=company_name"):
        assert all(needle in link for link in links), needle
    assert [link.split("export=")[1].split("&")[0] for link in links] == ["xlsx", "csv"]

    # у каждой вкладки карточки — своё меню, ссылка ведёт на её таблицу
    for tab in ("work_orders", "units", "payments", "estimates"):
        links = menus(f"{listed['customer_url']}?tab={tab}&q=9")
        assert len(links) == 2, tab
        assert all(link.startswith(listed["customer_url"] + "?") and f"tab={tab}" in link and "q=9" in link
                   for link in links), tab
        # ссылка из меню отдаёт файл именно этой вкладки
        header, _rows = _csv_rows(client.get(links[1]))
        assert header == {"work_orders": WO_HEADER, "units": UNIT_HEADER,
                          "payments": PAYMENT_HEADER, "estimates": ESTIMATE_HEADER}[tab]
    # адрес без tab — страница на Work Orders, и ссылка это закрепляет
    assert all("tab=work_orders" in link for link in menus(listed["customer_url"]))
    assert menus(listed["customer_url"] + "?tab=details") == []

    links = menus(listed["unit_url"])
    assert len(links) == 2 and all(link.startswith(listed["unit_url"] + "?") and "tab=work_orders" in link
                                   for link in links)
    assert menus(listed["unit_url"] + "?tab=details") == []

    login(client, email=NO_EXPORT_EMAIL, password=PASSWORD)
    pages = ["/customers?q=TXC", listed["unit_url"]] + [
        f"{listed['customer_url']}?tab={tab}" for tab in ("work_orders", "units", "payments", "estimates")]
    for url in pages:
        plain = client.get(url)
        assert plain.status_code == 200 and "js-table-export" not in plain.get_data(as_text=True), url
        for fmt in ("csv", "xlsx"):
            refused = client.get(f"{url}{'&' if '?' in url else '?'}export={fmt}")
            assert refused.status_code == 403, url
            assert refused.get_json() == FORBIDDEN, url
