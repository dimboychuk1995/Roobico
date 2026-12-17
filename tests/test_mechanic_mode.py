"""
Механик-режим: скрытие цен (view_costs), таймеры работ, форс in_progress,
merge по labor_id, автоцены сервером, синк дефолтных ролей.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId
from pymongo import MongoClient
from werkzeug.security import generate_password_hash

from tests.conftest import SHOP_A_DB, SHOP_B_DB, TENANT_A_DB, TEST_MONGO_URI, get_csrf_token, login

MECHANIC_EMAIL = "mechanic@test.local"
MECHANIC_PASSWORD = "password123"


def _now():
    return datetime.now(timezone.utc)


@pytest.fixture(scope="module")
def mongo():
    client = MongoClient(TEST_MONGO_URI, serverSelectionTimeoutMS=3000)
    yield client
    client.close()


@pytest.fixture(scope="module")
def mech_seed(app, seed, mongo):
    """Механик + роль mechanic (новые дефолты) + клиент/юнит/парт в магазине A."""
    from app.constants.permissions import build_default_roles

    master = mongo["roobico_test_master"]
    tdb = mongo[TENANT_A_DB]
    shop_db = mongo[SHOP_A_DB]
    shop_a = seed["shop_a"]
    now = _now()

    mechanic_role = next(r for r in build_default_roles() if r["key"] == "mechanic")
    tdb.roles.update_one(
        {"key": "mechanic"}, {"$set": mechanic_role}, upsert=True
    )

    mechanic_user = {
        "_id": ObjectId(),
        "email": MECHANIC_EMAIL,
        "password_hash": generate_password_hash(MECHANIC_PASSWORD),
        "first_name": "Mike",
        "last_name": "Wrench",
        "is_active": True,
        "tenant_id": seed["tenant_a"]["_id"],
        "shop_ids": [str(shop_a["_id"])],
        "role": "mechanic",
        "created_at": now,
    }
    master.users.insert_one(mechanic_user)

    customer = {
        "_id": ObjectId(),
        "shop_id": shop_a["_id"],
        "tenant_id": seed["tenant_a"]["_id"],
        "company_name": "Mech Fleet LLC",
        "taxable": False,
        "is_active": True,
        "created_at": now,
    }
    shop_db.customers.insert_one(customer)

    unit = {
        "_id": ObjectId(),
        "shop_id": shop_a["_id"],
        "customer_id": customer["_id"],
        "vin": "MECH1234567890000",
        "unit_number": "M-1",
        "mileage": 100000,
        "is_active": True,
        "created_at": now,
    }
    shop_db.units.insert_one(unit)

    part = {
        "_id": ObjectId(),
        "shop_id": shop_a["_id"],
        "part_number": "MECH-BRAKE-01",
        "description": "Brake pad set",
        "average_cost": 40.0,
        "has_selling_price": True,
        "selling_price": 99.5,
        "in_stock": 10,
        "is_active": True,
        "search_terms": ["mech", "brake", "01", "mechbrake01", "mech-brake-01", "pad", "set"],
        "created_at": now,
    }
    shop_db.parts.insert_one(part)

    return {"user": mechanic_user, "customer": customer, "unit": unit, "part": part}


def login_mechanic(client):
    return login(client, email=MECHANIC_EMAIL, password=MECHANIC_PASSWORD)


def _post_json(client, url, payload):
    token = get_csrf_token(client)
    return client.post(url, json=payload, headers={"X-CSRFToken": token})


def _create_wo_as_mechanic(client, mech_seed, description="Replace brakes"):
    resp = _post_json(client, "/work_orders/api/mechanic/work_orders", {
        "customer_id": str(mech_seed["customer"]["_id"]),
        "unit_id": str(mech_seed["unit"]["_id"]),
        "unit_mileage": 100000,
        "allow_duplicate_unit_wo": True,  # тесты заводят несколько WO на один юнит — явный обход правила «один юнит = один WO»
        "labors": [{
            "description": description,
            "parts": [{"part_id": str(mech_seed["part"]["_id"]), "qty": 2}],
        }],
    })
    assert resp.status_code == 200, resp.get_data(as_text=True)
    data = resp.get_json()
    assert data["ok"] is True
    return data


# ── роутинг и права ─────────────────────────────────────────────────


def test_mechanic_redirected_from_manager_pages(client, mech_seed):
    login_mechanic(client)
    resp = client.get("/work_orders")
    assert resp.status_code == 302
    assert "/mechanic/work_orders" in resp.headers["Location"]

    resp = client.get("/work_orders/details")
    assert resp.status_code == 302
    assert "/mechanic/work_orders/new" in resp.headers["Location"]


def test_owner_not_redirected(client, mech_seed):
    login(client)
    resp = client.get("/work_orders")
    assert resp.status_code == 200


def test_mechanic_login_lands_on_mechanic_page(client, mech_seed):
    resp = login_mechanic(client)
    assert resp.status_code == 302
    resp = client.get(resp.headers["Location"], follow_redirects=True)
    assert resp.status_code == 200
    assert b"mechListPage" in resp.data or b"Work Orders" in resp.data


def test_mechanic_pages_render(client, mech_seed):
    login_mechanic(client)
    assert client.get("/mechanic/work_orders").status_code == 200
    assert client.get("/mechanic/work_orders/new").status_code == 200


# ── стриппинг денег ─────────────────────────────────────────────────


def test_parts_search_stripped_for_mechanic(client, mech_seed):
    login_mechanic(client)
    resp = client.get("/work_orders/api/parts/search?q=MECH-BRAKE")
    assert resp.status_code == 200
    items = resp.get_json()["items"]
    assert items, "part should be found"
    for item in items:
        for key in ("average_cost", "selling_price", "core_cost", "misc_charges", "has_selling_price"):
            assert key not in item
        assert "part_number" in item and "in_stock" in item


def test_parts_search_full_for_owner(client, mech_seed):
    login(client)
    resp = client.get("/work_orders/api/parts/search?q=MECH-BRAKE")
    items = resp.get_json()["items"]
    assert items
    assert items[0]["average_cost"] == 40.0
    assert items[0]["selling_price"] == 99.5


def test_money_endpoints_forbidden_for_mechanic(client, mech_seed):
    login_mechanic(client)
    assert client.get("/api/mobile/part_price?part_id=" + str(mech_seed["part"]["_id"])).status_code == 403
    assert client.get("/work_orders/api/parts_pricing").status_code == 403
    assert client.get("/work_orders/api/estimates").status_code == 403
    assert client.get("/work_orders/api/work_orders/all-payments").status_code == 403
    assert client.get("/work_orders/api/bulk-payments/customers").status_code == 403


def test_mobile_labor_rates_stripped(client, mech_seed):
    login_mechanic(client)
    items = client.get("/api/mobile/labor_rates").get_json()["items"]
    assert items
    assert all("hourly_rate" not in r for r in items)
    assert all(r.get("code") for r in items)

    login(client)
    items = client.get("/api/mobile/labor_rates").get_json()["items"]
    assert any("hourly_rate" in r for r in items)


def test_mobile_wo_list_stripped(client, mech_seed):
    login_mechanic(client)
    _create_wo_as_mechanic(client, mech_seed, description="List strip test")
    data = client.get("/api/mobile/work_orders").get_json()
    assert data["ok"] is True
    assert data["items"]
    for item in data["items"]:
        for key in ("grand_total", "labor_total", "parts_total", "paid_amount", "balance"):
            assert key not in item
    assert data["totals"] == {}


# ── mechanic create: автоцены + форс статуса ────────────────────────


def test_mechanic_create_autofills_prices_and_forces_in_progress(client, mech_seed, mongo):
    login_mechanic(client)
    stock_before = mongo[SHOP_A_DB].parts.find_one({"_id": mech_seed["part"]["_id"]})["in_stock"]

    data = _create_wo_as_mechanic(client, mech_seed, description="Autofill test")
    assert data["status"] == "in_progress"
    assert "grand_total" not in data

    wo = mongo[SHOP_A_DB].work_orders.find_one({"wo_number": data["wo_number"]})
    assert wo["status"] == "in_progress"
    block = wo["labors"][0]
    assert block["labor_id"]
    part_line = block["parts"][0]
    assert float(part_line["price"]) == 99.5   # selling_price из каталога
    assert float(part_line["cost"]) == 40.0    # average_cost
    assert wo["totals"]["grand_total"] == pytest.approx(199.0)

    stock_after = mongo[SHOP_A_DB].parts.find_one({"_id": mech_seed["part"]["_id"]})["in_stock"]
    assert stock_after == stock_before - 2


def test_mechanic_create_ignores_client_prices_and_status(client, mech_seed, mongo):
    login_mechanic(client)
    resp = _post_json(client, "/work_orders/api/mechanic/work_orders", {
        "customer_id": str(mech_seed["customer"]["_id"]),
        "unit_id": str(mech_seed["unit"]["_id"]),
        "allow_duplicate_unit_wo": True,
        "status": "open",
        "labors": [{
            "description": "Price injection attempt",
            "hours": "10",
            "rate_code": "standard",
            "parts": [{
                "part_id": str(mech_seed["part"]["_id"]),
                "qty": 1,
                "price": 1.0,
                "cost": 0.5,
            }],
        }],
    })
    data = resp.get_json()
    assert data["status"] == "in_progress"
    wo = mongo[SHOP_A_DB].work_orders.find_one({"wo_number": data["wo_number"]})
    part_line = wo["labors"][0]["parts"][0]
    assert float(part_line["price"]) == 99.5
    assert wo["labors"][0]["labor"]["hours"] == ""  # клиентские hours игнорируются


# ── mechanic update: merge по labor_id ──────────────────────────────


def test_mechanic_update_preserves_manager_fields(client, mech_seed, mongo):
    shop_db = mongo[SHOP_A_DB]
    # Менеджерский WO: часы, ставка, вручную поправленная цена парта.
    labor_id = str(ObjectId())
    wo_doc = {
        "shop_id": mech_seed["customer"]["shop_id"],
        "tenant_id": mech_seed["customer"]["tenant_id"],
        "wo_number": 900001,
        "customer_id": mech_seed["customer"]["_id"],
        "unit_id": mech_seed["unit"]["_id"],
        "status": "open",
        "labors": [{
            "labor_id": labor_id,
            "labor": {
                "description": "Manager job",
                "hours": "2",
                "rate_code": "standard",
                "hourly_rate": 100.0,
                "assigned_mechanics": [],
                "issue_description": "",
            },
            "parts": [{
                "part_id": str(mech_seed["part"]["_id"]),
                "part_number": "MECH-BRAKE-01",
                "description": "Brake pad set",
                "one_time_part": False,
                "qty": "1",
                "cost": "40",
                "price": "120",   # менеджер поднял цену вручную
                "core_charge": "",
                "misc_charge": "",
                "misc_charge_description": "",
            }],
        }],
        "totals": {"labors": [{"labor": 200.0}], "labor_total": 200.0, "sales_tax_rate": 0, "is_taxable": False},
        "is_active": True,
        "created_at": _now(),
        "updated_at": _now(),
    }
    shop_db.work_orders.insert_one(wo_doc)

    login_mechanic(client)
    resp = _post_json(
        client,
        f"/work_orders/api/mechanic/work_orders/{wo_doc['_id']}",
        {"unit_mileage": 100000, "labors": [{
            "labor_id": labor_id,
            "description": "Manager job — done",
            "parts": [
                # существующий парт: механик меняет qty
                {"part_id": str(mech_seed["part"]["_id"]), "qty": 3},
            ],
        }]},
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert resp.get_json()["status"] == "in_progress"

    wo = shop_db.work_orders.find_one({"_id": wo_doc["_id"]})
    assert wo["status"] == "in_progress"
    block = wo["labors"][0]
    assert block["labor_id"] == labor_id
    assert block["labor"]["hours"] == "2"                 # менеджерские часы сохранены
    assert block["labor"]["rate_code"] == "standard"
    assert block["labor"]["description"] == "Manager job — done"
    part_line = block["parts"][0]
    assert float(part_line["price"]) == 120.0             # менеджерская цена сохранена
    assert int(float(part_line["qty"])) == 3              # qty обновлён механиком


def test_mechanic_update_rejects_paid(client, mech_seed, mongo):
    shop_db = mongo[SHOP_A_DB]
    wo_doc = {
        "shop_id": mech_seed["customer"]["shop_id"],
        "wo_number": 900002,
        "customer_id": mech_seed["customer"]["_id"],
        "unit_id": mech_seed["unit"]["_id"],
        "status": "paid",
        "labors": [],
        "is_active": True,
        "created_at": _now(),
    }
    shop_db.work_orders.insert_one(wo_doc)

    login_mechanic(client)
    resp = _post_json(
        client,
        f"/work_orders/api/mechanic/work_orders/{wo_doc['_id']}",
        {"labors": [{"description": "x", "parts": []}]},
    )
    assert resp.status_code == 400
    assert resp.get_json()["error"] == "paid_cannot_edit"


# ── форс in_progress на существующих эндпоинтах ─────────────────────


def test_web_update_forces_in_progress_for_mechanic(client, mech_seed, mongo):
    """Механик на офисном эндпоинте сохраняет как на своей странице: статус
    in_progress, деньги/часы/назначения из формы не принимаются, строка с
    labor_id (как её отдаёт GET деталей механика) не дублируется."""
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Force status test")
    wo_id = data["id"]
    details = client.get(f"/work_orders/api/mechanic/work_orders/{wo_id}").get_json()
    labor = details["labors"][0]
    before = mongo[SHOP_A_DB].work_orders.find_one({"_id": ObjectId(wo_id)})

    resp = _post_json(client, f"/work_orders/api/work_orders/{wo_id}/update", {
        "labors": [{"labor_id": labor["labor_id"], "labor_description": "Force status test",
                    "labor_hours": 9, "labor_rate_code": "standard", "labor_full_total": 9999,
                    "assigned_mechanics": [], "issue_description": "",
                    "parts": [{"part_id": p["part_id"], "part_number": p["part_number"],
                               "description": p["description"], "qty": p["qty"], "price": 0.01,
                               "cost": 0.01} for p in labor["parts"]]}],
        "totals": {"labor": 9999, "grand_total": 9999},
        "save_status": "open",
    })
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert resp.get_json()["status"] == "in_progress"

    wo = mongo[SHOP_A_DB].work_orders.find_one({"_id": ObjectId(wo_id)})
    assert wo["status"] == "in_progress"
    assert len(wo["labors"]) == 1
    assert wo["labors"][0]["labor"]["hours"] == before["labors"][0]["labor"]["hours"]   # часы не его
    assert wo["labors"][0]["parts"][0]["price"] == before["labors"][0]["parts"][0]["price"]
    assert wo["totals"]["grand_total"] == before["totals"]["grand_total"]
    assert "grand_total" not in resp.get_json()                                       # без денег в ответе


def test_status_endpoint_restricted_for_mechanic(client, mech_seed, mongo):
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Status endpoint test")
    wo_id = data["id"]

    resp = _post_json(client, f"/work_orders/api/work_orders/{wo_id}/status", {"status": "open"})
    assert resp.status_code == 403
    assert resp.get_json()["error"] == "forbidden_status"

    resp = _post_json(client, f"/work_orders/api/work_orders/{wo_id}/status", {"status": "in_progress"})
    assert resp.status_code == 200

    # paid WO нельзя трогать: иначе delete_many снёс бы платежи.
    shop_db = mongo[SHOP_A_DB]
    shop_db.work_orders.update_one({"_id": ObjectId(wo_id)}, {"$set": {"status": "paid"}})
    payment_id = shop_db.work_order_payments.insert_one({
        "shop_id": mech_seed["customer"]["shop_id"],
        "work_order_id": ObjectId(wo_id),
        "amount": 100.0, "is_active": True, "created_at": _now(),
    }).inserted_id

    resp = _post_json(client, f"/work_orders/api/work_orders/{wo_id}/status", {"status": "in_progress"})
    assert resp.status_code == 403
    assert shop_db.work_order_payments.find_one({"_id": payment_id}) is not None


def test_mobile_edit_forces_in_progress_for_mechanic(client, mech_seed, mongo):
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Mobile force test")
    wo_id = data["id"]

    resp = _post_json(client, f"/api/mobile/work_orders/{wo_id}", {
        "status": "open",
        "unit_mileage": 100000,
        "labors": [{"labor_id": "", "description": "Mobile force test", "parts": []}],
    })
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert resp.get_json()["status"] == "in_progress"


# ── таймеры ─────────────────────────────────────────────────────────


def test_timer_start_stop_and_auto_switch(client, mech_seed, mongo):
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Timer test A")
    wo_id = data["id"]
    shop_db = mongo[SHOP_A_DB]
    wo = shop_db.work_orders.find_one({"_id": ObjectId(wo_id)})
    labor_id = wo["labors"][0]["labor_id"]

    # старт
    resp = _post_json(client, "/work_orders/api/mechanic/timers/start",
                      {"work_order_id": wo_id, "labor_id": labor_id})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body["timer"]["labor_id"] == labor_id
    assert body["stopped_previous"] is None
    assert body["time_summary"][labor_id]["my_running"] is True

    log = shop_db.wo_time_logs.find_one({"labor_id": labor_id, "stopped_at": None})
    assert log is not None
    assert log["user_name"] == "Mike Wrench"

    # второй WO: старт авто-стопит первый
    data2 = _create_wo_as_mechanic(client, mech_seed, description="Timer test B")
    wo2 = shop_db.work_orders.find_one({"_id": ObjectId(data2["id"])})
    labor2_id = wo2["labors"][0]["labor_id"]

    resp = _post_json(client, "/work_orders/api/mechanic/timers/start",
                      {"work_order_id": data2["id"], "labor_id": labor2_id})
    body = resp.get_json()
    assert body["stopped_previous"] is not None
    assert body["stopped_previous"]["labor_id"] == labor_id

    prev = shop_db.wo_time_logs.find_one({"labor_id": labor_id})
    assert prev["stopped_at"] is not None
    assert prev["stop_source"] == "auto_switch"
    assert prev["seconds"] >= 0

    # current
    resp = client.get("/work_orders/api/mechanic/timers/current")
    timer = resp.get_json()["timer"]
    assert timer is not None and timer["labor_id"] == labor2_id

    # стоп
    resp = _post_json(client, "/work_orders/api/mechanic/timers/stop", {})
    assert resp.status_code == 200
    assert resp.get_json()["timer"]["seconds"] >= 0

    resp = _post_json(client, "/work_orders/api/mechanic/timers/stop", {})
    assert resp.status_code == 400
    assert resp.get_json()["error"] == "no_running_timer"


def test_timer_start_flips_status_to_in_progress(client, mech_seed, mongo):
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Timer status flip")
    shop_db = mongo[SHOP_A_DB]
    shop_db.work_orders.update_one({"_id": ObjectId(data["id"])}, {"$set": {"status": "open"}})
    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    labor_id = wo["labors"][0]["labor_id"]

    _post_json(client, "/work_orders/api/mechanic/timers/start",
               {"work_order_id": data["id"], "labor_id": labor_id})
    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    assert wo["status"] == "in_progress"

    _post_json(client, "/work_orders/api/mechanic/timers/stop", {})


def test_timer_start_foreign_shop_wo_404(client, mech_seed, mongo):
    # WO чужого магазина (shop B) недоступен — изоляция тенантов.
    foreign_wo = {
        "_id": ObjectId(),
        "shop_id": ObjectId(),
        "wo_number": 900010,
        "status": "open",
        "labors": [{"labor_id": str(ObjectId()), "labor": {}, "parts": []}],
        "is_active": True,
    }
    mongo["roobico_test_shop_b"].work_orders.insert_one(foreign_wo)

    login_mechanic(client)
    resp = _post_json(client, "/work_orders/api/mechanic/timers/start", {
        "work_order_id": str(foreign_wo["_id"]),
        "labor_id": foreign_wo["labors"][0]["labor_id"],
    })
    assert resp.status_code == 404


# ── labor_id / детали механика ──────────────────────────────────────


def test_mechanic_details_lazy_persists_labor_ids(client, mech_seed, mongo):
    shop_db = mongo[SHOP_A_DB]
    wo_doc = {
        "shop_id": mech_seed["customer"]["shop_id"],
        "wo_number": 900003,
        "customer_id": mech_seed["customer"]["_id"],
        "unit_id": mech_seed["unit"]["_id"],
        "status": "open",
        "labors": [{  # легаси-блок без labor_id
            "labor": {"description": "Legacy job", "hours": "1", "rate_code": "standard"},
            "parts": [],
        }],
        "is_active": True,
        "created_at": _now(),
    }
    shop_db.work_orders.insert_one(wo_doc)

    login_mechanic(client)
    resp = client.get(f"/work_orders/api/mechanic/work_orders/{wo_doc['_id']}")
    assert resp.status_code == 200
    body = resp.get_json()
    labor = body["labors"][0]
    assert labor["labor_id"]
    # без денег и часов
    assert "hours" not in labor and "price" not in str(body)

    persisted = shop_db.work_orders.find_one({"_id": wo_doc["_id"]})
    assert persisted["labors"][0]["labor_id"] == labor["labor_id"]


def test_mobile_details_mechanic_shape(client, mech_seed):
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Mobile shape test")
    resp = client.get(f"/api/mobile/work_orders/{data['id']}")
    body = resp.get_json()
    assert body["ok"] is True
    assert "t" not in body                       # нет тоталов
    assert "raw_labors" not in body
    assert body["labors"][0]["labor_id"]
    assert "price" not in str(body)


def test_mobile_details_owner_keeps_full_shape(client, mech_seed):
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Owner shape test")

    login(client)
    body = client.get(f"/api/mobile/work_orders/{data['id']}").get_json()
    assert "t" in body and "raw_labors" in body
    assert body["raw_labors"][0]["labor_id"]


def test_normalize_saved_labors_keeps_labor_id(app):
    from app.blueprints.work_orders.services.totals import normalize_saved_labors

    with app.app_context():
        out = normalize_saved_labors([
            {"labor_id": "abc123", "labor": {"description": "keep"}, "parts": []},
            {"labor": {"description": "generate"}, "parts": []},
        ])
    assert out[0]["labor_id"] == "abc123"
    assert out[1]["labor_id"]


# ── менеджерская сторона ────────────────────────────────────────────


def test_manager_details_page_contains_time_summary(client, mech_seed, mongo):
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Tracked display test")
    wo = mongo[SHOP_A_DB].work_orders.find_one({"_id": ObjectId(data["id"])})
    labor_id = wo["labors"][0]["labor_id"]
    _post_json(client, "/work_orders/api/mechanic/timers/start",
               {"work_order_id": data["id"], "labor_id": labor_id})
    _post_json(client, "/work_orders/api/mechanic/timers/stop", {})

    login(client)
    resp = client.get(f"/work_orders/details?work_order_id={data['id']}")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "woTimeSummary" in html
    assert labor_id in html


def test_mechanic_hours_report_includes_tracked(app, client, mech_seed, mongo):
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Report tracked test")
    wo = mongo[SHOP_A_DB].work_orders.find_one({"_id": ObjectId(data["id"])})
    labor_id = wo["labors"][0]["labor_id"]
    _post_json(client, "/work_orders/api/mechanic/timers/start",
               {"work_order_id": data["id"], "labor_id": labor_id})
    _post_json(client, "/work_orders/api/mechanic/timers/stop", {})
    # Лог с ненулевой длительностью для проверки суммирования.
    mongo[SHOP_A_DB].wo_time_logs.update_many(
        {"labor_id": labor_id}, {"$set": {"seconds": 3600}}
    )

    from app.blueprints.reports.audit.routes import _report_mechanic_hours

    with app.app_context():
        report = _report_mechanic_hours(
            mongo[SHOP_A_DB], {"_id": mech_seed["customer"]["shop_id"]}, {}, chart_bucket="month"
        )

    assert "total_tracked_hours" in report["summary"]
    tracked_rows = [r for r in report["rows"] if r.get("tracked_hours", 0) > 0]
    assert tracked_rows, "mechanic tracked hours should appear in report"
    assert tracked_rows[0]["tracked_hours"] >= 1.0


# ── синк дефолтных ролей ────────────────────────────────────────────


def test_sync_default_roles_additive_and_idempotent(mongo):
    from app.scripts.sync_default_roles import sync_tenant_roles

    tdb = mongo["roobico_test_role_sync"]
    tdb.roles.delete_many({})
    tdb.roles.insert_many([
        {"key": "mechanic", "is_system": True,
         "permissions": ["calendar.view", "work_orders.view", "attachments.view"]},
        {"key": "viewer", "is_system": True, "permissions": ["work_orders.view"]},
        {"key": "custom_role", "is_system": False, "permissions": ["work_orders.view"]},
    ])

    changes = sync_tenant_roles(tdb)
    changed_keys = {k for k, _ in changes}
    assert "mechanic" in changed_keys and "viewer" in changed_keys

    mech = tdb.roles.find_one({"key": "mechanic"})
    assert "work_orders.create" in mech["permissions"]
    assert "attachments.upload" in mech["permissions"]
    assert "calendar.view" in mech["permissions"]  # ничего не удалено

    viewer = tdb.roles.find_one({"key": "viewer"})
    assert "work_orders.view_costs" in viewer["permissions"]

    # Кастомная роль: GRANT_ALL_ROLES (дефолтно-включённые права) плюс точные
    # ключи, которые подразумевал широкий (work_orders.view → export_pdf);
    # дефолты системных ролей её не касаются.
    from app.scripts.sync_default_roles import GRANT_ALL_ROLES
    custom = tdb.roles.find_one({"key": "custom_role"})
    assert set(custom["permissions"]) == {"work_orders.view", "work_orders.export_pdf"} | set(GRANT_ALL_ROLES)
    assert "work_orders.view_costs" not in custom["permissions"]

    # Повторный запуск — ничего не меняет.
    assert sync_tenant_roles(tdb) == []

    # идемпотентность
    assert sync_tenant_roles(tdb) == []
    tdb.client.drop_database("roobico_test_role_sync")


# ── несколько механиков на одной работе + «сейчас в работе» ─────────

MECHANIC2_EMAIL = "mechanic2@test.local"


@pytest.fixture(scope="module")
def second_mechanic(app, seed, mech_seed, mongo):
    master = mongo["roobico_test_master"]
    user = {
        "_id": ObjectId(),
        "email": MECHANIC2_EMAIL,
        "password_hash": generate_password_hash(MECHANIC_PASSWORD),
        "first_name": "Bob",
        "last_name": "Torque",
        "is_active": True,
        "tenant_id": seed["tenant_a"]["_id"],
        "shop_ids": [str(seed["shop_a"]["_id"])],
        "role": "mechanic",
        "created_at": _now(),
    }
    master.users.insert_one(user)
    return user


def test_two_mechanics_same_labor_and_active_list(app, client, mech_seed, second_mechanic, mongo):
    shop_db = mongo[SHOP_A_DB]

    # Первый механик стартует таймер.
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Team job")
    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    labor_id = wo["labors"][0]["labor_id"]
    resp = _post_json(client, "/work_orders/api/mechanic/timers/start",
                      {"work_order_id": data["id"], "labor_id": labor_id})
    assert resp.status_code == 200

    # Второй механик стартует таймер на ТОЙ ЖЕ работе — таймер первого
    # не трогается, оба идут параллельно.
    client2 = app.test_client()
    login(client2, email=MECHANIC2_EMAIL, password=MECHANIC_PASSWORD)
    token2 = get_csrf_token(client2)
    resp = client2.post("/work_orders/api/mechanic/timers/start",
                        json={"work_order_id": data["id"], "labor_id": labor_id},
                        headers={"X-CSRFToken": token2})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["stopped_previous"] is None  # чужой таймер не остановлен

    bucket = body["time_summary"][labor_id]
    assert bucket["my_running"] is True
    assert len(bucket["running_users"]) == 2
    names = {u["user_name"] for u in bucket["running_users"]}
    assert names == {"Mike Wrench", "Bob Torque"}
    mine_flags = {u["user_name"]: u["mine"] for u in bucket["running_users"]}
    assert mine_flags["Bob Torque"] is True and mine_flags["Mike Wrench"] is False

    running_logs = list(shop_db.wo_time_logs.find({"labor_id": labor_id, "stopped_at": None}))
    assert len(running_logs) == 2

    # «Сейчас в работе»: оба таймера видны в active-списке.
    resp = client.get("/work_orders/api/mechanic/timers/active")
    items = [i for i in resp.get_json()["items"] if i["labor_id"] == labor_id]
    assert len(items) == 2
    by_name = {i["user_name"]: i for i in items}
    assert by_name["Mike Wrench"]["mine"] is True      # для первого клиента
    assert by_name["Bob Torque"]["mine"] is False
    assert by_name["Mike Wrench"]["wo_number"] == data["wo_number"]
    assert by_name["Mike Wrench"]["labor_description"] == "Team job"

    # Работа по частям: первый стопает и стартует снова — сессии копятся.
    _post_json(client, "/work_orders/api/mechanic/timers/stop", {})
    shop_db.wo_time_logs.update_one(
        {"labor_id": labor_id, "user_id": mech_seed["user"]["_id"], "stopped_at": {"$ne": None}},
        {"$set": {"seconds": 600}},
    )
    resp = _post_json(client, "/work_orders/api/mechanic/timers/start",
                      {"work_order_id": data["id"], "labor_id": labor_id})
    bucket = resp.get_json()["time_summary"][labor_id]
    assert bucket["completed_seconds"] == 600          # завершённая сессия в базе
    assert len(bucket["running_users"]) == 2           # обе идущие: моя новая + Bob

    # cleanup: стопаем оба
    _post_json(client, "/work_orders/api/mechanic/timers/stop", {})
    client2.post("/work_orders/api/mechanic/timers/stop", json={},
                 headers={"X-CSRFToken": token2})


# ── пресеты и создание юнита механиком ──────────────────────────────


def test_preset_detail_stripped_for_mechanic(client, mech_seed, mongo):
    shop_db = mongo[SHOP_A_DB]
    preset_id = shop_db.wo_presets.insert_one({
        "shop_id": mech_seed["customer"]["shop_id"],
        "name": "Brake service",
        "description": "Full brake job",
        "labor_hours": 2,
        "labor_rate_code": "standard",
        "parts": [{
            "part_id": str(mech_seed["part"]["_id"]),
            "part_number": "MECH-BRAKE-01",
            "description": "Brake pad set",
            "qty": 2,
            "cost": 40.0,
            "price": 99.5,
        }],
        "is_active": True,
        "created_at": _now(),
    }).inserted_id

    login_mechanic(client)
    presets = client.get("/work_orders/api/presets").get_json()
    assert any(p["id"] == str(preset_id) for p in presets)

    body = client.get(f"/work_orders/api/presets/{preset_id}").get_json()
    assert body["name"] == "Brake service"
    part = body["parts"][0]
    for key in ("cost", "price", "core_cost", "core_has_charge", "misc_charges"):
        assert key not in part
    assert part["part_number"] == "MECH-BRAKE-01"
    assert part["qty"] == 2

    # Владелец видит цены как раньше.
    login(client)
    body = client.get(f"/work_orders/api/presets/{preset_id}").get_json()
    assert body["parts"][0]["cost"] == 40.0
    assert body["parts"][0]["price"] == 99.5


def test_mechanic_can_create_unit(client, mech_seed, mongo):
    login_mechanic(client)
    resp = _post_json(client, "/api/mobile/units", {
        "customer_id": str(mech_seed["customer"]["_id"]),
        "unit_number": "M-NEW-7",
        "vin": "NEWVIN0000000007",
        "make": "Ford",
        "model": "F-350",
        "year": 2024,
    })
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body["ok"] is True and body["id"]

    unit = mongo[SHOP_A_DB].units.find_one({"_id": ObjectId(body["id"])})
    assert unit["unit_number"] == "M-NEW-7"
    assert unit["customer_id"] == mech_seed["customer"]["_id"]
    assert unit["shop_id"] == mech_seed["customer"]["shop_id"]
    assert unit.get("search_terms")


def test_wo_pdf_forbidden_for_mechanic(client, mech_seed):
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="PDF test")
    resp = client.get(f"/work_orders/api/work_orders/{data['id']}/download-pdf")
    assert resp.status_code == 403


# ── форма WO: клиенты и юниты доступны механику ─────────────────────


def test_mechanic_can_load_wo_form_customers_and_units(client, mech_seed):
    """Пикеры формы WO ходят в /work_orders/api/* (work_orders.view/create),
    а не в /api/mobile/customers (customers.view, которого у механика нет)."""
    login_mechanic(client)

    resp = client.get("/work_orders/api/customers")
    assert resp.status_code == 200
    ids = [c["id"] for c in resp.get_json()["customers"]]
    assert str(mech_seed["customer"]["_id"]) in ids

    resp = client.get(f"/work_orders/api/units?customer_id={mech_seed['customer']['_id']}")
    assert resp.status_code == 200
    ids = [u["id"] for u in resp.get_json()["items"]]
    assert str(mech_seed["unit"]["_id"]) in ids

    # Сам список клиентов (вкладка Customers) механику по-прежнему закрыт.
    assert client.get("/api/mobile/customers").status_code == 403


# ── mechanic_done: In Progress / Done для менеджера ─────────────────


def _wo_update_payload(mech_seed, labor_id, description, extra=None):
    # Пробег обязателен для сохранений механика — по умолчанию шлём известный.
    payload = {
        "labors": [{
            "labor_id": labor_id,
            "description": description,
            "parts": [{"part_id": str(mech_seed["part"]["_id"]), "qty": 2}],
        }],
        "unit_mileage": 100000,
    }
    payload.update(extra or {})
    return payload


def _deactivate_wos(mongo, *wo_ids):
    """Убираем созданные WO из списков, чтобы не сдвигать пагинацию других тестов."""
    mongo[SHOP_A_DB].work_orders.update_many(
        {"_id": {"$in": [ObjectId(x) for x in wo_ids]}},
        {"$set": {"is_active": False}},
    )


def test_mechanic_save_done_flag(client, mech_seed, mongo):
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Done flag")
    shop_db = mongo[SHOP_A_DB]

    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    assert wo["status"] == "in_progress"
    assert wo.get("mechanic_done") is False

    labor_id = wo["labors"][0]["labor_id"]

    # «Done»: статус НЕ меняется (менеджер ещё должен утвердить), флаг ставится.
    resp = _post_json(
        client,
        f"/work_orders/api/mechanic/work_orders/{data['id']}",
        _wo_update_payload(mech_seed, labor_id, "Done flag", {"mechanic_state": "done"}),
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    assert wo["status"] == "in_progress"
    assert wo["mechanic_done"] is True
    assert wo["mechanic_done_at"] is not None
    assert wo["mechanic_done_by"] == mech_seed["user"]["_id"]

    # Обычное сохранение сбрасывает флаг — механик снова в работе.
    resp = _post_json(
        client,
        f"/work_orders/api/mechanic/work_orders/{data['id']}",
        _wo_update_payload(mech_seed, labor_id, "Done flag"),
    )
    assert resp.status_code == 200
    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    assert wo["mechanic_done"] is False
    assert wo["mechanic_done_at"] is None
    _deactivate_wos(mongo, data["id"])


def test_mobile_wo_save_sets_done_flag(client, mech_seed, mongo):
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Mobile done")
    shop_db = mongo[SHOP_A_DB]
    labor_id = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})["labors"][0]["labor_id"]

    resp = _post_json(
        client,
        f"/api/mobile/work_orders/{data['id']}",
        _wo_update_payload(mech_seed, labor_id, "Mobile done", {"mechanic_state": "done"}),
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    assert wo["status"] == "in_progress"
    assert wo["mechanic_done"] is True
    _deactivate_wos(mongo, data["id"])


def test_mechanic_save_moves_work_order_date_to_today(client, mech_seed, mongo):
    """Дата WO (дата инвойса) = день последнего сохранения механиком, в котором
    он что-то реально поменял (веб механик-режим и мобилка). Значение — полночь
    по времени магазина, как у даты из офиса; повторные сохранения в тот же
    день поле не трогают. Пустой автосейв (как при открытии WO в приложении)
    и менеджерское сохранение дату не двигают."""
    from zoneinfo import ZoneInfo

    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Date follows save")
    shop_db = mongo[SHOP_A_DB]
    wo_id = ObjectId(data["id"])
    labor_id = shop_db.work_orders.find_one({"_id": wo_id})["labors"][0]["labor_id"]
    tz = ZoneInfo("America/Chicago")  # тестовый магазин без timezone_location
    old_date = datetime.now(timezone.utc) - timedelta(days=10)

    def _saved():
        return shop_db.work_orders.find_one({"_id": wo_id})["work_order_date"].replace(tzinfo=timezone.utc)

    # Создание механиком: сразу полночь сегодняшнего дня по магазину.
    created_local = _saved().astimezone(tz)
    assert created_local.date() == datetime.now(tz).date() and created_local.hour == 0 and created_local.minute == 0

    urls = (f"/work_orders/api/mechanic/work_orders/{data['id']}", f"/api/mobile/work_orders/{data['id']}")
    for i, url in enumerate(urls):
        shop_db.work_orders.update_one({"_id": wo_id}, {"$set": {"work_order_date": old_date}})
        # Пустой автосейв (payload = то, что уже сохранено, пробег — как у юнита,
        # так приложение делает при открытии) — дата остаётся старой.
        current = shop_db.work_orders.find_one({"_id": wo_id})["labors"][0]["labor"]["description"]
        unit_mileage = (shop_db.units.find_one({"_id": mech_seed["unit"]["_id"]}) or {}).get("mileage")
        shop_db.work_orders.update_one({"_id": wo_id}, {"$unset": {"mileage": ""}})
        echo = {"unit_mileage": unit_mileage} if unit_mileage is not None else {}
        resp = _post_json(client, url, _wo_update_payload(mech_seed, labor_id, current, echo))
        assert resp.status_code == 200, resp.get_data(as_text=True)
        assert abs((_saved() - old_date).total_seconds()) < 1, url
        # Реально новый пробег — это правка.
        resp = _post_json(client, url, _wo_update_payload(mech_seed, labor_id, current, {"unit_mileage": 777001 + i}))
        assert resp.status_code == 200, resp.get_data(as_text=True)
        assert _saved().astimezone(tz).date() == datetime.now(tz).date(), url
        shop_db.work_orders.update_one({"_id": wo_id}, {"$set": {"work_order_date": old_date}})
        # Реальная правка — дата = сегодня по магазину, полночь.
        resp = _post_json(client, url, _wo_update_payload(mech_seed, labor_id, f"Date follows save {i}"))
        assert resp.status_code == 200, resp.get_data(as_text=True)
        stamped = _saved()
        local = stamped.astimezone(tz)
        assert local.date() == datetime.now(tz).date() and local.hour == 0 and local.minute == 0, (url, stamped)
        # Ещё одна правка в тот же день — значение то же самое (поле не перезаписывается).
        resp = _post_json(client, url, _wo_update_payload(mech_seed, labor_id, f"Date follows save {i} again"))
        assert resp.status_code == 200
        assert _saved() == stamped
        # Done впервые — тоже «реальное» сохранение.
        shop_db.work_orders.update_one({"_id": wo_id}, {"$set": {"work_order_date": old_date}})
        resp = _post_json(client, url, _wo_update_payload(mech_seed, labor_id, f"Date follows save {i} again", {"mechanic_state": "done"}))
        assert resp.status_code == 200
        assert _saved().astimezone(tz).date() == datetime.now(tz).date(), url

    # Менеджер (owner) сохраняет через оба эндпоинта — дата остаётся его.
    assert login(client).status_code == 302
    for i, url in enumerate(urls):
        shop_db.work_orders.update_one({"_id": wo_id}, {"$set": {"work_order_date": old_date}})
        resp = _post_json(client, url, _wo_update_payload(mech_seed, labor_id, f"Manager edit {i}"))
        assert resp.status_code == 200, resp.get_data(as_text=True)
        assert abs((_saved() - old_date).total_seconds()) < 1, url
    _deactivate_wos(mongo, data["id"])


def test_timer_start_resets_done_and_forces_in_progress(client, mech_seed, mongo):
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Timer resets done")
    shop_db = mongo[SHOP_A_DB]
    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    labor_id = wo["labors"][0]["labor_id"]

    shop_db.work_orders.update_one(
        {"_id": wo["_id"]}, {"$set": {"mechanic_done": True, "status": "open"}}
    )

    resp = _post_json(client, "/work_orders/api/mechanic/timers/start", {
        "work_order_id": data["id"], "labor_id": labor_id,
    })
    assert resp.status_code == 200, resp.get_data(as_text=True)

    wo = shop_db.work_orders.find_one({"_id": wo["_id"]})
    assert wo["status"] == "in_progress"
    assert wo["mechanic_done"] is False

    _post_json(client, "/work_orders/api/mechanic/timers/stop", {})
    _deactivate_wos(mongo, data["id"])


def test_manager_list_shows_working_now_and_done(client, mech_seed, mongo):
    login_mechanic(client)
    d1 = _create_wo_as_mechanic(client, mech_seed, description="List working now")
    d2 = _create_wo_as_mechanic(client, mech_seed, description="List mechanic done")
    shop_db = mongo[SHOP_A_DB]

    labor1 = shop_db.work_orders.find_one({"_id": ObjectId(d1["id"])})["labors"][0]["labor_id"]
    resp = _post_json(client, "/work_orders/api/mechanic/timers/start", {
        "work_order_id": d1["id"], "labor_id": labor1,
    })
    assert resp.status_code == 200

    labor2 = shop_db.work_orders.find_one({"_id": ObjectId(d2["id"])})["labors"][0]["labor_id"]
    resp = _post_json(
        client,
        f"/work_orders/api/mechanic/work_orders/{d2['id']}",
        _wo_update_payload(mech_seed, labor2, "List mechanic done", {"mechanic_state": "done"}),
    )
    assert resp.status_code == 200

    # Менеджер (owner) видит в списке имя работающего и бейдж done.
    login(client)
    rows = {r["id"]: r for r in client.get("/api/mobile/work_orders").get_json()["items"]}
    assert "Mike Wrench" in rows[d1["id"]]["working_now"]
    assert rows[d1["id"]]["mechanic_done"] is False
    assert rows[d2["id"]]["mechanic_done"] is True
    assert rows[d2["id"]]["working_now"] == []

    # cleanup: остановить таймер механика
    login_mechanic(client)
    _post_json(client, "/work_orders/api/mechanic/timers/stop", {})
    _deactivate_wos(mongo, d1["id"], d2["id"])


def test_details_page_flags_mechanic_done_for_confirm_mode(client, mech_seed, mongo):
    """Детали WO у менеджера: done-WO открывается с mechanic_done=true в JSON
    (фронт сразу включает режим правки с кнопкой Confirm), обычный — false."""
    login_mechanic(client)
    d1 = _create_wo_as_mechanic(client, mech_seed, description="Confirm mode done")
    d2 = _create_wo_as_mechanic(client, mech_seed, description="Confirm mode plain")
    shop_db = mongo[SHOP_A_DB]

    labor1 = shop_db.work_orders.find_one({"_id": ObjectId(d1["id"])})["labors"][0]["labor_id"]
    resp = _post_json(
        client,
        f"/work_orders/api/mechanic/work_orders/{d1['id']}",
        _wo_update_payload(mech_seed, labor1, "Confirm mode done", {"mechanic_state": "done"}),
    )
    assert resp.status_code == 200

    login(client)
    html = client.get(f"/work_orders/details?work_order_id={d1['id']}").get_data(as_text=True)
    assert '"mechanic_done": true' in html

    html = client.get(f"/work_orders/details?work_order_id={d2['id']}").get_data(as_text=True)
    assert '"mechanic_done": false' in html

    _deactivate_wos(mongo, d1["id"], d2["id"])


def test_in_work_block_only_taken_not_done(client, mech_seed, mongo):
    """Закреплённый блок «In Work»: WO в работе попадает, done-WO — нет."""
    from app.blueprints.work_orders.services.listing import get_in_work_orders

    login_mechanic(client)
    d1 = _create_wo_as_mechanic(client, mech_seed, description="In work block")
    d2 = _create_wo_as_mechanic(client, mech_seed, description="In work block done")
    shop_db = mongo[SHOP_A_DB]

    labor2 = shop_db.work_orders.find_one({"_id": ObjectId(d2["id"])})["labors"][0]["labor_id"]
    resp = _post_json(
        client,
        f"/work_orders/api/mechanic/work_orders/{d2['id']}",
        _wo_update_payload(mech_seed, labor2, "In work block done", {"mechanic_state": "done"}),
    )
    assert resp.status_code == 200

    ids = {r["id"] for r in get_in_work_orders(shop_db, mech_seed["customer"]["shop_id"])}
    assert d1["id"] in ids
    assert d2["id"] not in ids

    # Страница менеджера рендерит группу «In Work», WO из неё
    # не дублируется в основном списке ниже.
    login(client)
    resp = client.get("/work_orders")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "taken by mechanics, not marked done yet" in html
    d1_number = shop_db.work_orders.find_one({"_id": ObjectId(d1["id"])})["wo_number"]
    assert html.count(f'>{d1_number}</span>') == 1

    # Группа In Work игнорирует фильтр дат: WO с датой далеко в прошлом
    # всё равно виден, какой бы диапазон ни был выбран.
    from datetime import datetime, timezone
    shop_db.work_orders.update_one(
        {"_id": ObjectId(d1["id"])},
        {"$set": {"work_order_date": datetime(2020, 1, 1, tzinfo=timezone.utc)}},
    )
    html = client.get("/work_orders?date_preset=today").get_data(as_text=True)
    assert html.count(f'>{d1_number}</span>') == 1, "in-work WO виден вне диапазона дат"

    _deactivate_wos(mongo, d1["id"], d2["id"])


def _list_footer_totals(client, url="/work_orders?date_preset=all_time"):
    """Полоса тоталов внизу списка WO: (html страницы, {название: сумма})."""
    import re

    html = client.get(url).get_data(as_text=True)
    box = re.search(r'<div class="wo-totals-box".*?</div>', html, re.S)
    assert box, "полоса тоталов не отрисована"
    amounts = re.findall(r"(Labor|Parts|Tax|Total|Unpaid): <strong>\$([\d.]+)</strong>", box.group(0))
    return html, {name: float(value) for name, value in amounts}


def test_list_totals_skip_the_in_work_group(app, client, mech_seed, mongo):
    """Тоталы внизу списка не считают группу «In Work»: WO входит в сводку,
    только когда уходит из группы (механик нажал Done). Мобильный список
    группу не выделяет — там сводка по всему списку."""
    from app.blueprints.work_orders.services.listing import IN_WORK_FILTER, get_work_orders_list

    shop_db = mongo[SHOP_A_DB]
    shop_id = mech_seed["customer"]["shop_id"]
    customer_id = mech_seed["customer"]["_id"]

    login_mechanic(client)
    created = _create_wo_as_mechanic(client, mech_seed, description="Totals: still in work")
    wo_id = ObjectId(created["id"])
    wo = shop_db.work_orders.find_one({"_id": wo_id})
    grand = float(wo["totals"]["grand_total"])
    parts = float(wo["totals"]["parts_total"])
    assert grand > 0 and parts > 0
    assert wo["status"] == "in_progress" and not wo.get("mechanic_done")

    try:
        # Сервис: с выделенной группой сводка меньше ровно на in-work WO,
        # без неё (мобильный список) — прежняя, по всему списку.
        in_work_sum = sum(
            float((d.get("totals") or {}).get("grand_total") or 0)
            for d in shop_db.work_orders.find(
                {"shop_id": shop_id, "customer_id": customer_id, "is_active": True, **IN_WORK_FILTER}
            )
        )
        assert in_work_sum >= grand
        with app.test_request_context("/work_orders"):
            _rows, pagination, below_group = get_work_orders_list(
                shop_db, shop_id, 1, 100, customer_id=customer_id, exclude_in_work=True,
            )
            rows_all, _pg, whole_list = get_work_orders_list(shop_db, shop_id, 1, 100, customer_id=customer_id)
        assert created["id"] in {r["id"] for r in rows_all}
        assert created["id"] not in {r["id"] for r in _rows}
        for key in ("grand_total", "unpaid_total"):
            assert whole_list[key] - below_group[key] == pytest.approx(in_work_sum, abs=0.011), key
        # Сводка и счётчик «N total» описывают одни и те же WO.
        assert pagination["total"] == len(_rows)
        assert below_group["grand_total"] == pytest.approx(sum(r["grand_total"] for r in _rows), abs=0.011)

        # Страница менеджера: WO в группе — в тоталах его нет, есть подсказка.
        login(client)
        html, before = _list_footer_totals(client)
        assert "taken by mechanics, not marked done yet" in html
        assert 'title="Work orders in the In Work group above are not counted"' in html

        # Механик нажал Done — WO ушёл из группы вниз и вошёл в тоталы.
        login_mechanic(client)
        labor_id = wo["labors"][0]["labor_id"]
        resp = _post_json(
            client,
            f"/work_orders/api/mechanic/work_orders/{created['id']}",
            _wo_update_payload(mech_seed, labor_id, "Totals: still in work", {"mechanic_state": "done"}),
        )
        assert resp.status_code == 200, resp.get_data(as_text=True)
        done = shop_db.work_orders.find_one({"_id": wo_id})
        assert done["mechanic_done"] is True and done["status"] == "in_progress"
        grand, parts = float(done["totals"]["grand_total"]), float(done["totals"]["parts_total"])

        login(client)
        _html, after = _list_footer_totals(client)
        assert after["Total"] == pytest.approx(before["Total"] + grand, abs=0.011)
        assert after["Unpaid"] == pytest.approx(before["Unpaid"] + grand, abs=0.011)
        assert after["Parts"] == pytest.approx(before["Parts"] + parts, abs=0.011)

        # «Save In Progress» вернул WO в группу — из тоталов он снова выпал.
        shop_db.work_orders.update_one({"_id": wo_id}, {"$set": {"mechanic_done": False}})
        _html, back = _list_footer_totals(client)
        assert back["Total"] == pytest.approx(before["Total"], abs=0.011)
        assert back["Unpaid"] == pytest.approx(before["Unpaid"], abs=0.011)
    finally:
        _deactivate_wos(mongo, created["id"])


# ── customer_email и mechanic_done в механик-payload ────────────────


def test_mechanic_payload_customer_email_and_done(client, mech_seed, mongo):
    mongo[SHOP_A_DB].customers.update_one(
        {"_id": mech_seed["customer"]["_id"]},
        {"$set": {"email": "boss@fleet.local"}},
    )
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Email payload")

    body = client.get(f"/work_orders/api/mechanic/work_orders/{data['id']}").get_json()
    assert body["customer_email"] == "boss@fleet.local"
    assert body["mechanic_done"] is False
    _deactivate_wos(mongo, data["id"])


# ── авторизация клиентом: механик шлёт работу и весь WO ─────────────


def test_mechanic_sends_authorization(client, mech_seed, mongo, monkeypatch):
    import app.blueprints.work_orders.routes as wo_routes

    sent = []
    monkeypatch.setattr(wo_routes, "send_email", lambda *a, **k: sent.append(a))
    monkeypatch.setattr(wo_routes, "render_html_to_pdf", lambda html: b"")

    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Approval job")

    # Отдельная работа (scope=labor)
    resp = _post_json(client, f"/work_orders/api/work_orders/{data['id']}/send-authorization", {
        "email": "boss@fleet.local", "scope": "labor", "labor_index": 0,
    })
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert len(sent) == 1

    # Весь WO (scope=work_order)
    resp = _post_json(client, f"/work_orders/api/work_orders/{data['id']}/send-authorization", {
        "email": "boss@fleet.local", "scope": "work_order",
    })
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert len(sent) == 2

    auth_docs = list(mongo["roobico_test_master"].work_order_authorizations.find(
        {"work_order_id": ObjectId(data["id"])}
    ))
    scopes = {(d["scope"], d.get("labor_index")) for d in auth_docs}
    assert ("labor", 0) in scopes
    assert ("work_order", None) in scopes
    _deactivate_wos(mongo, data["id"])


# ── пробег юнита из формы механика ──────────────────────────────────


def test_mechanic_save_updates_unit_mileage(client, mech_seed, mongo):
    mongo[SHOP_A_DB].units.update_one({"_id": mech_seed["unit"]["_id"]}, {"$set": {"mileage": 100000}})
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Mileage job")
    shop_db = mongo[SHOP_A_DB]
    labor_id = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})["labors"][0]["labor_id"]

    resp = _post_json(
        client,
        f"/api/mobile/work_orders/{data['id']}",
        _wo_update_payload(mech_seed, labor_id, "Mileage job", {"unit_mileage": "152300"}),
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)

    unit = shop_db.units.find_one({"_id": mech_seed["unit"]["_id"]})
    assert unit["mileage"] == 152300
    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    assert wo["mileage"] == 152300

    # Пусто/мусор — сохранение механика отклоняется, пробег не тронут.
    for bad in ("", "abc", "-5"):
        resp = _post_json(
            client,
            f"/api/mobile/work_orders/{data['id']}",
            _wo_update_payload(mech_seed, labor_id, "Mileage job", {"unit_mileage": bad}),
        )
        assert resp.status_code == 400, (bad, resp.get_data(as_text=True))
        assert resp.get_json()["error"] == "mileage_required"
    assert mongo[SHOP_A_DB].units.find_one({"_id": mech_seed["unit"]["_id"]})["mileage"] == 152300
    _deactivate_wos(mongo, data["id"])


def test_mechanic_mileage_gate_and_odometer_forward_only(client, mech_seed, mongo):
    """Веб-эндпоинт механика тоже требует пробег; менеджеру он не обязателен;
    в деталях механика есть флаг mileage_required и снимок wo_mileage; меньший
    пробег пишется на WO, но одометр юнита не откатывает."""
    mongo[SHOP_A_DB].units.update_one({"_id": mech_seed["unit"]["_id"]}, {"$set": {"mileage": 100000}})
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Gate job")
    shop_db = mongo[SHOP_A_DB]
    wo_id = ObjectId(data["id"])
    labor_id = shop_db.work_orders.find_one({"_id": wo_id})["labors"][0]["labor_id"]
    web = f"/work_orders/api/mechanic/work_orders/{data['id']}"
    mobile = f"/api/mobile/work_orders/{data['id']}"

    # Без пробега — 400 и никаких побочных эффектов (описание не изменилось).
    resp = _post_json(client, web, _wo_update_payload(mech_seed, labor_id, "Gate job edited", {"unit_mileage": None}))
    assert resp.status_code == 400 and resp.get_json()["error"] == "mileage_required"
    assert shop_db.work_orders.find_one({"_id": wo_id})["labors"][0]["labor"]["description"] == "Gate job"
    # Старая сборка приложения ключ не шлёт вовсе — её не ломаем.
    legacy = _wo_update_payload(mech_seed, labor_id, "Gate job legacy")
    legacy.pop("unit_mileage")
    resp = _post_json(client, mobile, legacy)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    # Пробег юнита, сохранённый строкой (старые офисные сохранения), при
    # подтверждении того же числа не считается правкой — дата WO не двигается.
    shop_db.units.update_one({"_id": mech_seed["unit"]["_id"]}, {"$set": {"mileage": "100000"}})
    old_date = datetime.now(timezone.utc) - timedelta(days=10)
    shop_db.work_orders.update_one({"_id": wo_id}, {"$set": {"work_order_date": old_date, "mileage": 100000}})
    resp = _post_json(client, mobile, _wo_update_payload(mech_seed, labor_id, "Gate job legacy", {"unit_mileage": "100000"}))
    assert resp.status_code == 200
    saved_date = shop_db.work_orders.find_one({"_id": wo_id})["work_order_date"].replace(tzinfo=timezone.utc)
    assert abs((saved_date - old_date).total_seconds()) < 1

    # Детали для механика: флаг обязательного пробега + снимок с WO + текущий одометр.
    for url in (web, mobile):
        details = client.get(url).get_json()
        assert details["mileage_required"] is True, url
        assert details["wo_mileage"] == 100000 and details["unit"]["mileage"] is not None

    # Больший пробег: и WO, и юнит.
    resp = _post_json(client, web, _wo_update_payload(mech_seed, labor_id, "Gate job", {"unit_mileage": 210000}))
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert shop_db.work_orders.find_one({"_id": wo_id})["mileage"] == 210000
    assert shop_db.units.find_one({"_id": mech_seed["unit"]["_id"]})["mileage"] == 210000
    # Меньший — только снимок на WO, одометр юнита стоит.
    resp = _post_json(client, mobile, _wo_update_payload(mech_seed, labor_id, "Gate job", {"unit_mileage": 205000}))
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert shop_db.work_orders.find_one({"_id": wo_id})["mileage"] == 205000
    assert shop_db.units.find_one({"_id": mech_seed["unit"]["_id"]})["mileage"] == 210000

    # Менеджер (owner) сохраняет без пробега — можно; флага обязательности нет.
    assert login(client).status_code == 302
    resp = _post_json(client, mobile, _wo_update_payload(mech_seed, labor_id, "Gate job by manager", {"unit_mileage": None}))
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert client.get(web).get_json()["mileage_required"] is False
    _deactivate_wos(mongo, data["id"])


# ── менеджер видит сумму часов механиков по каждой работе ───────────


def test_manager_mobile_details_show_tracked_time(client, mech_seed, mongo):
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Tracked hours job")
    shop_db = mongo[SHOP_A_DB]
    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    labor_id = wo["labors"][0]["labor_id"]

    # Завершённые сессии двух механиков по одной работе.
    now = _now()
    shop_db.wo_time_logs.insert_many([
        {
            "shop_id": wo["shop_id"], "work_order_id": wo["_id"], "labor_id": labor_id,
            "user_id": mech_seed["user"]["_id"], "user_name": "Mike Wrench",
            "started_at": now, "stopped_at": now, "seconds": 3600,
            "stop_source": "user", "created_at": now, "updated_at": now,
        },
        {
            "shop_id": wo["shop_id"], "work_order_id": wo["_id"], "labor_id": labor_id,
            "user_id": ObjectId(), "user_name": "Ivan Mechanic",
            "started_at": now, "stopped_at": now, "seconds": 1800,
            "stop_source": "user", "created_at": now, "updated_at": now,
        },
    ])

    login(client)  # owner
    body = client.get(f"/api/mobile/work_orders/{data['id']}").get_json()
    labor = body["labors"][0]
    assert labor["tracked_seconds"] == 5400
    assert "1:30" in labor["tracked_label"]          # суммарно полтора часа
    assert "Mike Wrench" in labor["tracked_label"]   # разбивка по механикам
    assert "Ivan Mechanic" in labor["tracked_label"]
    _deactivate_wos(mongo, data["id"])


# ── вложения на работу (parent_id = labor_id) ───────────────────────


def test_labor_attachments_keyed_by_labor_id(client, mech_seed, mongo):
    import io

    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Attach job")
    shop_db = mongo[SHOP_A_DB]
    labor_id = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})["labors"][0]["labor_id"]

    token = get_csrf_token(client)
    resp = client.post(
        "/attachments/api/upload",
        data={
            "csrf_token": token,
            "entity_type": "work_order_labor",
            "entity_id": data["id"],
            "parent_id": labor_id,
            "files": (io.BytesIO(b"\x89PNG fake image bytes"), "job.png", "image/png"),
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body["ok"] is True and body["saved"] and not body["errors"]

    # Фильтр по parent_id отдаёт файл этой работы...
    items = client.get(
        f"/attachments/api/list?entity_type=work_order_labor&entity_id={data['id']}&parent_id={labor_id}"
    ).get_json()["items"]
    assert [i["filename"] for i in items] == ["job.png"]

    # ...а по чужому labor_id — пусто.
    other = str(ObjectId())
    items = client.get(
        f"/attachments/api/list?entity_type=work_order_labor&entity_id={data['id']}&parent_id={other}"
    ).get_json()["items"]
    assert items == []
    _deactivate_wos(mongo, data["id"])


# ── авто-создание WO при выборе клиента+юнита (мобилка) ─────────────


def test_mechanic_mobile_create_allows_empty_labors(client, mech_seed, mongo):
    """Механик создаёт WO сразу при выборе клиента и юнита — без работ."""
    login_mechanic(client)
    resp = _post_json(client, "/api/mobile/work_orders", {
        "customer_id": str(mech_seed["customer"]["_id"]),
        "unit_id": str(mech_seed["unit"]["_id"]),
        "status": "in_progress",
        "labors": [],
        "mechanic_state": "in_progress",
        "allow_duplicate_unit_wo": True,
    })
    assert resp.status_code == 200, resp.get_data(as_text=True)
    data = resp.get_json()
    assert data["ok"] is True

    wo = mongo[SHOP_A_DB].work_orders.find_one({"wo_number": data["wo_number"]})
    assert wo["status"] == "in_progress"
    assert wo["labors"] == []
    _deactivate_wos(mongo, data["id"])


def test_manager_mobile_create_still_requires_labors(client, mech_seed):
    login(client)
    resp = _post_json(client, "/api/mobile/work_orders", {
        "customer_id": str(mech_seed["customer"]["_id"]),
        "unit_id": str(mech_seed["unit"]["_id"]),
        "status": "open",
        "labors": [],
    })
    assert resp.status_code == 400
    assert resp.get_json()["error"] == "labors_required"


# ── таймстемпы таймеров: всегда UTC с явным "Z" ─────────────────────


def test_timer_timestamps_are_utc_iso(client, mech_seed, mongo):
    """Без "Z" мобильный клиент парсит started_at как локальное время и
    идущий таймер показывает 0 до нажатия Stop."""
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Timer ISO test")
    wo = mongo[SHOP_A_DB].work_orders.find_one({"wo_number": data["wo_number"]})
    labor_id = wo["labors"][0]["labor_id"]

    resp = _post_json(client, "/work_orders/api/mechanic/timers/start",
                      {"work_order_id": data["id"], "labor_id": labor_id})
    body = resp.get_json()
    assert body["ok"] is True
    assert body["timer"]["started_at"].endswith("Z")

    bucket = body["time_summary"][labor_id]
    assert bucket["my_started_at"].endswith("Z")
    assert bucket["running_users"]
    for u in bucket["running_users"]:
        assert u["started_at"].endswith("Z")

    # /timers/current и общий список активных таймеров — тот же формат.
    timer = client.get("/work_orders/api/mechanic/timers/current").get_json()["timer"]
    assert timer["started_at"].endswith("Z")

    _post_json(client, "/work_orders/api/mechanic/timers/stop", {})
    _deactivate_wos(mongo, data["id"])


# ── assigned_mechanics считаются из фактического времени ────────────


def test_timer_stop_syncs_assignment_to_worker(client, mech_seed, mongo):
    """Один механик работал — Assigned 100% на него после stop job."""
    from datetime import timedelta

    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Auto assign test")
    shop_db = mongo[SHOP_A_DB]
    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    labor_id = wo["labors"][0]["labor_id"]

    resp = _post_json(client, "/work_orders/api/mechanic/timers/start",
                      {"work_order_id": data["id"], "labor_id": labor_id})
    assert resp.get_json()["ok"] is True
    # Сдвигаем started_at назад, чтобы завершённая сессия была ненулевой.
    shop_db.wo_time_logs.update_one(
        {"work_order_id": wo["_id"], "stopped_at": None},
        {"$set": {"started_at": _now() - timedelta(minutes=30)}},
    )
    resp = _post_json(client, "/work_orders/api/mechanic/timers/stop", {})
    assert resp.get_json()["ok"] is True

    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    assigned = wo["labors"][0]["labor"]["assigned_mechanics"]
    assert len(assigned) == 1
    assert assigned[0]["user_id"] == mech_seed["user"]["_id"]
    assert assigned[0]["percent"] == 100.0
    assert assigned[0]["name"]
    _deactivate_wos(mongo, data["id"])


def test_web_save_keeps_time_based_assignment_proportional(client, mech_seed, mongo):
    """Несколько механиков: доли пропорциональны времени на строке, и ручное
    назначение из веб-формы их не перетирает."""
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Proportional test")
    shop_db = mongo[SHOP_A_DB]
    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    labor_id = wo["labors"][0]["labor_id"]

    now = _now()
    other_id = ObjectId()
    shop_db.wo_time_logs.insert_many([
        {
            "shop_id": wo["shop_id"], "work_order_id": wo["_id"], "labor_id": labor_id,
            "user_id": mech_seed["user"]["_id"], "user_name": "Mike Wrench",
            "started_at": now, "stopped_at": now, "seconds": 5400,
            "stop_source": "user", "created_at": now, "updated_at": now,
        },
        {
            "shop_id": wo["shop_id"], "work_order_id": wo["_id"], "labor_id": labor_id,
            "user_id": other_id, "user_name": "Ivan Helper",
            "started_at": now, "stopped_at": now, "seconds": 1800,
            "stop_source": "user", "created_at": now, "updated_at": now,
        },
    ])

    # Менеджер сохраняет WO с пустым ручным назначением — авто-расчёт побеждает.
    # Форма шлёт запчасти строки как есть (без них старая вкладка получила бы
    # page_outdated: запчасть WO, которой нет в форме, сервер не трогает).
    login(client)
    stored_parts = [
        {**{k: p.get(k) for k in ("part_number", "description", "unit", "qty", "cost", "price", "core_charge",
                                  "misc_charge", "misc_charge_description")},
         "part_id": str(p.get("part_id") or ""), "one_time_part": bool(p.get("one_time_part"))}
        for p in wo["labors"][0].get("parts") or []
    ]
    resp = _post_json(client, f"/work_orders/api/work_orders/{data['id']}/update", {
        "labors": [{"labor_id": labor_id, "labor_description": "Proportional test",
                    "labor_hours": 0, "labor_rate_code": "", "labor_full_total": 0,
                    "assigned_mechanics": [], "issue_description": "", "parts": stored_parts}],
        "totals": {},
    })
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert resp.get_json()["ok"] is True

    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    assigned = wo["labors"][0]["labor"]["assigned_mechanics"]
    by_id = {a["user_id"]: a for a in assigned}
    assert by_id[mech_seed["user"]["_id"]]["percent"] == 75.0
    assert by_id[other_id]["percent"] == 25.0
    # Больше времени — первым в списке.
    assert assigned[0]["user_id"] == mech_seed["user"]["_id"]
    _deactivate_wos(mongo, data["id"])


# ── механик может удалять работы ────────────────────────────────────


def test_mechanic_can_delete_labor(client, mech_seed, mongo):
    """Строка, отсутствующая в payload механика, удаляется, парты
    возвращаются на склад."""
    login_mechanic(client)
    shop_db = mongo[SHOP_A_DB]
    stock_before = shop_db.parts.find_one({"_id": mech_seed["part"]["_id"]})["in_stock"]

    resp = _post_json(client, "/work_orders/api/mechanic/work_orders", {
        "customer_id": str(mech_seed["customer"]["_id"]),
        "unit_id": str(mech_seed["unit"]["_id"]),
        "allow_duplicate_unit_wo": True,
        "labors": [
            {"description": "Keep me", "parts": []},
            {"description": "Delete me",
             "parts": [{"part_id": str(mech_seed["part"]["_id"]), "qty": 2}]},
        ],
    })
    data = resp.get_json()
    assert data["ok"] is True
    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    assert len(wo["labors"]) == 2
    keep_id = wo["labors"][0]["labor_id"]
    assert shop_db.parts.find_one({"_id": mech_seed["part"]["_id"]})["in_stock"] == stock_before - 2

    # Как в приложении: механик открывает WO (GET деталей) — сервер
    # запоминает, что это устройство видело (edit view). По отсутствию в
    # payload удаляется только строка, которую клиент видел.
    details = client.get(f"/api/mobile/work_orders/{data['id']}").get_json()
    assert [l["description"] for l in details["labors"]] == ["Keep me", "Delete me"]

    # Механик прислал только первую строку — вторая удаляется.
    resp = _post_json(client, f"/api/mobile/work_orders/{data['id']}", {
        "status": "in_progress",
        "unit_mileage": 100000,
        "labors": [{"labor_id": keep_id, "description": "Keep me",
                    "hours": "", "rate_code": "", "parts": []}],
        "mechanic_state": "in_progress",
    })
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert resp.get_json()["ok"] is True

    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    assert [b["labor"]["description"] for b in wo["labors"]] == ["Keep me"]
    # Парты удалённой строки вернулись на склад.
    assert shop_db.parts.find_one({"_id": mech_seed["part"]["_id"]})["in_stock"] == stock_before
    _deactivate_wos(mongo, data["id"])


def test_wo_list_shows_assigned_mechanics(client, mech_seed, mongo):
    """Список WO отдаёт имена механиков (assigned_mechanics) по каждой строке."""
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="List mechanics test")
    shop_db = mongo[SHOP_A_DB]
    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    labor_id = wo["labors"][0]["labor_id"]

    now = _now()
    shop_db.wo_time_logs.insert_one({
        "shop_id": wo["shop_id"], "work_order_id": wo["_id"], "labor_id": labor_id,
        "user_id": mech_seed["user"]["_id"], "user_name": "Mike Wrench",
        "started_at": now, "stopped_at": now, "seconds": 1200,
        "stop_source": "user", "created_at": now, "updated_at": now,
    })
    # Синк назначений — как при сохранении WO менеджером.
    from app.blueprints.work_orders.services import time_tracking
    with client.application.app_context():
        time_tracking.sync_labor_assignments_from_time(
            shop_db, {"_id": wo["shop_id"]}, data["id"]
        )

    items = client.get("/api/mobile/work_orders").get_json()["items"]
    target = next(i for i in items if i["id"] == data["id"])
    assert "Mike Wrench" in (target.get("mechanics") or [])
    _deactivate_wos(mongo, data["id"])


def test_manager_details_page_renders_with_assigned_mechanics(client, mech_seed, mongo):
    """Регрессия: ObjectId в assigned_mechanics ронял |tojson на странице
    деталей WO (500 у менеджера)."""
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Render assigned test")
    shop_db = mongo[SHOP_A_DB]
    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    labor_id = wo["labors"][0]["labor_id"]

    now = _now()
    shop_db.wo_time_logs.insert_one({
        "shop_id": wo["shop_id"], "work_order_id": wo["_id"], "labor_id": labor_id,
        "user_id": mech_seed["user"]["_id"], "user_name": "Mike Wrench",
        "started_at": now, "stopped_at": now, "seconds": 900,
        "stop_source": "user", "created_at": now, "updated_at": now,
    })
    from app.blueprints.work_orders.services import time_tracking
    time_tracking.sync_labor_assignments_from_time(
        shop_db, {"_id": wo["shop_id"]}, data["id"]
    )

    login(client)  # менеджер открывает страницу деталей
    resp = client.get(f"/work_orders/details?work_order_id={data['id']}")
    assert resp.status_code == 200, resp.get_data(as_text=True)[:500]
    assert b"Mike Wrench" in resp.data
    _deactivate_wos(mongo, data["id"])


# ── дефолтная ставка и core/misc charges от механика ────────────────


def test_mechanic_custom_labor_gets_default_rate(client, mech_seed, mongo):
    """Работа без пресета получает дефолтную ставку магазина — затреканные
    часы биллингуются, а не дают $0."""
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Custom labor rate")
    shop_db = mongo[SHOP_A_DB]

    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    block = wo["labors"][0]
    assert block["labor"]["rate_code"] == "standard"
    assert block["labor"]["hours"] == ""  # часы придут из трекинга

    # Час затреканного времени → labor base = 1 × $100 (ставка standard).
    now = _now()
    shop_db.wo_time_logs.insert_one({
        "shop_id": wo["shop_id"], "work_order_id": wo["_id"],
        "labor_id": block["labor_id"],
        "user_id": mech_seed["user"]["_id"], "user_name": "Mike Wrench",
        "started_at": now, "stopped_at": now, "seconds": 3600,
        "stop_source": "user", "created_at": now, "updated_at": now,
    })
    from app.blueprints.work_orders.services.mechanic_editor import refresh_time_derived_fields
    assert refresh_time_derived_fields(shop_db, {"_id": wo["shop_id"]}, data["id"]) is True

    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    assert wo["labors"][0]["labor"]["hours"] == "1.0"
    # Labor base блока = 1 ч × $100 (в totals.labor_total может добавляться shop supply).
    assert wo["totals"]["labors"][0]["labor"] == pytest.approx(100.0)
    assert wo["totals"]["labor_total"] >= 100.0
    _deactivate_wos(mongo, data["id"])


def test_mechanic_wo_uses_customer_default_labor_rate(client, mech_seed, mongo):
    """Работа без пресета берёт дефолтную ставку КАСТОМЕРА (как в веб-форме
    менеджера), а не "standard"; ставка из пресета имеет приоритет."""
    shop_db = mongo[SHOP_A_DB]
    shop_id = mech_seed["customer"]["shop_id"]

    fleet_rate_id = shop_db.labor_rates.insert_one({
        "shop_id": shop_id, "code": "fleet", "name": "Fleet",
        "hourly_rate": 85.0, "is_active": True,
    }).inserted_id
    preset_id = shop_db.wo_presets.insert_one({
        "shop_id": shop_id, "name": "Preset rate", "labor_hours": 1,
        "labor_rate_code": "standard", "parts": [], "is_active": True,
    }).inserted_id
    # Новый формат: default_labor_rate кастомера — ObjectId ставки.
    shop_db.customers.update_one(
        {"_id": mech_seed["customer"]["_id"]},
        {"$set": {"default_labor_rate": fleet_rate_id}},
    )
    try:
        login_mechanic(client)
        resp = _post_json(client, "/work_orders/api/mechanic/work_orders", {
            "customer_id": str(mech_seed["customer"]["_id"]),
            "unit_id": str(mech_seed["unit"]["_id"]),
            "allow_duplicate_unit_wo": True,
            "labors": [
                {"description": "Plain job", "parts": []},
                {"description": "Preset job", "preset_id": str(preset_id), "parts": []},
            ],
        })
        assert resp.status_code == 200, resp.get_data(as_text=True)
        data = resp.get_json()
        assert data["ok"] is True

        wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
        plain_block, preset_block = wo["labors"]
        assert plain_block["labor"]["rate_code"] == "fleet"
        assert preset_block["labor"]["rate_code"] == "standard"

        # Легаси-формат: код строкой, старая опечатка "standart" в данных.
        shop_db.customers.update_one(
            {"_id": mech_seed["customer"]["_id"]},
            {"$set": {"default_labor_rate": "standart"}},
        )
        data2 = _create_wo_as_mechanic(client, mech_seed, description="Legacy rate")
        wo2 = shop_db.work_orders.find_one({"_id": ObjectId(data2["id"])})
        assert wo2["labors"][0]["labor"]["rate_code"] == "standard"
        _deactivate_wos(mongo, data["id"], data2["id"])
    finally:
        shop_db.customers.update_one(
            {"_id": mech_seed["customer"]["_id"]},
            {"$unset": {"default_labor_rate": ""}},
        )
        shop_db.labor_rates.delete_one({"_id": fleet_rate_id})
        shop_db.wo_presets.delete_one({"_id": preset_id})


def test_mechanic_part_brings_core_and_misc_charges(client, mech_seed, mongo):
    """Запчасть с core/misc charge из каталога: чарджи попадают в WO механика
    (misc — JSON-списком на первой строке, как в веб-автозаполнении)."""
    import json as _json

    shop_db = mongo[SHOP_A_DB]
    shop_id = mech_seed["customer"]["shop_id"]
    part = {
        "_id": ObjectId(),
        "shop_id": shop_id,
        "part_number": "MECH-CORE-MISC-01",
        "description": "Battery with charges",
        "average_cost": 50.0,
        "has_selling_price": True,
        "selling_price": 120.0,
        "core_has_charge": True,
        "core_cost": 15.0,
        "misc_has_charge": True,
        "misc_charges": [{"description": "EPA fee", "price": 3.5, "taxable": False}],
        "in_stock": 10,
        "is_active": True,
        "created_at": _now(),
    }
    shop_db.parts.insert_one(part)

    login_mechanic(client)
    resp = _post_json(client, "/work_orders/api/mechanic/work_orders", {
        "customer_id": str(mech_seed["customer"]["_id"]),
        "unit_id": str(mech_seed["unit"]["_id"]),
        "allow_duplicate_unit_wo": True,
        "labors": [{
            "description": "Replace battery",
            "parts": [{"part_id": str(part["_id"]), "qty": 2}],
        }],
    })
    assert resp.status_code == 200, resp.get_data(as_text=True)
    data = resp.get_json()

    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    p = wo["labors"][0]["parts"][0]
    assert float(p["core_charge"]) == 15.0
    misc_items = _json.loads(p["misc_charge_description"])
    assert misc_items == [{
        "description": "EPA fee", "price": 3.5, "taxable": False,
        "quantity": 2, "partIndex": 0,
    }]

    totals = wo["totals"]
    assert totals["core_total"] == pytest.approx(30.0)   # 15 × 2
    assert totals["misc_total"] == pytest.approx(7.0)    # 3.5 × 2
    assert totals["misc_taxable_total"] == pytest.approx(0.0)
    _deactivate_wos(mongo, data["id"])


# ── биллинговые часы из тайм-логов и пресетов ───────────────────────


def test_hours_from_preset_and_tracked_time(client, mech_seed, mongo):
    """Часы работы: пресетная строка — из пресета (независимо от таймеров),
    обычная — сумма завершённого времени всех механиков; ручные часы
    менеджера не трогаем."""
    login_mechanic(client)
    shop_db = mongo[SHOP_A_DB]
    shop_id = mech_seed["customer"]["shop_id"]

    preset_id = shop_db.wo_presets.insert_one({
        "shop_id": shop_id, "name": "PM service", "labor_hours": 2,
        "labor_rate_code": "standard", "parts": [], "is_active": True,
    }).inserted_id

    resp = _post_json(client, "/work_orders/api/mechanic/work_orders", {
        "customer_id": str(mech_seed["customer"]["_id"]),
        "unit_id": str(mech_seed["unit"]["_id"]),
        "allow_duplicate_unit_wo": True,
        "labors": [
            {"description": "PM service", "preset_id": str(preset_id), "parts": []},
            {"description": "Plain job", "parts": []},
        ],
    })
    data = resp.get_json()
    assert data["ok"] is True
    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    preset_block, plain_block = wo["labors"]
    assert preset_block["labor"]["hours"] == "2"
    assert preset_block["labor"]["hours_source"] == "preset"
    assert preset_block["labor"]["rate_code"] == "standard"
    assert plain_block["labor"]["hours"] == ""

    # Завершённые сессии: пресетная — 2ч трека, обычная — 1ч + 30м двух механиков.
    now = _now()
    def _log(labor_id, user_id, user_name, seconds):
        return {
            "shop_id": shop_id, "work_order_id": wo["_id"], "labor_id": labor_id,
            "user_id": user_id, "user_name": user_name,
            "started_at": now, "stopped_at": now, "seconds": seconds,
            "stop_source": "user", "created_at": now, "updated_at": now,
        }
    other_id = ObjectId()
    shop_db.wo_time_logs.insert_many([
        _log(preset_block["labor_id"], mech_seed["user"]["_id"], "Mike Wrench", 7200),
        _log(plain_block["labor_id"], mech_seed["user"]["_id"], "Mike Wrench", 3600),
        _log(plain_block["labor_id"], other_id, "Ivan Helper", 1800),
    ])

    from app.blueprints.work_orders.services.mechanic_editor import refresh_time_derived_fields
    assert refresh_time_derived_fields(shop_db, {"_id": shop_id}, data["id"]) is True

    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    preset_block, plain_block = wo["labors"]
    # Пресет: часы не тронуты таймером.
    assert preset_block["labor"]["hours"] == "2"
    assert preset_block["labor"]["hours_source"] == "preset"
    # Обычная строка: 3600 + 1800 = 1.5 часа, помечена tracked.
    assert plain_block["labor"]["hours"] == "1.5"
    assert plain_block["labor"]["hours_source"] == "tracked"
    # Назначения проставлены по времени.
    assert plain_block["labor"]["assigned_mechanics"]
    assert {a["percent"] for a in plain_block["labor"]["assigned_mechanics"]} == {66.67, 33.33}

    # Менеджер вручную поправил часы (маркер снят) — рефреш их не перетирает.
    shop_db.work_orders.update_one(
        {"_id": wo["_id"]},
        {"$set": {"labors.1.labor.hours": "3", "labors.1.labor.hours_source": ""}},
    )
    shop_db.wo_time_logs.insert_one(
        _log(plain_block["labor_id"], mech_seed["user"]["_id"], "Mike Wrench", 900)
    )
    refresh_time_derived_fields(shop_db, {"_id": shop_id}, data["id"])
    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    assert wo["labors"][1]["labor"]["hours"] == "3"
    _deactivate_wos(mongo, data["id"])


# ── история юнита в механик-режиме (без цен) ────────────────────────


def test_mechanic_unit_history_no_money_and_excludes_current(client, mech_seed, mongo):
    login_mechanic(client)
    unit_id = str(mech_seed["unit"]["_id"])

    first = _create_wo_as_mechanic(client, mech_seed, description="Replace brakes")
    second = _create_wo_as_mechanic(client, mech_seed, description="Fix lights")

    try:
        resp = client.get(
            f"/work_orders/api/mechanic/units/{unit_id}/history?exclude={second['id']}"
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["ok"] is True
        assert mech_seed["unit"]["unit_number"] in data["unit_label"]

        ids = [item["id"] for item in data["items"]]
        assert first["id"] in ids
        assert second["id"] not in ids  # текущий WO исключён

        item = next(x for x in data["items"] if x["id"] == first["id"])
        # Строго безденежная форма: никаких тоталов/цен на всех уровнях.
        assert set(item.keys()) == {"id", "wo_number", "status", "date", "labors"}
        labor = item["labors"][0]
        assert set(labor.keys()) == {"description", "parts"}
        assert labor["description"] == "Replace brakes"
        part = labor["parts"][0]
        # unit / unit_short — единица измерения ("2 gal"), не деньги.
        assert set(part.keys()) == {"part_number", "description", "qty", "unit", "unit_short"}
        assert part["qty"] == 2
    finally:
        _deactivate_wos(mongo, first["id"], second["id"])


def test_mechanic_unit_history_masks_paid_status(client, mech_seed, mongo):
    login_mechanic(client)
    shop_db = mongo[SHOP_A_DB]
    unit_id = mech_seed["unit"]["_id"]

    wo_id = ObjectId()
    shop_db.work_orders.insert_one({
        "_id": wo_id,
        "shop_id": mech_seed["customer"]["shop_id"],
        "customer_id": mech_seed["customer"]["_id"],
        "unit_id": unit_id,
        "is_active": True,
        "status": "paid",
        "created_at": _now(),
        "labors": [{
            "labor_id": "L1",
            "labor": {
                "description": "Oil change",
                "hours": 2,
                "rate": 100,
                "labor_full_total": 200.0,
            },
            "parts": [{
                "part_number": "P-1",
                "description": "Filter",
                "qty": 1,
                "price": 9.99,
            }],
        }],
        "grand_total": 209.99,
    })
    try:
        resp = client.get(f"/work_orders/api/mechanic/units/{unit_id}/history")
        assert resp.status_code == 200
        data = resp.get_json()
        item = next(x for x in data["items"] if x["id"] == str(wo_id))
        # paid механик не видит — маскируется как completed, цены вычищены
        assert item["status"] == "completed"
        assert "price" not in item["labors"][0]["parts"][0]
        assert "labor_full_total" not in item["labors"][0]
    finally:
        shop_db.work_orders.delete_one({"_id": wo_id})


def test_mechanic_unit_history_foreign_unit_not_found(client, mech_seed, mongo):
    login_mechanic(client)
    foreign_unit_id = ObjectId()
    mongo[SHOP_B_DB].units.insert_one({
        "_id": foreign_unit_id,
        "shop_id": ObjectId(),
        "unit_number": "B-1",
        "is_active": True,
    })
    try:
        resp = client.get(f"/work_orders/api/mechanic/units/{foreign_unit_id}/history")
        assert resp.status_code == 404
    finally:
        mongo[SHOP_B_DB].units.delete_one({"_id": foreign_unit_id})


# ── live state (поллинг менеджерской страницы деталей WO) ───────────


def test_live_state_shows_running_timer(client, mech_seed, mongo):
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Live state timer")
    shop_db = mongo[SHOP_A_DB]
    wo = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})
    labor_id = wo["labors"][0]["labor_id"]
    _post_json(client, "/work_orders/api/mechanic/timers/start",
               {"work_order_id": data["id"], "labor_id": labor_id})

    login(client)  # менеджер смотрит страницу деталей
    resp = client.get(f"/work_orders/api/work_orders/{data['id']}/live_state")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["ok"] is True
    assert body["status"] == "in_progress"
    bucket = body["time_summary"][labor_id]
    assert bucket["running_users"]
    assert bucket["running_users"][0]["user_name"] == "Mike Wrench"
    assert bucket["my_running"] is False  # таймер чужой, не менеджера

    login_mechanic(client)
    _post_json(client, "/work_orders/api/mechanic/timers/stop", {})


def test_live_state_updated_by_me_flag(client, seed, mech_seed, mongo):
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Live state author")
    shop_db = mongo[SHOP_A_DB]
    shop_db.work_orders.update_one(
        {"_id": ObjectId(data["id"])},
        {"$set": {"updated_at": _now(), "updated_by": seed["owner"]["_id"]}},
    )

    login(client)
    body = client.get(f"/work_orders/api/work_orders/{data['id']}/live_state").get_json()
    assert body["ok"] is True
    assert body["updated_at"].endswith("Z")  # ISO-UTC, как в мобильных таймерах
    assert body["updated_by_me"] is True  # своё сохранение — страница не перечитывается

    shop_db.work_orders.update_one(
        {"_id": ObjectId(data["id"])},
        {"$set": {"updated_by": mech_seed["user"]["_id"]}},
    )
    body = client.get(f"/work_orders/api/work_orders/{data['id']}/live_state").get_json()
    assert body["updated_by_me"] is False


def test_live_state_forbidden_for_mechanic_mode(client, mech_seed):
    # Менеджерский эндпоинт: механик-режим не должен видеть payload
    # (в т.ч. статус paid, который механику не отдаётся нигде).
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Live state forbidden")
    resp = client.get(f"/work_orders/api/work_orders/{data['id']}/live_state")
    assert resp.status_code == 403


def test_live_state_unknown_wo_404(client, mech_seed):
    login(client)
    resp = client.get(f"/work_orders/api/work_orders/{ObjectId()}/live_state")
    assert resp.status_code == 404


def test_details_page_embeds_updated_at_baseline(client, mech_seed, mongo):
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Live baseline")
    login(client)
    html = client.get(f"/work_orders/details?work_order_id={data['id']}").get_data(as_text=True)
    assert '"updated_at"' in html  # baseline для live-поллинга в workOrderCreatedData


# ── механик видит только in_progress ────────────────────────────────


def test_mechanic_lists_only_in_progress(client, mech_seed, mongo):
    login_mechanic(client)
    d_prog = _create_wo_as_mechanic(client, mech_seed, description="Filter in progress")
    d_open = _create_wo_as_mechanic(client, mech_seed, description="Filter open hidden")
    shop_db = mongo[SHOP_A_DB]
    # «open» в этой системе = завершён и ждёт менеджера/оплаты.
    shop_db.work_orders.update_one(
        {"_id": ObjectId(d_open["id"])}, {"$set": {"status": "open"}}
    )

    # Оба списочных эндпоинта форсят in_progress, что бы клиент ни прислал.
    for url in (
        "/work_orders/api/mechanic/work_orders",
        "/work_orders/api/mechanic/work_orders?status=open",
        "/work_orders/api/mechanic/work_orders?status=all",
        "/api/mobile/work_orders",
        "/api/mobile/work_orders?paid_status=unpaid",
    ):
        items = client.get(url).get_json()["items"]
        ids = {i["id"] for i in items}
        assert d_prog["id"] in ids, url
        assert d_open["id"] not in ids, url

    # Менеджер (owner) по-прежнему видит открытый WO.
    login(client)
    items = client.get("/api/mobile/work_orders").get_json()["items"]
    assert any(i["id"] == d_open["id"] for i in items)

    _deactivate_wos(mongo, d_prog["id"], d_open["id"])


def test_mechanic_list_keeps_done_until_confirmed(client, mech_seed, mongo):
    """Done-WO остаётся in_progress до подтверждения менеджером — механик
    продолжает видеть его в списке (с бейджем Done)."""
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Filter keeps done")
    shop_db = mongo[SHOP_A_DB]
    labor = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})["labors"][0]["labor_id"]
    resp = _post_json(
        client,
        f"/work_orders/api/mechanic/work_orders/{data['id']}",
        _wo_update_payload(mech_seed, labor, "Filter keeps done", {"mechanic_state": "done"}),
    )
    assert resp.status_code == 200

    items = client.get("/work_orders/api/mechanic/work_orders").get_json()["items"]
    row = next(i for i in items if i["id"] == data["id"])
    assert row["mechanic_done"] is True

    _deactivate_wos(mongo, data["id"])


# ── live-сигнатура списка WO ────────────────────────────────────────


def test_live_signature_changes_on_mechanic_activity(client, mech_seed, mongo):
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Live signature")
    shop_db = mongo[SHOP_A_DB]
    labor = shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})["labors"][0]["labor_id"]

    login(client)
    resp = client.get("/work_orders/api/work_orders/live_signature")
    assert resp.status_code == 200
    sig0 = resp.get_json()["signature"]
    assert sig0

    # Старт таймера механика двигает сигнатуру (wo_time_logs.updated_at).
    login_mechanic(client)
    _post_json(client, "/work_orders/api/mechanic/timers/start",
               {"work_order_id": data["id"], "labor_id": labor})
    login(client)
    sig1 = client.get("/work_orders/api/work_orders/live_signature").get_json()["signature"]
    assert sig1 != sig0

    # Стоп таймера — снова.
    login_mechanic(client)
    _post_json(client, "/work_orders/api/mechanic/timers/stop", {})
    login(client)
    sig2 = client.get("/work_orders/api/work_orders/live_signature").get_json()["signature"]
    assert sig2 != sig1

    # Без изменений сигнатура стабильна (страница не перечитывается зря).
    sig3 = client.get("/work_orders/api/work_orders/live_signature").get_json()["signature"]
    assert sig3 == sig2

    _deactivate_wos(mongo, data["id"])


def test_live_signature_changes_on_wo_delete(client, mech_seed, mongo):
    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Live signature delete")

    login(client)
    sig0 = client.get("/work_orders/api/work_orders/live_signature").get_json()["signature"]
    resp = _post_json(client, f"/work_orders/api/work_orders/{data['id']}/delete", {})
    assert resp.status_code == 200
    sig1 = client.get("/work_orders/api/work_orders/live_signature").get_json()["signature"]
    assert sig1 != sig0


# ── Done при нескольких механиках ───────────────────────────────────


def _done_ids(shop_db, wo_id):
    wo = shop_db.work_orders.find_one({"_id": ObjectId(wo_id)})
    return [m["user_id"] for m in wo.get("mechanic_done_marks") or []]


def test_done_requires_all_mechanics(app, client, mech_seed, second_mechanic, mongo):
    """WO становится done только когда Done поставили ВСЕ работавшие механики;
    старт таймера снимает отметку только своего механика."""
    from app.blueprints.work_orders.services.listing import get_in_work_orders

    shop_db = mongo[SHOP_A_DB]
    shop_id = mech_seed["customer"]["shop_id"]

    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Team done")
    wo_id = data["id"]
    labor_id = shop_db.work_orders.find_one({"_id": ObjectId(wo_id)})["labors"][0]["labor_id"]
    done_payload = _wo_update_payload(mech_seed, labor_id, "Team done", {"mechanic_state": "done"})

    # Второй механик поработал по WO (таймер) — теперь он тоже «работавший».
    client2 = app.test_client()
    login(client2, email=MECHANIC2_EMAIL, password=MECHANIC_PASSWORD)
    token2 = get_csrf_token(client2)
    resp = client2.post("/work_orders/api/mechanic/timers/start",
                        json={"work_order_id": wo_id, "labor_id": labor_id},
                        headers={"X-CSRFToken": token2})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    resp = client2.post("/work_orders/api/mechanic/timers/stop", json={}, headers={"X-CSRFToken": token2})
    assert resp.status_code == 200

    # Первый ставит Done — WO ещё не done: второй не закончил.
    resp = _post_json(client, f"/work_orders/api/mechanic/work_orders/{wo_id}", done_payload)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    wo = shop_db.work_orders.find_one({"_id": ObjectId(wo_id)})
    assert wo["mechanic_done"] is False
    assert wo["mechanic_done_by"] is None
    assert _done_ids(shop_db, wo_id) == [mech_seed["user"]["_id"]]
    assert wo["mechanic_done_marks"][0]["name"] == "Mike Wrench"
    assert wo_id in {r["id"] for r in get_in_work_orders(shop_db, shop_id)}

    # Для первого его WO уже «Done», для второго — ещё In Progress; в
    # списке видно, кто поставил Done.
    assert client.get(f"/work_orders/api/mechanic/work_orders/{wo_id}").get_json()["mechanic_done"] is True
    assert client2.get(f"/work_orders/api/mechanic/work_orders/{wo_id}").get_json()["mechanic_done"] is False
    rows = {i["id"]: i for i in client.get("/work_orders/api/mechanic/work_orders").get_json()["items"]}
    assert rows[wo_id]["mechanic_done"] is True
    assert rows[wo_id]["mechanics_done"] == ["Mike Wrench"]
    assert "mechanic_done_user_ids" not in rows[wo_id]
    rows2 = {i["id"]: i for i in client2.get("/work_orders/api/mechanic/work_orders").get_json()["items"]}
    assert rows2[wo_id]["mechanic_done"] is False
    mobile_rows = {i["id"]: i for i in client2.get("/api/mobile/work_orders").get_json()["items"]}
    assert mobile_rows[wo_id]["mechanic_done"] is False
    assert mobile_rows[wo_id]["mechanics_done"] == ["Mike Wrench"]

    # Менеджерский список: WO в In Work, бейджа «Mechanic done» нет, ✓ у первого.
    login(client)
    html = client.get("/work_orders").get_data(as_text=True)
    assert "&#10003; Mike Wrench" in html

    # Второй ставит Done — теперь WO done для всех.
    resp = client2.post(f"/work_orders/api/mechanic/work_orders/{wo_id}", json=done_payload,
                        headers={"X-CSRFToken": token2})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    wo = shop_db.work_orders.find_one({"_id": ObjectId(wo_id)})
    assert wo["mechanic_done"] is True
    assert wo["mechanic_done_by"] == second_mechanic["_id"]
    assert set(_done_ids(shop_db, wo_id)) == {mech_seed["user"]["_id"], second_mechanic["_id"]}
    assert wo_id not in {r["id"] for r in get_in_work_orders(shop_db, shop_id)}

    # Первый снова стартует таймер — снимается только ЕГО отметка.
    login_mechanic(client)
    resp = _post_json(client, "/work_orders/api/mechanic/timers/start",
                      {"work_order_id": wo_id, "labor_id": labor_id})
    assert resp.status_code == 200
    wo = shop_db.work_orders.find_one({"_id": ObjectId(wo_id)})
    assert wo["mechanic_done"] is False
    assert _done_ids(shop_db, wo_id) == [second_mechanic["_id"]]
    _post_json(client, "/work_orders/api/mechanic/timers/stop", {})

    # Автосейв второго (обычное сохранение) снимает его отметку, чужую не трогает.
    resp = _post_json(client, f"/work_orders/api/mechanic/work_orders/{wo_id}", done_payload)
    assert resp.status_code == 200
    assert wo_id not in {r["id"] for r in get_in_work_orders(shop_db, shop_id)}
    resp = client2.post(f"/work_orders/api/mechanic/work_orders/{wo_id}",
                        json=_wo_update_payload(mech_seed, labor_id, "Team done"),
                        headers={"X-CSRFToken": token2})
    assert resp.status_code == 200
    wo = shop_db.work_orders.find_one({"_id": ObjectId(wo_id)})
    assert wo["mechanic_done"] is False
    assert _done_ids(shop_db, wo_id) == [mech_seed["user"]["_id"]]

    _deactivate_wos(mongo, wo_id)


def test_manager_in_progress_save_clears_all_done_marks(app, client, mech_seed, second_mechanic, mongo):
    """Менеджерское «Save In Progress» (веб-редактор, статус-эндпоинт,
    мобильный редактор) снимает отметки Done всех механиков — WO снова
    в группе In Work."""
    from app.blueprints.work_orders.services.listing import get_in_work_orders

    shop_db = mongo[SHOP_A_DB]
    shop_id = mech_seed["customer"]["shop_id"]

    login_mechanic(client)
    data = _create_wo_as_mechanic(client, mech_seed, description="Manager reopen")
    wo_id = data["id"]
    labor_id = shop_db.work_orders.find_one({"_id": ObjectId(wo_id)})["labors"][0]["labor_id"]
    done_payload = _wo_update_payload(mech_seed, labor_id, "Manager reopen", {"mechanic_state": "done"})

    def all_done():
        login_mechanic(client)
        resp = _post_json(client, f"/work_orders/api/mechanic/work_orders/{wo_id}", done_payload)
        assert resp.status_code == 200
        wo = shop_db.work_orders.find_one({"_id": ObjectId(wo_id)})
        assert wo["mechanic_done"] is True
        assert wo_id not in {r["id"] for r in get_in_work_orders(shop_db, shop_id)}

    def assert_reopened():
        wo = shop_db.work_orders.find_one({"_id": ObjectId(wo_id)})
        assert wo["status"] == "in_progress"
        assert wo["mechanic_done"] is False
        assert wo["mechanic_done_marks"] == []
        assert wo_id in {r["id"] for r in get_in_work_orders(shop_db, shop_id)}

    def stored_parts():
        # Форма шлёт запчасти строки как есть (без них старая вкладка получила
        # бы page_outdated: запчасть WO, которой нет в форме, сервер не трогает).
        wo = shop_db.work_orders.find_one({"_id": ObjectId(wo_id)})
        return [
            {**{k: p.get(k) for k in ("part_number", "description", "unit", "qty", "cost", "price", "core_charge",
                                      "misc_charge", "misc_charge_description")},
             "part_id": str(p.get("part_id") or ""), "one_time_part": bool(p.get("one_time_part"))}
            for p in wo["labors"][0].get("parts") or []
        ]

    # 1) Веб-редактор менеджера: Save In Progress.
    all_done()
    login(client)
    resp = _post_json(client, f"/work_orders/api/work_orders/{wo_id}/update", {
        "labors": [{"labor_id": labor_id, "labor_description": "Manager reopen", "labor_hours": 1,
                    "labor_rate_code": "", "labor_full_total": 0, "assigned_mechanics": [],
                    "issue_description": "", "parts": stored_parts()}],
        "totals": {},
        "save_status": "in_progress",
    })
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert resp.get_json()["ok"] is True, resp.get_json()
    assert_reopened()

    # Обычный Save менеджера (completed) — не «в работу»: статус open,
    # WO не в In Work; отметки для open-WO не важны.
    all_done()
    login(client)
    resp = _post_json(client, f"/work_orders/api/work_orders/{wo_id}/update", {
        "labors": [{"labor_id": labor_id, "labor_description": "Manager reopen", "labor_hours": 1,
                    "labor_rate_code": "", "labor_full_total": 0, "assigned_mechanics": [],
                    "issue_description": "", "parts": stored_parts()}],
        "totals": {},
        "save_status": "open",
    })
    assert resp.status_code == 200
    assert resp.get_json()["ok"] is True, resp.get_json()
    assert shop_db.work_orders.find_one({"_id": ObjectId(wo_id)})["status"] == "open"

    # 2) Статус-эндпоинт: менеджер ставит in_progress.
    all_done()
    login(client)
    resp = _post_json(client, f"/work_orders/api/work_orders/{wo_id}/status", {"status": "in_progress"})
    assert resp.status_code == 200
    assert_reopened()

    # 3) Мобильный редактор менеджера: Save In Progress.
    all_done()
    login(client)
    resp = _post_json(client, f"/api/mobile/work_orders/{wo_id}", {
        "status": "in_progress",
        "labors": [{"labor_id": labor_id, "description": "Manager reopen", "parts": []}],
    })
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert_reopened()

    # Механик тем же статус-эндпоинтом отметки НЕ сбрасывает (форс in_progress).
    all_done()
    resp = _post_json(client, f"/work_orders/api/work_orders/{wo_id}/status", {"status": "in_progress"})
    assert resp.status_code == 200
    assert shop_db.work_orders.find_one({"_id": ObjectId(wo_id)})["mechanic_done"] is True

    _deactivate_wos(mongo, wo_id)


# ── закреплённая цена пресета в механик-режиме ──────────────────────


def test_mechanic_preset_uses_pinned_part_price(client, mech_seed, mongo):
    """Пресет с ручной (закреплённой) ценой парта: механик шлёт только
    part_id/qty, но сервер ставит закреплённую цену — как при применении
    того же пресета менеджером на вебе. Кастомер с «override part selling
    price» по-прежнему получает цену по своей шкале; та же запчасть без
    пресета идёт по selling price каталога."""
    from app.blueprints.work_orders.services.mobile_editor import suggest_part_price

    shop_db = mongo[SHOP_A_DB]
    shop_id = mech_seed["customer"]["shop_id"]
    part = mech_seed["part"]  # selling_price 99.5

    preset_id = shop_db.wo_presets.insert_one({
        "shop_id": shop_id, "name": "Pinned price preset", "labor_hours": 1,
        "labor_rate_code": "standard", "is_active": True,
        "parts": [{
            "part_id": str(part["_id"]), "part_number": part["part_number"],
            "description": part["description"], "qty": 1,
            "cost": 40.0, "price": 101.0, "price_overridden": True,
        }],
    }).inserted_id
    # Override кастомера действует только при наличии прайс-матрицы (как и
    # на вебе): markup 50% -> cost 40 даёт 60.
    rules_id = shop_db.parts_pricing_rules.insert_one({
        "shop_id": shop_id, "mode": "markup",
        "rules": [{"from": 0, "to": None, "value_percent": 50}],
        "is_default": True, "is_active": True, "created_at": _now(),
    }).inserted_id
    wo_ids = []
    try:
        login_mechanic(client)

        def _create(description, part_ref):
            resp = _post_json(client, "/work_orders/api/mechanic/work_orders", {
                "customer_id": str(mech_seed["customer"]["_id"]),
                "unit_id": str(mech_seed["unit"]["_id"]),
                "unit_mileage": 100000,
                "allow_duplicate_unit_wo": True,
                "labors": [
                    {"description": description, "preset_id": str(preset_id),
                     "parts": [{**part_ref, "qty": 1}]},
                    {"description": "Plain job",
                     "parts": [{"part_id": str(part["_id"]), "qty": 1}]},
                ],
            })
            assert resp.status_code == 200, resp.get_data(as_text=True)
            data = resp.get_json()
            assert data["ok"] is True
            wo_ids.append(data["id"])
            return shop_db.work_orders.find_one({"_id": ObjectId(data["id"])})

        wo = _create("Pinned job", {"part_id": str(part["_id"]), "part_number": part["part_number"]})
        preset_block, plain_block = wo["labors"]
        assert preset_block["parts"][0]["price"] == 101.0
        assert preset_block["parts"][0]["cost"] == 40.0
        assert plain_block["parts"][0]["price"] == 99.5

        # Парт из пресета прислан только номером (устаревший part_id) —
        # закреплённая цена всё равно находится.
        wo_pn = _create("Pinned job by number", {"part_number": part["part_number"]})
        assert wo_pn["labors"][0]["parts"][0]["price"] == 101.0

        # Кастомер со своей шкалой: закреплённая цена не применяется.
        shop_db.customers.update_one(
            {"_id": mech_seed["customer"]["_id"]},
            {"$set": {"override_part_selling_price": True}},
        )
        expected = suggest_part_price(shop_db, shop_id, mech_seed["customer"]["_id"], part)
        assert expected == 60.0
        wo2 = _create("Pinned job, override customer", {"part_id": str(part["_id"])})
        assert wo2["labors"][0]["parts"][0]["price"] == expected
        assert wo2["labors"][1]["parts"][0]["price"] == expected
    finally:
        shop_db.customers.update_one(
            {"_id": mech_seed["customer"]["_id"]},
            {"$unset": {"override_part_selling_price": ""}},
        )
        shop_db.wo_presets.delete_one({"_id": preset_id})
        shop_db.parts_pricing_rules.delete_one({"_id": rules_id})
        if wo_ids:
            _deactivate_wos(mongo, *wo_ids)
