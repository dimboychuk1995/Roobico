"""
Парт-ордеры построчно: строка → supply (расходник), строка письма → новый
парт, сохранение нерешённых строк из веб-диалога, фильтр подтверждённых /
неподтверждённых заказов и общий список строк для мобильного приложения.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId
from pymongo import MongoClient
from werkzeug.security import generate_password_hash

from tests.conftest import SHOP_A_DB, SHOP_B_DB, TENANT_A_DB, TEST_MONGO_URI, get_csrf_token, login

NOW = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def mongo():
    client = MongoClient(TEST_MONGO_URI, serverSelectionTimeoutMS=3000)
    yield client
    client.close()


@pytest.fixture()
def env(seed, mongo):
    db = mongo[SHOP_A_DB]
    shop = seed["shop_a"]
    vendor_id = db.vendors.insert_one(
        {"shop_id": shop["_id"], "name": "Acme (Truck) Parts", "is_active": True, "created_at": NOW}).inserted_id
    part_id = db.parts.insert_one({
        "shop_id": shop["_id"], "part_number": "DRUM-1", "description": "Brake drum", "in_stock": 0,
        "average_cost": 50.0, "is_active": True, "created_at": NOW, "last_price": 55.0,
    }).inserted_id

    def make(number, *, confirmed, age_days=0, **fields):
        doc = {
            "shop_id": shop["_id"], "vendor_id": vendor_id, "order_number": number, "vendor_bill": f"INV-{number}",
            "status": "ordered", "is_active": True, "payment_status": "unpaid",
            "items": [{"part_id": part_id, "part_number": "DRUM-1", "description": "Brake drum",
                       "quantity": 2, "price": 55.0, "core_charge": 10.0}],
            "non_inventory_amounts": [],
            "created_at": NOW - timedelta(days=age_days), "order_date": NOW - timedelta(days=age_days),
            "updated_at": NOW,
        }
        if not confirmed:
            doc["needs_confirmation"] = True
            doc["unmatched_items"] = [
                {"part_number": "CLEAN-9", "description": "Brake cleaner", "quantity": 3, "price": 4.5},
                {"part_number": "NEW-999", "description": "Mystery bracket", "quantity": 2, "price": 12.5},
            ]
        doc.update(fields)
        return db.parts_orders.insert_one(doc).inserted_id

    yield {"db": db, "shop": shop, "vendor_id": vendor_id, "part_id": part_id, "make": make}

    for coll in (db.vendors, db.parts, db.parts_orders, db.parts_order_payments):
        coll.delete_many({"shop_id": shop["_id"]})


@pytest.fixture()
def post(client):
    login(client)
    token = get_csrf_token(client)

    def _post(url, body, method="post"):
        return getattr(client, method)(url, json=body, headers={"X-CSRFToken": token})
    return _post


def _order(env, order_id):
    return env["db"].parts_orders.find_one({"_id": order_id})


# ── строка → supply ──────────────────────────────────────────────────

def test_email_line_moves_to_supply_with_its_amount(post, env):
    oid = env["make"](1001, confirmed=False)
    resp = post(f"/parts/api/orders/{oid}/lines/to-supply", {
        "source": "unmatched", "index": 0, "part_number": "CLEAN-9", "description": "Brake cleaner"})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    order = _order(env, oid)
    assert order["non_inventory_amounts"] == [
        {"type": "shop_supply", "description": "CLEAN-9 — Brake cleaner", "amount": 13.5}]
    assert [u["part_number"] for u in order["unmatched_items"]] == ["NEW-999"]
    assert order["needs_confirmation"] is True
    assert env["db"].parts.count_documents({"part_number": "CLEAN-9"}) == 0


def test_item_moves_to_supply_and_order_total_stays(post, env):
    oid = env["make"](1002, confirmed=True)
    env["db"].parts_order_payments.insert_one({
        "shop_id": env["shop"]["_id"], "parts_order_id": oid, "amount": 100.0, "is_active": True})
    resp = post(f"/parts/api/orders/{oid}/lines/to-supply", {
        "source": "item", "index": 0, "part_id": str(env["part_id"])})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    order = _order(env, oid)
    assert order["items"] == []
    # 2 × (55 + core 10): core charge остаётся в сумме, чтобы заказ сходился со счётом вендора.
    assert order["non_inventory_amounts"][0]["amount"] == 130.0
    assert order["remaining_balance"] == 30.0 and order["payment_status"] == "partially_paid"
    # Других заказов с партом нет — последней цены больше нет.
    assert env["db"].parts.find_one({"_id": env["part_id"]})["last_price"] is None


def test_supply_amount_and_description_can_be_corrected(post, env):
    oid = env["make"](1003, confirmed=False, unmatched_items=[
        {"part_number": "RAGS", "description": "", "quantity": 1, "price": 0.0}])
    line = {"source": "unmatched", "index": 0, "part_number": "RAGS", "description": ""}
    # Цену AI не прочитал: без суммы строка в supply не идёт.
    resp = post(f"/parts/api/orders/{oid}/lines/to-supply", line)
    assert resp.status_code == 400 and "greater than 0" in resp.get_json()["error"]
    for bad in ("nan", "inf", -5, 0):
        assert post(f"/parts/api/orders/{oid}/lines/to-supply", {**line, "amount": bad}).status_code == 400
    assert len(_order(env, oid)["unmatched_items"]) == 1

    resp = post(f"/parts/api/orders/{oid}/lines/to-supply",
                {**line, "amount": "18.999", "supply_description": "Shop rags"})
    assert resp.status_code == 200
    assert _order(env, oid)["non_inventory_amounts"] == [
        {"type": "shop_supply", "description": "Shop rags", "amount": 19.0}]


@pytest.mark.parametrize("fields, message", [
    ({"status": "received"}, "Unreceive"),
    ({"is_return": True}, "cannot be edited"),
])
def test_received_and_return_orders_are_locked(post, env, fields, message):
    oid = env["make"](1004, confirmed=True, **fields)
    resp = post(f"/parts/api/orders/{oid}/lines/to-supply", {
        "source": "item", "index": 0, "part_id": str(env["part_id"])})
    assert resp.status_code == 400 and message in resp.get_json()["error"]
    assert len(_order(env, oid)["items"]) == 1


def test_stale_line_is_refused_and_nothing_changes(post, env):
    """Телефон показывал старый список: под этим номером уже другая строка."""
    oid = env["make"](1005, confirmed=False)
    body = {"source": "unmatched", "index": 0, "part_number": "CLEAN-9", "description": "Brake cleaner"}
    assert post(f"/parts/api/orders/{oid}/lines/to-supply", body).status_code == 200
    resp = post(f"/parts/api/orders/{oid}/lines/to-supply", body)
    assert resp.status_code == 409 and resp.get_json()["error"] == "order_changed"
    order = _order(env, oid)
    assert len(order["non_inventory_amounts"]) == 1 and len(order["unmatched_items"]) == 1
    assert post(f"/parts/api/orders/{oid}/lines/to-supply", {**body, "index": "x"}).status_code == 409
    assert post(f"/parts/api/orders/{oid}/lines/to-supply", {"source": "?"}).status_code == 400


def test_concurrent_edit_is_not_overwritten(app, env):
    from app.blueprints.parts.services import order_lines

    oid = env["make"](1006, confirmed=False)
    stale = _order(env, oid)
    env["db"].parts_orders.update_one({"_id": oid}, {"$set": {
        "items": [], "updated_at": datetime.now(timezone.utc)}})
    with pytest.raises(order_lines.LineError) as err:
        order_lines.move_to_supply(env["db"], stale, {
            "source": "item", "index": 0, "part_id": str(env["part_id"])}, user_id=None)
    assert err.value.status == 409
    assert _order(env, oid)["non_inventory_amounts"] == []


# ── строка письма → парт ─────────────────────────────────────────────

LINE = {"index": 1, "part_number": "NEW-999", "description": "Mystery bracket"}


def test_new_part_is_created_and_put_on_the_order(post, env):
    oid = env["make"](1010, confirmed=False)
    resp = post(f"/parts/api/orders/{oid}/lines/add-part", {
        **LINE, "quantity": 2, "price": 12.5, "include_core": True,
        "part": {"part_number": "NEW-999", "description": "Cab bracket", "average_cost": 12.5,
                 "core_has_charge": True, "core_cost": 3, "vendor_id": str(env["vendor_id"])}})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert resp.get_json()["part_created"] is True
    part = env["db"].parts.find_one({"part_number": "NEW-999"})
    assert part["description"] == "Cab bracket" and part["in_stock"] == 0
    order = _order(env, oid)
    assert order["items"][1] == {
        "part_id": part["_id"], "part_number": "NEW-999", "description": "Cab bracket",
        "price": 12.5, "quantity": 2, "core_charge": 3.0}
    assert [u["part_number"] for u in order["unmatched_items"]] == ["CLEAN-9"]


def test_existing_part_is_used_instead_of_a_duplicate(post, env):
    """Номер в письме прочитан с ошибкой; пользователь исправил его на существующий."""
    oid = env["make"](1011, confirmed=False)
    resp = post(f"/parts/api/orders/{oid}/lines/add-part", {
        **LINE, "quantity": 2, "price": 65.0, "part": {"part_number": "drum 1"}})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert resp.get_json() == {"ok": True, "part_id": str(env["part_id"]), "part_created": False}
    order = _order(env, oid)
    # Одна строка на парт: 2 × 55 + 2 × 65 = 4 × 60.
    assert len(order["items"]) == 1
    assert (order["items"][0]["quantity"], order["items"][0]["price"]) == (4, 60.0)
    assert env["db"].parts.count_documents({"shop_id": env["shop"]["_id"]}) == 1


def test_refused_line_leaves_no_part_behind(post, env):
    oid = env["make"](1012, confirmed=False)
    url = f"/parts/api/orders/{oid}/lines/add-part"
    part = {"part_number": "NEW-999"}
    assert post(url, {**LINE, "quantity": 0, "price": 1, "part": part}).status_code == 400
    assert post(url, {**LINE, "quantity": 1, "price": -1, "part": part}).status_code == 400
    assert post(url, {**LINE, "quantity": 1, "price": 1, "part": {}}).status_code == 400
    env["db"].parts_orders.update_one({"_id": oid}, {"$set": {"status": "received"}})
    assert post(url, {**LINE, "quantity": 1, "price": 1, "part": part}).status_code == 400
    assert env["db"].parts.count_documents({"shop_id": env["shop"]["_id"]}) == 1


# ── веб-диалог: Save не возвращает решённые строки ───────────────────

def test_update_keeps_only_unresolved_email_lines(post, env):
    oid = env["make"](1020, confirmed=False)
    body = {
        "vendor_id": str(env["vendor_id"]), "order_date": "2026-12-01", "items": [],
        "non_inventory_amounts": [{"type": "shop_supply", "description": "CLEAN-9 — Brake cleaner", "amount": 13.5}],
    }
    # Старая вкладка ключ не присылает — строки письма не трогаем.
    assert post(f"/parts/api/orders/{oid}/update", body, "put").status_code == 200
    assert len(_order(env, oid)["unmatched_items"]) == 2

    left = [{"part_number": "NEW-999", "description": "Bracket, fixed", "quantity": "2", "price": "12.5"}, "junk"]
    assert post(f"/parts/api/orders/{oid}/update", {**body, "unmatched_items": left}, "put").status_code == 200
    assert _order(env, oid)["unmatched_items"] == [
        {"part_number": "NEW-999", "description": "Bracket, fixed", "quantity": 2, "price": 12.5}]


def test_update_ignores_email_lines_of_a_regular_order(post, env):
    oid = env["make"](1021, confirmed=True)
    post(f"/parts/api/orders/{oid}/update", {
        "vendor_id": str(env["vendor_id"]), "order_date": "2026-12-01",
        "items": [{"part_id": str(env["part_id"]), "quantity": 1, "price": 5}],
        "unmatched_items": [{"part_number": "X", "quantity": 1, "price": 1}]}, "put")
    assert "unmatched_items" not in _order(env, oid)


# ── мобильные списки ─────────────────────────────────────────────────

def test_mobile_orders_filter_by_confirmation(client, env):
    env["make"](1030, confirmed=True)
    env["make"](1031, confirmed=False)
    login(client)

    def numbers(**params):
        data = client.get("/api/mobile/parts_orders", query_string=params).get_json()
        assert data["counts"] == {"not_confirmed": 1}
        return {i["order_number"] for i in data["items"]}

    assert numbers(state="confirmed") == {1030}
    assert numbers(state="not_confirmed") == {1031}
    assert numbers() == {1030, 1031}
    assert numbers(q="acme (truck)", state="confirmed") == {1030}  # поиск по вендору, скобки — не regex
    row = client.get("/api/mobile/parts_orders?state=not_confirmed").get_json()["items"][0]
    assert row["needs_confirmation"] is True and row["unmatched_count"] == 2 and row["items_count"] == 1


def _lines(client, **params):
    resp = client.get("/api/mobile/parts_order_lines", query_string=params)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return resp.get_json()


def test_mobile_lines_list_every_part_new_ones_first(client, env, mongo, seed):
    supply = [{"type": "shop_supply", "description": "Rags", "amount": 9.0},
              {"type": "tools", "description": "Socket", "amount": 30.0}]
    env["make"](1040, confirmed=True, non_inventory_amounts=supply)
    env["make"](1041, confirmed=False, age_days=30)
    env["make"](1042, confirmed=True, age_days=5, status="received")
    env["make"](1043, confirmed=True, is_return=True)
    env["make"](1044, confirmed=True, is_active=False)
    mongo[SHOP_B_DB].parts_orders.insert_one({
        "shop_id": seed["shop_b"]["_id"], "order_number": 1, "is_active": True, "created_at": NOW,
        "items": [{"part_id": ObjectId(), "part_number": "OTHER-TENANT", "quantity": 1, "price": 1.0}]})
    try:
        login(client)
        data = _lines(client)
    finally:
        mongo[SHOP_B_DB].parts_orders.delete_many({"order_number": 1})
    got = [(i["order_number"], i["source"], i["part_number"] or i["description"], i["editable"]) for i in data["items"]]
    assert got == [
        (1041, "unmatched", "CLEAN-9", True),
        (1041, "unmatched", "NEW-999", True),
        (1040, "item", "DRUM-1", True),
        (1040, "supply", "Rags", False),
        (1042, "item", "DRUM-1", False),
        (1041, "item", "DRUM-1", True),
    ]
    first, second = data["items"][0], data["items"][1]
    assert (first["index"], second["index"], first["total"]) == (0, 1, 13.5)
    assert first["vendor"] == "Acme (Truck) Parts" and first["date"] == "11/01/2026"
    assert data["items"][2]["total"] == 130.0
    assert data["pagination"]["total"] == 6


def test_mobile_lines_search_and_pages(client, env):
    env["make"](1050, confirmed=True)
    env["make"](1051, confirmed=False)
    login(client)

    def found(q):
        return [(i["order_number"], i["part_number"]) for i in _lines(client, q=q)["items"]]

    assert found("cleaner brake") == [(1051, "CLEAN-9")]
    assert found("#1050") == [(1050, "DRUM-1")]
    assert found("inv-1050") == [(1050, "DRUM-1")]
    assert len(found("acme (truck)")) == 4
    assert found("nothing(") == []

    pages = [_lines(client, per_page=3, page=p) for p in (1, 2)]
    ids = [i["id"] for page in pages for i in page["items"]]
    assert len(ids) == len(set(ids)) == 4
    assert pages[0]["pagination"]["has_next"] and not pages[1]["pagination"]["has_next"]


@pytest.fixture()
def staff(seed, mongo):
    """Вход пользователем с произвольным набором прав (кастомная роль)."""
    master, roles = mongo["roobico_test_master"], mongo[TENANT_A_DB].roles

    def _login(client, permissions):
        roles.insert_one({"key": "lines_staff", "name": "Lines staff", "permissions": permissions})
        master.users.insert_one({
            "email": "lines-staff@test.local", "password_hash": generate_password_hash("password123"),
            "is_active": True, "tenant_id": seed["tenant_a"]["_id"], "shop_ids": [str(seed["shop_a"]["_id"])],
            "role": "lines_staff", "created_at": NOW})
        login(client, email="lines-staff@test.local", password="password123")
        return {"X-CSRFToken": get_csrf_token(client)}
    yield _login
    roles.delete_many({"key": "lines_staff"})
    master.users.delete_many({"email": "lines-staff@test.local"})


ADD = {**LINE, "quantity": 1, "price": 1, "part": {"part_number": "NEW-999"}}


def test_viewing_orders_does_not_allow_changing_lines(client, env, staff):
    oid = env["make"](1060, confirmed=False)
    headers = staff(client, ["parts_orders.view", "parts.view"])
    assert client.get("/api/mobile/parts_order_lines").status_code == 200
    supply = {"source": "unmatched", "index": 0, "part_number": "CLEAN-9", "description": "Brake cleaner"}
    for path, body in (("to-supply", supply), ("add-part", ADD)):
        resp = client.post(f"/parts/api/orders/{oid}/lines/{path}", json=body, headers=headers)
        assert resp.status_code == 403, resp.get_data(as_text=True)
    assert len(_order(env, oid)["unmatched_items"]) == 2


def test_creating_a_part_from_a_line_needs_its_own_permission(client, env, staff):
    oid = env["make"](1061, confirmed=False)
    headers = staff(client, ["parts_orders.view", "parts_orders.edit", "parts.view"])
    url = f"/parts/api/orders/{oid}/lines/add-part"
    resp = client.post(url, json=ADD, headers=headers)
    assert resp.status_code == 403 and "create parts" in resp.get_json()["error"]
    # Положить в заказ уже существующий парт — это правка заказа, её хватает.
    resp = client.post(url, json={**ADD, "part": {"part_number": "DRUM-1"}}, headers=headers)
    assert resp.status_code == 200, resp.get_data(as_text=True)
