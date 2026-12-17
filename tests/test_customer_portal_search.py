# -*- coding: utf-8 -*-
"""
Клиентский портал: поиск на всех вкладках и Unit #, который клиент задаёт сам.

Поиск (customer_portal/services/search.py): запрос делится на слова, строка
подходит, когда каждое слово есть хотя бы в одном её поле; номера юнитов и
VIN находятся и без знаков («t105» → «T-105»). Ищем только в данных клиента,
которому принадлежит ссылка.

Unit # (customer_portal/services/units.py): единственное, что посетитель
портала может записать — номер своего активного юнита; вместе с ним
обновляются search_terms и пишется событие в журнал.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

import pytest
from bson import ObjectId

from tests.conftest import SHOP_A_DB, get_csrf_token

VIN_A = "1FUJGLDR5CLBP8834"
VIN_B = "4V4NC9EH7EN171234"


@pytest.fixture()
def portal(app, seed):
    from app.blueprints.customer_portal.routes import get_or_create_portal_token
    from app.extensions import get_master_db, get_mongo_client

    with app.app_context():
        db = get_mongo_client()[SHOP_A_DB]
        master = get_master_db()
        shop_id = seed["shop_a"]["_id"]
        now = datetime.now(timezone.utc)

        def customer(name):
            doc = {"_id": ObjectId(), "shop_id": shop_id, "company_name": name,
                   "contacts": [], "is_active": True, "created_at": now}
            db.customers.insert_one(doc)
            return doc

        def unit(owner, **fields):
            doc = {"_id": ObjectId(), "shop_id": shop_id, "customer_id": owner["_id"],
                   "is_active": True, "created_at": now}
            doc.update(fields)
            db.units.insert_one(doc)
            return doc

        def wo(owner, unit_doc, number, total, date, description, part=None, status="open", auths=None):
            parts = [{"part_number": part[0], "description": part[1], "qty": 1, "price": 10}] if part else []
            doc = {
                "_id": ObjectId(), "shop_id": shop_id, "customer_id": owner["_id"],
                "unit_id": unit_doc["_id"], "is_active": True, "status": status, "wo_number": number,
                "labors": [{"labor": {"description": description}, "parts": parts}],
                "totals": {"grand_total": float(total)},
                "work_order_date": date, "created_at": now,
            }
            if auths:
                doc["authorizations"] = auths
            db.work_orders.insert_one(doc)
            return doc

        fleet = customer("PS Fleet")
        other = customer("PS Other")

        unit_a = unit(fleet, unit_number="T-105", vin=VIN_A, make="Freightliner", model="Cascadia",
                      year=2020, type="Truck")
        unit_b = unit(fleet, vin=VIN_B, make="Volvo", model="VNL", year=2021, type="Truck")
        unit_c = unit(fleet, unit_number="TR-9", make="Great Dane", type="Trailer")
        unit_old = unit(fleet, unit_number="OLD-7", make="Mack", is_active=False)
        unit_other = unit(other, unit_number="T-105", vin="OTHERVIN000000001", make="Kenworth")

        wo_brake = wo(fleet, unit_a, 8301, 528.35, datetime(2026, 3, 5), "Brake pads replacement",
                      part=("BP-4410", "Brake pad set"),
                      auths=[{"scope": "labor", "labor_index": 0, "status": "approved",
                              "responded_at": datetime(2026, 3, 5), "response_comment": "go ahead"}])
        wo_oil = wo(fleet, unit_b, 8302, 100.0, datetime(2026, 4, 17), "Oil change",
                    part=("OF-22", "Oil filter"), status="paid",
                    auths=[{"scope": "work_order", "status": "declined",
                            "responded_at": datetime(2026, 4, 16), "response_comment": "too expensive"}])
        wo(fleet, unit_old, 8303, 75.5, datetime(2025, 11, 20), "Tire rotation")
        wo_other = wo(other, unit_other, 8399, 528.35, datetime(2026, 3, 5), "Brake inspection",
                      part=("BP-4410", "Brake pad set"))

        payments = [
            {"_id": ObjectId(), "shop_id": shop_id, "work_order_id": wo_oil["_id"], "amount": 100.0,
             "payment_method": "cash", "notes": "paid at pickup", "is_active": True,
             "payment_date": datetime(2026, 4, 18), "created_at": now},
            {"_id": ObjectId(), "shop_id": shop_id, "work_order_id": wo_brake["_id"], "amount": 40.0,
             "payment_method": "check", "notes": "deposit", "is_active": True,
             "payment_date": datetime(2026, 3, 6), "created_at": now},
            {"_id": ObjectId(), "shop_id": shop_id, "work_order_id": wo_other["_id"], "amount": 40.0,
             "payment_method": "cash", "notes": "deposit", "is_active": True,
             "payment_date": datetime(2026, 3, 6), "created_at": now},
        ]
        db.work_order_payments.insert_many(payments)

        data = {
            "db": db, "master": master, "fleet": fleet, "other": other,
            "unit_a": unit_a, "unit_b": unit_b, "unit_c": unit_c, "unit_old": unit_old,
            "unit_other": unit_other,
            "token": get_or_create_portal_token(seed["shop_a"], fleet["_id"])["token"],
        }
        yield data

        customer_ids = [fleet["_id"], other["_id"]]
        wo_ids = [w["_id"] for w in db.work_orders.find({"customer_id": {"$in": customer_ids}}, {"_id": 1})]
        unit_ids = [u["_id"] for u in db.units.find({"customer_id": {"$in": customer_ids}}, {"_id": 1})]
        db.work_order_payments.delete_many({"work_order_id": {"$in": wo_ids}})
        db.work_orders.delete_many({"_id": {"$in": wo_ids}})
        db.units.delete_many({"_id": {"$in": unit_ids}})
        db.customers.delete_many({"_id": {"$in": customer_ids}})
        master.customer_portal_tokens.delete_many({"customer_id": {"$in": customer_ids}})
        master.audit_journal.delete_many({"entity_id": {"$in": [str(u) for u in unit_ids]}})


def _tab(client, portal, tab, **params):
    resp = client.get(f"/portal/{portal['token']}/tab/{tab}", query_string=params)
    assert resp.status_code == 200, resp.status_code
    return resp.get_data(as_text=True)


def _wo_numbers(html):
    return {int(n) for n in re.findall(r"<strong>#(\d+)</strong>", html)}


def _unit_ids(html):
    return set(re.findall(r'class="portal-unit-row"[^>]*data-unit-id="([0-9a-f]{24})"', html, re.S))


# ───────────────────────── work orders ─────────────────────────


@pytest.mark.parametrize("q, expected", [
    ("", {8301, 8302, 8303}),
    ("8301", {8301}),
    ("#8302", {8302}),
    ("brake", {8301}),
    ("BRAKE pads", {8301}),            # регистр не важен, оба слова в одной работе
    ("bp-4410", {8301}),               # номер запчасти
    ("oil filter", {8302}),            # слова из работы и из запчасти
    ("T-105", {8301}),                 # юнит по номеру
    ("t105", {8301}),                  # …и без знаков
    ("volvo", {8302}),                 # юнит по марке
    ("171234", {8302}),                # кусок VIN
    ("cascadia brake", {8301}),        # юнит + работа
    ("paid", {8302}),                  # статус
    ("03/05/2026", {8301}),            # дата, как её показывает портал
    ("3/5", {8301}),                   # …и без нулей
    ("528.35", {8301}),                # сумма
    ("$100.00", {8302}),
    ("old-7", {8303}),                 # история по неактивному юниту остаётся находимой
    ("brake volvo", set()),            # каждое слово обязано найтись
    ("nothing-like-this", set()),
    (".*", set()),                     # не регулярное выражение
    ("(", set()),                      # и не ошибка сервера
])
def test_work_orders_search(client, portal, q, expected):
    assert _wo_numbers(_tab(client, portal, "work-orders", q=q)) == expected


def test_search_never_shows_another_customers_work_orders(client, portal):
    for q in ("brake", "t105", "bp-4410", "528.35", "8399", "kenworth"):
        assert 8399 not in _wo_numbers(_tab(client, portal, "work-orders", q=q)), q
    assert _wo_numbers(_tab(client, portal, "work-orders", q="8399")) == set()


def test_search_works_together_with_the_vehicle_filter(client, portal):
    unit_a = str(portal["unit_a"]["_id"])
    assert _wo_numbers(_tab(client, portal, "work-orders", q="brake", unit_id=unit_a)) == {8301}
    html = _tab(client, portal, "work-orders", q="oil", unit_id=unit_a)
    assert _wo_numbers(html) == set()
    assert "No work orders match “oil” for this vehicle." in html
    assert "portal-clear-search-btn" in html


def test_nothing_found_message_escapes_the_query(client, portal):
    html = _tab(client, portal, "work-orders", q="<script>alert(1)</script>")
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "No work orders match" in html

    # без поиска — прежние подписи
    assert "No work orders yet." not in _tab(client, portal, "work-orders")


def test_search_pages_with_show_more(client, portal, seed):
    db = portal["db"]
    now = datetime.now(timezone.utc)
    docs = [{
        "_id": ObjectId(), "shop_id": seed["shop_a"]["_id"], "customer_id": portal["fleet"]["_id"],
        "unit_id": portal["unit_a"]["_id"], "is_active": True, "status": "open", "wo_number": 8500 + i,
        "labors": [{"labor": {"description": "Pagetest inspection"}, "parts": []}],
        "totals": {"grand_total": 10.0}, "work_order_date": datetime(2026, 5, 1), "created_at": now,
    } for i in range(35)]
    db.work_orders.insert_many(docs)

    first = _tab(client, portal, "work-orders", q="pagetest")
    assert len(_wo_numbers(first)) == 30
    assert 'data-next-offset="30"' in first

    second = _tab(client, portal, "work-orders", q="pagetest", offset=30)
    assert len(_wo_numbers(second)) == 5
    assert "portal-loadmore-btn" not in second
    assert _wo_numbers(first).isdisjoint(_wo_numbers(second))


# ───────────────────────── юниты ─────────────────────────


@pytest.mark.parametrize("q, expected", [
    ("", {"unit_a", "unit_b", "unit_c"}),          # неактивный юнит в списке не показывается
    ("t105", {"unit_a"}),
    ("T-105", {"unit_a"}),
    ("1fuj", {"unit_a"}),                           # начало VIN
    ("volvo", {"unit_b"}),
    ("trailer", {"unit_c"}),                        # тип
    ("2020 cascadia", {"unit_a"}),
    ("truck", {"unit_a", "unit_b"}),
    ("volvo trailer", set()),
    ("old-7", set()),
])
def test_vehicles_search(client, portal, q, expected):
    html = _tab(client, portal, "units", q=q)
    assert _unit_ids(html) == {str(portal[name]["_id"]) for name in expected}
    if q and not expected:
        assert f"No vehicles match “{q}”." in html


def test_maintenance_tab_follows_the_search(client, portal):
    html = _tab(client, portal, "maintenance", q="volvo")
    assert VIN_B in html and VIN_A not in html
    assert "No vehicles match “zzz”." in _tab(client, portal, "maintenance", q="zzz")
    everything = _tab(client, portal, "maintenance")
    assert VIN_A in everything and VIN_B in everything


# ───────────────────────── платежи и авторизации ─────────────────────────


def _amounts(html):
    return sorted(float(a) for a in re.findall(r'<td class="text-end">\$([0-9.]+)</td>', html))


@pytest.mark.parametrize("q, expected", [
    ("", [40.0, 100.0]),
    ("cash", [100.0]),
    ("check", [40.0]),
    ("deposit", [40.0]),
    ("#8301", [40.0]),
    ("8302", [100.0]),
    ("40.00", [40.0]),             # не цепляет $100.00 и $400.00
    ("$100.00", [100.0]),
    ("04/18/2026", [100.0]),
    ("check 8301", [40.0]),
    ("cash deposit", []),
])
def test_payments_search(client, portal, q, expected):
    html = _tab(client, portal, "payments", q=q)
    assert _amounts(html) == expected
    if q and not expected:
        assert f"No payments match “{q}”." in html


@pytest.mark.parametrize("q, expected", [
    ("", {8301, 8302}),
    ("approved", {8301}),
    ("declined", {8302}),
    ("expensive", {8302}),
    ("whole", {8302}),
    ("labor #1", {8301}),
    ("8301 go ahead", {8301}),
    ("approved 8302", set()),
])
def test_authorizations_search(client, portal, q, expected):
    html = _tab(client, portal, "authorizations", q=q)
    assert {int(n) for n in re.findall(r"<td>#(\d+)</td>", html)} == expected
    if q and not expected:
        assert f"No authorizations match “{q}”." in html


def test_search_helper_rules():
    from app.blueprints.customer_portal.services import search

    assert search.query_tokens("  Brake   BRAKE pads ") == ["brake", "pads"]
    assert len(search.query_tokens("a b c d e f g h i")) == search.MAX_TOKENS
    assert len(search.clean_query("x" * 500)) == search.MAX_QUERY_LEN

    # номера сравниваются и без знаков, суммы и даты — только как написаны
    assert search.text_matches(["t105"], loose=("T-105",))
    assert not search.text_matches(["t105"], "T-105")
    assert not search.text_matches(["40.00"], "$400.00", "100.00")
    # значения не склеиваются: «T-1» рядом с «2020» не даёт «12020»
    assert not search.text_matches(["12020"], "2020", loose=("T-1",))
    assert search.text_matches([], "anything")

    assert search.work_orders_filter([], []) == {}
    assert search._date_fragment("1/5/26") == "01/05/2026"
    assert search._date_fragment("12/2026") is None
    assert search._amount("1,200.50") == 1200.5 and search._amount("105") is None


# ───────────────────────── Unit # задаёт клиент ─────────────────────────


def _set_number(client, portal, unit, value, token=None, csrf=True):
    # как страница портала: JSON туда и обратно, CSRF-токен добавляет csrf.js
    headers = {"Accept": "application/json"}
    if csrf:
        headers["X-CSRFToken"] = get_csrf_token(client)
    return client.post(
        f"/portal/{token or portal['token']}/units/{unit['_id']}/unit-number",
        json={"unit_number": value}, headers=headers,
    )


def test_customer_sets_a_unit_number(client, portal):
    from app.utils.entity_search import search_unit_ids

    db, unit_b = portal["db"], portal["unit_b"]
    html = _tab(client, portal, "units")
    assert f'/portal/{portal["token"]}/units/{unit_b["_id"]}/unit-number' in html
    assert 'class="portal-unit-number-add"' in html            # у юнита без номера — «Add»
    assert 'class="portal-unit-number-add d-none"' in html     # у юнита с номером — только карандаш

    resp = _set_number(client, portal, unit_b, "  209-B  ")
    data = resp.get_json()
    assert resp.status_code == 200 and data["ok"] is True
    assert data["unit_number"] == "209-B"
    assert data["unit_label"].startswith("209-B") and VIN_B in data["unit_label"]

    saved = db.units.find_one({"_id": unit_b["_id"]})
    assert saved["unit_number"] == "209-B"
    # остальное не тронуто
    assert (saved["vin"], saved["make"], saved["model"], saved["year"]) == (VIN_B, "Volvo", "VNL", 2021)
    # юнит находится по новому номеру везде, где ищут сотрудники
    assert unit_b["_id"] in search_unit_ids(db.units, "209-B")

    # и в портале: в списке юнитов и в work orders этого юнита
    assert 'data-unit-number="209-B"' in _tab(client, portal, "units")
    assert _wo_numbers(_tab(client, portal, "work-orders", q="209b")) == {8302}

    event = portal["master"].audit_journal.find_one({"entity_id": str(unit_b["_id"])})
    assert event["action"] == "update" and event["entity_type"] == "unit"
    assert event["source"] == "portal"
    assert event["user_name"] == "PS Fleet (customer portal)" and event["user_id"] == ""
    assert [(c["label"], c["old"], c["new"]) for c in event["changes"]] == [("Unit #", "", "209-B")]


def test_same_number_writes_nothing(client, portal):
    unit_a = portal["unit_a"]
    resp = _set_number(client, portal, unit_a, "T-105")
    assert resp.status_code == 200 and resp.get_json()["unit_number"] == "T-105"
    assert portal["master"].audit_journal.count_documents({"entity_id": str(unit_a["_id"])}) == 0


def test_unit_number_can_be_cleared_only_when_there_is_a_vin(client, portal):
    db = portal["db"]
    resp = _set_number(client, portal, portal["unit_a"], "")
    assert resp.status_code == 200 and resp.get_json()["unit_number"] == ""
    assert db.units.find_one({"_id": portal["unit_a"]["_id"]})["unit_number"] is None

    resp = _set_number(client, portal, portal["unit_c"], "   ")
    assert resp.status_code == 400
    assert resp.get_json()["message"] == "This vehicle has no VIN, so it needs a unit number."
    assert db.units.find_one({"_id": portal["unit_c"]["_id"]})["unit_number"] == "TR-9"


def test_unit_number_refusals(client, portal, app, seed):
    from app.blueprints.customer_portal.routes import get_or_create_portal_token

    db = portal["db"]

    too_long = _set_number(client, portal, portal["unit_a"], "X" * 31)
    assert too_long.status_code == 400 and "up to 30 characters" in too_long.get_json()["message"]

    # чужой юнит и неактивный юнит — «не найдено», ничего не меняется
    for unit, before in ((portal["unit_other"], "T-105"), (portal["unit_old"], "OLD-7")):
        resp = _set_number(client, portal, unit, "HACK")
        assert resp.status_code == 404 and resp.get_json()["message"] == "Vehicle not found."
        assert db.units.find_one({"_id": unit["_id"]})["unit_number"] == before

    assert _set_number(client, portal, portal["unit_a"], "X1", token="not-a-real-token-000000").status_code == 404
    bad_id = client.post(f"/portal/{portal['token']}/units/not-an-id/unit-number",
                         json={"unit_number": "X1"}, headers={"X-CSRFToken": get_csrf_token(client)})
    assert bad_id.status_code == 404

    # запрос без поля номер не стирает
    empty = client.post(f"/portal/{portal['token']}/units/{portal['unit_a']['_id']}/unit-number",
                        json={}, headers={"X-CSRFToken": get_csrf_token(client)})
    assert empty.status_code == 400 and empty.get_json()["message"] == "Unit number is missing."

    # CSRF не отключён
    no_csrf = _set_number(client, portal, portal["unit_a"], "X1", csrf=False)
    assert no_csrf.status_code == 400 and no_csrf.get_json()["error"] == "csrf_failed"
    assert db.units.find_one({"_id": portal["unit_a"]["_id"]})["unit_number"] == "T-105"

    # ссылка другого клиента не правит юниты этого
    with app.app_context():
        other_token = get_or_create_portal_token(seed["shop_a"], portal["other"]["_id"])["token"]
    resp = _set_number(client, portal, portal["unit_a"], "X1", token=other_token)
    assert resp.status_code == 404
    assert db.units.find_one({"_id": portal["unit_a"]["_id"]})["unit_number"] == "T-105"


def test_portal_page_has_the_search_box_and_says_what_can_be_changed(client, portal):
    html = client.get(f"/portal/{portal['token']}").get_data(as_text=True)
    assert 'id="portalSearch"' in html and 'id="portalSearchClear"' in html
    assert html.count("data-portal-search-hint=") == 5
    assert "js/customer_portal.js" in html
    assert "You can set your own unit numbers on the Vehicles tab." in html
    assert "This is a read-only customer portal." not in html
