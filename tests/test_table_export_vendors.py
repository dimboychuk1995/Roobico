# -*- coding: utf-8 -*-
"""
Экспорт списков раздела Vendors в CSV / Excel:
- список вендоров — все страницы текущего поиска и фильтра статуса;
- Balance — только тому, кто видит парт-ордера (как колонка на странице);
- логины и пароли порталов в файл не попадают, вид «Portal logins» не
  экспортируется вовсе;
- окно заказов вендора — все страницы за выбранные даты;
- без права import_export.export — отказ и нет кнопки.
"""
from __future__ import annotations

import csv
import io
from datetime import datetime, timezone

import openpyxl
import pytest
from bson import ObjectId
from pymongo import MongoClient
from werkzeug.security import generate_password_hash

from app.utils import table_export as te
from tests.conftest import SHOP_A_DB, TENANT_A_DB, TEST_MONGO_URI, login

PREFIX = "TXV "
PASSWORD = "password123"
# видит вендоров и экспортирует, но парт-ордера (а значит и Balance) — нет
NO_ORDERS_EMAIL = "txv.noorders@test.local"
NO_ORDERS_ROLE = "txv_no_orders"
# видит всё, кроме права на экспорт
NO_EXPORT_EMAIL = "txv.noexport@test.local"
NO_EXPORT_ROLE = "txv_no_export"
PORTAL_LOGIN = "txv-secret-portal-login"


def _now():
    return datetime.now(timezone.utc)


def _csv_rows(response):
    assert response.status_code == 200, response.get_data(as_text=True)[:300]
    assert response.mimetype == "text/csv"
    reader = csv.reader(io.StringIO(response.get_data().decode("utf-8-sig")))
    header = next(reader)
    return header, [dict(zip(header, line)) for line in reader]


@pytest.fixture(scope="module")
def mongo():
    client = MongoClient(TEST_MONGO_URI, serverSelectionTimeoutMS=3000)
    yield client
    client.close()


def _user(seed, mongo, email, role, permissions):
    mongo[TENANT_A_DB].roles.update_one(
        {"key": role},
        {"$set": {"key": role, "name": role, "is_system": False, "permissions": permissions}},
        upsert=True,
    )
    mongo["roobico_test_master"].users.insert_one({
        "_id": ObjectId(), "email": email, "password_hash": generate_password_hash(PASSWORD),
        "first_name": "Test", "last_name": role, "is_active": True,
        "tenant_id": seed["tenant_a"]["_id"], "shop_ids": [str(seed["shop_a"]["_id"])],
        "role": role, "created_at": _now(),
    })


@pytest.fixture(scope="module")
def users(seed, mongo):
    _user(seed, mongo, NO_ORDERS_EMAIL, NO_ORDERS_ROLE, ["vendors.view", "import_export.export"])
    _user(seed, mongo, NO_EXPORT_EMAIL, NO_EXPORT_ROLE, ["vendors.view", "parts_orders.view"])


@pytest.fixture(scope="module")
def vendors(seed, mongo):
    shop_db = mongo[SHOP_A_DB]
    shop_id, tenant_id = seed["shop_a"]["_id"], seed["tenant_a"]["_id"]

    def vendor(name, **extra):
        doc = {"_id": ObjectId(), "shop_id": shop_id, "tenant_id": tenant_id, "name": PREFIX + name,
               "contacts": [], "is_active": True, "created_at": _now(), "updated_at": _now()}
        doc.update(extra)
        shop_db.vendors.insert_one(doc)
        return doc

    alpha = vendor(
        "Alpha Parts", address="1 Alpha Way", website="https://alpha.example.com", notes="Net 30",
        contacts=[{"first_name": "Ann", "last_name": "Alpha", "phone": "+1 (773) 555-0101",
                   "email": "ann@alpha.example.com", "is_main": True}],
        portal_login=PORTAL_LOGIN, portal_password_enc="gAAAA-not-a-real-token",
    )
    bravo = vendor("Bravo Supply")
    gone = vendor("Charlie Closed", is_active=False)

    def order(vendor_doc, number, amount, remaining, created_at=None, **extra):
        doc = {
            "_id": ObjectId(), "shop_id": shop_id, "tenant_id": tenant_id, "vendor_id": vendor_doc["_id"],
            "order_number": number, "status": "ordered", "is_active": True,
            "items": [{"part_number": "TXV-1", "quantity": 2, "price": amount / 2}],
            "non_inventory_amounts": [], "remaining_balance": remaining,
            "created_at": created_at or _now(), "updated_at": _now(),
        }
        doc.update(extra)
        shop_db.parts_orders.insert_one(doc)
        return doc

    old = datetime(2020, 3, 5, 12, tzinfo=timezone.utc)
    orders = [
        order(alpha, 940001, 100.0, 100.0),
        order(alpha, 940002, 250.0, 40.5, status="received"),
        order(alpha, 940003, 80.0, 80.0, created_at=old),
        # заказ из почты до подтверждения — ещё не долг
        order(alpha, 940004, 999.0, 999.0, needs_confirmation=True),
        order(bravo, 940005, 60.0, 0.0),
    ]

    yield {"alpha": alpha, "bravo": bravo, "gone": gone}

    shop_db.parts_orders.delete_many({"_id": {"$in": [o["_id"] for o in orders]}})
    shop_db.vendors.delete_many({"_id": {"$in": [alpha["_id"], bravo["_id"], gone["_id"]]}})


def test_vendors_export_has_every_page_and_follows_the_filters(client, vendors):
    login(client)
    # одна строка на странице — в файле все активные вендоры поиска
    url = "/vendors/?q=TXV&per_page=1"
    assert "Page 1 of 2 · 2 total" in client.get(url).get_data(as_text=True)

    header, rows = _csv_rows(client.get(url + "&export=csv"))
    assert header == ["Name", "Phone", "Email", "Website", "Primary Contact", "Address", "Notes", "Balance", "Status"]
    assert [r["Name"] for r in rows] == [PREFIX + "Alpha Parts", PREFIX + "Bravo Supply"]

    alpha = rows[0]
    assert alpha["Phone"] == "+1 (773) 555-0101"      # телефон — не формула, апостроф не нужен
    assert alpha["Email"] == "ann@alpha.example.com" and alpha["Primary Contact"] == "Ann Alpha"
    assert alpha["Website"] == "https://alpha.example.com" and alpha["Address"] == "1 Alpha Way"
    assert alpha["Notes"] == "Net 30" and alpha["Status"] == "Active"
    # долг = остатки подтверждённых заказов: 100 + 40.5 + 80; заказ из почты не считается
    assert alpha["Balance"] == "220.50" and rows[1]["Balance"] == "0.00"

    _h, inactive = _csv_rows(client.get("/vendors/?q=TXV&status=inactive&export=csv"))
    assert [(r["Name"], r["Status"]) for r in inactive] == [(PREFIX + "Charlie Closed", "Inactive")]
    _h, everyone = _csv_rows(client.get("/vendors/?q=TXV&status=all&export=csv"))
    assert len(everyone) == 3
    _h, one = _csv_rows(client.get("/vendors/?q=Bravo+Supply&export=csv"))
    assert [r["Name"] for r in one] == [PREFIX + "Bravo Supply"]


def test_vendors_export_never_carries_portal_credentials(client, vendors):
    login(client)
    for fmt in ("csv", "xlsx"):
        response = client.get(f"/vendors/?q=TXV&status=all&view=vendors&export={fmt}")
        assert response.status_code == 200
        if fmt == "csv":
            text = response.get_data().decode("utf-8-sig")
        else:
            sheet = openpyxl.load_workbook(io.BytesIO(response.get_data())).active
            assert response.mimetype == te.XLSX_MIME
            text = "\n".join(str(c.value) for row in sheet.iter_rows() for c in row)
            balance = {row[0].value: row[7].value for row in sheet.iter_rows(min_row=2)}
            assert balance[PREFIX + "Alpha Parts"] == 220.5     # число, не текст
        assert PORTAL_LOGIN not in text and "gAAAA" not in text
        assert "Login" not in text and "Password" not in text

    # вид Portal logins файлом не отдаётся вовсе
    refused = client.get("/vendors/?view=logins&export=csv")
    assert refused.status_code == 400
    assert refused.get_json()["message"] == "Portal logins cannot be exported."
    assert PORTAL_LOGIN not in refused.get_data(as_text=True)


def test_balance_column_needs_the_parts_orders_permission(client, vendors, users):
    login(client, email=NO_ORDERS_EMAIL, password=PASSWORD)
    header, rows = _csv_rows(client.get("/vendors/?q=TXV&export=csv"))
    assert "Balance" not in header and header[-1] == "Status"
    assert len(rows) == 2
    # окно заказов вендора ему закрыто — и файлом тоже
    assert client.get(f"/vendors/api/{vendors['alpha']['_id']}/part-orders?export=csv").status_code == 403


def test_vendor_orders_window_exports_every_page(client, vendors):
    login(client)
    base = f"/vendors/api/{vendors['alpha']['_id']}/part-orders"

    # окно показывает по одной строке — в файле все заказы за период
    page = client.get(base + "?date_preset=all_time&per_page=1").get_json()
    assert page["pagination"]["total"] == 4 and len(page["items"]) == 1

    header, rows = _csv_rows(client.get(base + "?date_preset=all_time&per_page=1&page=2&export=csv"))
    assert header == ["Order #", "Created", "Status", "Items", "Amount"]
    assert sorted(r["Order #"] for r in rows) == ["940001", "940002", "940003", "940004"]
    by_number = {r["Order #"]: r for r in rows}
    assert by_number["940002"] == {"Order #": "940002", "Created": by_number["940001"]["Created"],
                                   "Status": "Received", "Items": "1", "Amount": "250.00"}
    assert by_number["940003"]["Created"] == "03/05/2020"

    # фильтр дат окна действует и на файл
    _h, old = _csv_rows(client.get(base + "?date_preset=custom&date_from=2020-03-01&date_to=2020-03-31&export=csv"))
    assert [r["Order #"] for r in old] == ["940003"]

    sheet = openpyxl.load_workbook(io.BytesIO(client.get(base + "?date_preset=all_time&export=xlsx").get_data())).active
    assert sheet.title == f"{PREFIX}Alpha Parts orders"
    assert sum(row[4].value for row in sheet.iter_rows(min_row=2)) == pytest.approx(100.0 + 250.0 + 80.0 + 999.0)


def test_export_button_and_permission(client, vendors, users):
    login(client)
    html = client.get("/vendors/?q=TXV&status=all").get_data(as_text=True)
    # меню списка и меню окна заказов
    assert html.count("data-table-export") == 2
    assert "export=xlsx" in html and "q=TXV" in html and "status=all" in html
    # в виде Portal logins остаётся только меню окна заказов — списка логинов нет
    logins = client.get("/vendors/?view=logins").get_data(as_text=True)
    assert logins.count("data-table-export") == 1

    login(client, email=NO_EXPORT_EMAIL, password=PASSWORD)
    plain = client.get("/vendors/?q=TXV")
    assert plain.status_code == 200 and "js-table-export" not in plain.get_data(as_text=True)
    for url in ("/vendors/?q=TXV&export=csv", f"/vendors/api/{vendors['alpha']['_id']}/part-orders?export=xlsx"):
        refused = client.get(url)
        assert refused.status_code == 403, url
        assert refused.get_json() == {"ok": False, "error": "forbidden", "required": "import_export.export"}
