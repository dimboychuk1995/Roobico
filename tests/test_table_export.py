# -*- coding: utf-8 -*-
"""
Экспорт списка в CSV / Excel прямо со страницы списка (app/utils/table_export).

Ядро:
- типы ячеек (деньги — числа, даты — даты в таймзоне магазина, пустое — пусто);
- текст из базы не становится формулой ни в CSV, ни в Excel;
- сбор порциями останавливается на последней странице и на потолке строк;
- строк больше потолка — отказ с просьбой сузить поиск, а не обрезанный файл.

Страница Work Orders (образец подключения списка):
- в файле все страницы текущего поиска, а не открытая; фильтры те же;
- группа In Work стоит первой и не знает фильтра дат — как на экране;
- вкладки Payments и Estimates выгружаются своими роутами;
- без права import_export.export — 403 и кнопки на странице нет.
"""
from __future__ import annotations

import csv
import io
from datetime import date, datetime, timezone

import openpyxl
import pytest
from bson import ObjectId
from pymongo import MongoClient
from werkzeug.security import generate_password_hash

from app.utils import table_export as te
from tests.conftest import SHOP_A_DB, TENANT_A_DB, TEST_MONGO_URI, login

PASSWORD = "password123"
NO_EXPORT_EMAIL = "tx.noexport@test.local"
NO_EXPORT_ROLE = "tx_no_export"
CUSTOMER_NAME = "TX Export Fleet"
PAYMENT_NOTE = "TX export payment"


def _now():
    return datetime.now(timezone.utc)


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


# ───────────────────────── ядро ─────────────────────────


COLUMNS = [
    te.col("WO #", "n", "int"),
    te.col("Customer", "c"),
    te.col("Date", "d", "date"),
    te.col("Total", "t", "money"),
    te.col("Qty", "q", "number"),
    te.col("Active", "a", "bool"),
    te.col("Mechanics", lambda row: row.get("names")),
]


def test_cells_are_typed(app):
    rows = [
        {"n": 8194, "c": "Trucking Empire CO", "d": "12/17/2026", "t": 1665.969, "q": 2.5, "a": True,
         "names": ["Ivan", "Yurii"]},
        {"n": "A-1", "c": None, "d": date(2026, 1, 2), "t": None, "q": None, "a": False, "names": []},
        {"n": None, "c": "x", "d": "not a date", "t": "abc", "q": 0, "a": None, "names": None},
    ]
    with app.test_request_context("/"):
        matrix = te.build_matrix(COLUMNS, rows)

    assert matrix[0] == [8194, "Trucking Empire CO", date(2026, 12, 17), 1665.97, 2.5, "Yes", "Ivan, Yurii"]
    # номер не число — остаётся текстом; пустое — пусто, а не 0 и не None
    assert matrix[1] == ["A-1", "", date(2026, 1, 2), "", "", "No", ""]
    # непонятные дата и сумма не теряются — уходят текстом; 0 — это значение
    assert matrix[2] == ["", "x", "not a date", "abc", 0.0, "", ""]


def test_iso_moment_becomes_the_shop_local_date(app):
    """Дата платежа хранится как полночь магазина в UTC: в файле — дата
    магазина (как на экране), а не дата UTC."""
    with app.test_request_context("/"):
        from app.utils.display_datetime import to_active_shop_datetime

        moment = datetime(2026, 12, 18, 2, 30, tzinfo=timezone.utc)
        expected = to_active_shop_datetime(moment).date()
        [[from_iso, from_dt]] = te.build_matrix(
            [te.col("A", "iso", "date"), te.col("B", "dt", "date")],
            [{"iso": moment.isoformat(), "dt": moment}],
        )
    assert from_iso == from_dt == expected


def test_csv_text_from_the_database_is_not_a_formula(app):
    rows = [
        {"c": '=HYPERLINK("http://x")'}, {"c": "@SUM(1)"}, {"c": "-cmd|x"}, {"c": "+bad"},
        {"c": "+1 (773) 331-2795"}, {"c": "-15"}, {"c": "Plain, with comma"},
    ]
    with app.test_request_context("/"):
        columns = [te.col("Customer", "c")]
        text = te._csv_bytes(columns, te.build_matrix(columns, rows)).getvalue().decode("utf-8-sig")
    values = [line[0] for line in csv.reader(io.StringIO(text))][1:]

    assert values[:4] == ["'=HYPERLINK(\"http://x\")", "'@SUM(1)", "'-cmd|x", "'+bad"]
    # телефон и отрицательное число — не формулы, апостроф им не нужен
    assert values[4:] == ["+1 (773) 331-2795", "-15", "Plain, with comma"]
    assert "\r\n" in text


def test_xlsx_keeps_types_and_text_stays_text(app):
    rows = [
        {"n": 8194, "c": '=HYPERLINK("http://x")', "d": "12/17/2026", "t": 1665.97, "q": 2.5, "a": True,
         "names": ["Ivan"]},
        {"n": 8195, "c": "bad\x07char", "d": None, "t": 0, "q": None, "a": False, "names": None},
    ]
    with app.test_request_context("/"):
        payload = te._xlsx_bytes(COLUMNS, te.build_matrix(COLUMNS, rows), "Work/Orders: [x]")
    sheet = openpyxl.load_workbook(io.BytesIO(payload.getvalue())).active

    assert [c.value for c in sheet[1]] == [c.header for c in COLUMNS]
    assert sheet["A1"].font.bold and sheet.freeze_panes == "A2"
    assert sheet.auto_filter.ref == "A1:G3"
    assert sheet.title == "Work Orders x"              # запрещённые в имени листа символы убраны
    # число, текст (не формула), дата, деньги
    assert sheet["A2"].value == 8194 and sheet["A2"].data_type == "n"
    assert sheet["B2"].value == '=HYPERLINK("http://x")' and sheet["B2"].data_type == "s"
    assert sheet["C2"].value.date() == date(2026, 12, 17) and sheet["C2"].number_format == "mm/dd/yyyy"
    assert sheet["D2"].value == 1665.97 and sheet["D2"].number_format == "#,##0.00"
    assert sheet["B3"].value == "badchar"              # управляющий символ не ломает файл
    assert sheet["C3"].value is None and sheet["E3"].value is None
    assert sheet["D3"].value == 0


def test_collect_pages_reads_every_page_and_stops_at_the_cap(monkeypatch):
    calls = []

    def three_pages(page, per_page):
        calls.append((page, per_page))
        return [f"row{page}"] * per_page, {"has_next": page < 3}

    assert len(te.collect_pages(three_pages, chunk=2)) == 6
    assert calls == [(1, 2), (2, 2), (3, 2)]

    # бесконечный список: чтение обрывается сразу за потолком
    monkeypatch.setattr(te, "MAX_ROWS", 5)
    endless = te.collect_pages(lambda page, per_page: ([0] * per_page, {"has_next": True}), chunk=2)
    assert len(endless) == 6

    # пустая порция (список сократился между запросами) — не вечный цикл
    assert te.collect_pages(lambda page, per_page: ([], {"has_next": True})) == []


def test_export_refuses_a_list_over_the_cap(app, monkeypatch):
    monkeypatch.setattr(te, "MAX_ROWS", 2)
    with app.test_request_context("/"):
        response = te.send("csv", "things", [te.col("N", "n", "int")], [{"n": i} for i in range(3)])
        assert response.status_code == 400
        assert "more than 2 rows" in response.get_json()["error"]

        ok = te.send("csv", "things", [te.col("N", "n", "int")], [{"n": i} for i in range(2)])
        assert ok.status_code == 200
        assert ok.headers["Content-Disposition"].startswith("attachment; filename=things_")


def test_list_pagination_is_normal_without_export(app):
    with app.test_request_context("/?page=3&per_page=500"):
        assert te.requested() is None
        assert te.list_pagination({"page": "3", "per_page": "500"}, default_per_page=20, max_per_page=100) == (3, 100)


# ───────────────────────── страница Work Orders ─────────────────────────


@pytest.fixture(scope="module")
def mongo():
    client = MongoClient(TEST_MONGO_URI, serverSelectionTimeoutMS=3000)
    yield client
    client.close()


@pytest.fixture(scope="module")
def no_export_user(seed, mongo):
    """Видит список WO с ценами, но права «Run data exports» у него нет."""
    mongo[TENANT_A_DB].roles.update_one(
        {"key": NO_EXPORT_ROLE},
        {"$set": {"key": NO_EXPORT_ROLE, "name": "No export", "is_system": False,
                  "permissions": ["customers.view", "work_orders.view", "work_orders.view_costs"]}},
        upsert=True,
    )
    user = {
        "_id": ObjectId(), "email": NO_EXPORT_EMAIL, "password_hash": generate_password_hash(PASSWORD),
        "first_name": "Nora", "last_name": "Noexport", "is_active": True,
        "tenant_id": seed["tenant_a"]["_id"], "shop_ids": [str(seed["shop_a"]["_id"])],
        "role": NO_EXPORT_ROLE, "created_at": _now(),
    }
    mongo["roobico_test_master"].users.insert_one(user)
    return user


def _wo(shop_db, seed, customer, number, total, status="open", **extra):
    doc = {
        "_id": ObjectId(), "shop_id": seed["shop_a"]["_id"], "tenant_id": seed["tenant_a"]["_id"],
        "wo_number": number, "customer_id": customer["_id"], "unit_id": None, "status": status,
        "labors": [], "labors_rev": 1, "is_active": True,
        "totals": {"labor_total": total, "parts_total": 0.0, "sales_tax_total": 0.0, "grand_total": total},
        "work_order_date": _now(), "created_at": _now(), "updated_at": _now(),
    }
    doc.update(extra)
    shop_db.work_orders.insert_one(doc)
    return doc


@pytest.fixture(scope="module")
def listed(seed, mongo):
    """Клиент в своей группе (фильтр groups отделяет его WO от чужих) и набор
    WO: открытые, оплаченный, в работе с давней датой, давний открытый, смета."""
    shop_db = mongo[SHOP_A_DB]
    shop_id, tenant_id = seed["shop_a"]["_id"], seed["tenant_a"]["_id"]
    group = {"_id": ObjectId(), "shop_id": shop_id, "tenant_id": tenant_id, "name": "TX Export",
             "name_key": "tx export", "created_at": _now(), "updated_at": _now()}
    shop_db.customer_groups.insert_one(group)
    customer = {
        "_id": ObjectId(), "shop_id": shop_id, "tenant_id": tenant_id, "company_name": CUSTOMER_NAME,
        "contacts": [], "taxable": False, "group_id": group["_id"], "is_active": True,
        "created_at": _now(), "updated_at": _now(),
    }
    shop_db.customers.insert_one(customer)
    unit = {"_id": ObjectId(), "shop_id": shop_id, "customer_id": customer["_id"], "unit_number": "TX-7",
            "vin": "TXEXPORT000000017", "is_active": True, "created_at": _now()}
    shop_db.units.insert_one(unit)

    old = datetime(2020, 1, 1, 12, tzinfo=timezone.utc)
    mechanic = {"labor_id": "l1", "labor": {"description": "Brakes", "hours": 1,
                                            "assigned_mechanics": [{"user_id": "", "name": "Ivan Tester"}]}}
    wos = {
        "open": _wo(shop_db, seed, customer, 930001, 100.0, unit_id=unit["_id"], mileage=123456),
        "partly_paid": _wo(shop_db, seed, customer, 930002, 250.5,
                           totals={"labor_total": 200.0, "parts_total": 60.5, "sales_tax_total": 5.0,
                                   "discount_total": 15.0, "grand_total": 250.5}),
        "paid": _wo(shop_db, seed, customer, 930003, 80.0, status="paid"),
        "in_work_old": _wo(shop_db, seed, customer, 930004, 40.0, status="in_progress",
                           work_order_date=old, labors=[mechanic]),
        "done": _wo(shop_db, seed, customer, 930005, 60.0, status="in_progress", mechanic_done=True),
        "open_old": _wo(shop_db, seed, customer, 930006, 999.0, work_order_date=old),
        "estimate": _wo(shop_db, seed, customer, 930007, 70.0, status="estimate"),
    }
    payments = [
        {"_id": ObjectId(), "shop_id": shop_id, "work_order_id": wos[key]["_id"], "amount": amount,
         "payment_method": method, "is_active": True, "notes": PAYMENT_NOTE,
         "payment_date": _now(), "created_at": _now()}
        for key, amount, method in (("partly_paid", 50.5, "check"), ("paid", 80.0, "cash"))
    ]
    shop_db.work_order_payments.insert_many(payments)

    yield {"group": group, "customer": customer, "unit": unit, "wos": wos, "filter": f"groups={group['_id']}"}

    wo_ids = [w["_id"] for w in wos.values()]
    shop_db.work_order_payments.delete_many({"work_order_id": {"$in": wo_ids}})
    shop_db.work_orders.delete_many({"_id": {"$in": wo_ids}})
    shop_db.units.delete_one({"_id": unit["_id"]})
    shop_db.customers.delete_one({"_id": customer["_id"]})
    shop_db.customer_groups.delete_one({"_id": group["_id"]})


def test_work_orders_export_has_every_page_of_the_current_search(client, listed):
    login(client)
    # per_page=1 и вторая страница: на экране одна строка, в файле — весь список
    url = f"/work_orders?{listed['filter']}&date_preset=this_month&per_page=1&page=2"
    page = client.get(url).get_data(as_text=True)
    assert "Page 2 of 4 · 4 total" in page

    header, rows = _csv_rows(client.get(url + "&export=csv"))
    assert header == ["WO #", "Date", "Customer", "Unit", "Mileage", "Labor", "Parts", "Tax", "Discount",
                      "Total", "Paid", "Balance", "Status", "Mechanics", "Parts Orders"]
    # In Work — первой строкой и с датой вне фильтра (как на экране); давний
    # открытый WO под фильтр дат не попал; смета — на своей вкладке
    assert [r["WO #"] for r in rows][0] == "930004"
    assert sorted(r["WO #"] for r in rows) == ["930001", "930002", "930003", "930004", "930005"]

    by_number = {r["WO #"]: r for r in rows}
    assert by_number["930004"]["Date"] == "01/01/2020"
    assert by_number["930004"]["Status"] == "In Progress"
    assert by_number["930004"]["Mechanics"] == "Ivan Tester"
    assert by_number["930005"]["Status"] == "Mechanic done"
    assert by_number["930003"]["Status"] == "Paid" and by_number["930003"]["Balance"] == "0.00"
    assert by_number["930001"]["Status"] == "Unpaid"
    assert by_number["930001"]["Customer"] == CUSTOMER_NAME
    assert "TXEXPORT000000017" in by_number["930001"]["Unit"] and by_number["930001"]["Mileage"] == "123456"
    assert by_number["930002"]["Unit"] == ""          # экранная заглушка «-» в файл не идёт
    partly = by_number["930002"]
    assert (partly["Labor"], partly["Parts"], partly["Tax"], partly["Discount"]) == ("200.00", "60.50", "5.00", "15.00")
    assert (partly["Total"], partly["Paid"], partly["Balance"]) == ("250.50", "50.50", "200.00")


def test_work_orders_export_follows_the_filters(client, listed):
    login(client)
    base = f"/work_orders?{listed['filter']}&date_preset=all_time"

    _h, everything = _csv_rows(client.get(base + "&export=csv"))
    assert len(everything) == 6 and "930006" in {r["WO #"] for r in everything}

    _h, paid = _csv_rows(client.get(base + "&paid_status=paid&export=csv"))
    assert [r["WO #"] for r in paid] == ["930003"]

    _h, by_number = _csv_rows(client.get(base + "&sort_by=wo_number&sort_dir=desc&export=csv"))
    # группа In Work сверху, дальше — сортировка списка
    assert [r["WO #"] for r in by_number] == ["930004", "930006", "930005", "930003", "930002", "930001"]

    # поиск ничего не нашёл — пустой файл с одной шапкой, не ошибка
    header, none = _csv_rows(client.get(base + "&q=zzzz-no-such-work-order&export=csv"))
    assert header[0] == "WO #" and none == []


def test_work_orders_export_as_excel(client, listed):
    login(client)
    response = client.get(f"/work_orders?{listed['filter']}&date_preset=all_time&export=xlsx")
    sheet = _xlsx_sheet(response)
    assert response.headers["Content-Disposition"].startswith("attachment; filename=work_orders_")
    assert response.headers["Content-Disposition"].endswith(".xlsx")
    assert sheet.title == "Work Orders" and sheet.max_row == 7

    rows = {row[0].value: row for row in sheet.iter_rows(min_row=2)}
    partly = rows[930002]
    assert partly[9].value == 250.5 and partly[9].data_type == "n"      # Total — число, его можно суммировать
    assert partly[1].is_date                                             # Date — дата, а не текст
    assert rows[930004][1].value.date() == date(2020, 1, 1)
    assert sum(row[9].value for row in rows.values()) == pytest.approx(100.0 + 250.5 + 80.0 + 40.0 + 60.0 + 999.0)


def test_payments_and_estimates_tabs_export(client, listed):
    login(client)
    args = f"{listed['filter']}&date_preset=all_time"

    header, payments = _csv_rows(client.get(f"/work_orders/api/work_orders/all-payments?{args}&payments_per_page=1&export=csv"))
    assert header == ["WO #", "Customer", "Amount", "Method", "Date", "Notes"]
    assert sorted((p["WO #"], p["Amount"], p["Method"]) for p in payments) == [
        ("930002", "50.50", "check"), ("930003", "80.00", "cash")]
    assert {p["Customer"] for p in payments} == {CUSTOMER_NAME} and {p["Notes"] for p in payments} == {PAYMENT_NOTE}

    header, estimates = _csv_rows(client.get(f"/work_orders/api/estimates?{args}&export=csv"))
    assert header[0] == "Estimate #" and "Discount" in header
    assert [(e["Estimate #"], e["Status"], e["Total"]) for e in estimates] == [("930007", "Estimate", "70.00")]

    # без export оба роута по-прежнему отдают JSON списка
    assert client.get(f"/work_orders/api/estimates?{args}").get_json()["ok"] is True
    assert client.get(f"/work_orders/api/work_orders/all-payments?{args}").get_json()["ok"] is True


def test_export_button_and_permission(client, listed, no_export_user):
    login(client)
    url = f"/work_orders?{listed['filter']}&date_preset=all_time&q=TX"
    html = client.get(url).get_data(as_text=True)
    # три вкладки — три меню; ссылки несут текущие фильтры и формат
    assert html.count("data-table-export") == 3
    assert html.count('class="dropdown-item js-table-export"') == 6
    assert f"/work_orders?{listed['filter']}".split("?")[0] in html
    for needle in ("export=xlsx", "export=csv", f"groups={listed['group']['_id']}", "date_preset=all_time", "q=TX",
                   "/work_orders/api/work_orders/all-payments?", "/work_orders/api/estimates?"):
        assert needle in html, needle

    assert client.get(url + "&export=pdf").status_code == 400

    login(client, email=NO_EXPORT_EMAIL, password=PASSWORD)
    plain = client.get(url)
    assert plain.status_code == 200 and "js-table-export" not in plain.get_data(as_text=True)
    for export_url in (url + "&export=csv",
                       f"/work_orders/api/work_orders/all-payments?{listed['filter']}&export=xlsx",
                       f"/work_orders/api/estimates?{listed['filter']}&export=csv"):
        refused = client.get(export_url)
        assert refused.status_code == 403, export_url
        assert refused.get_json() == {"ok": False, "error": "forbidden", "required": "import_export.export"}
