# -*- coding: utf-8 -*-
"""
Группы клиентов и PDF прямо из списка work orders.

Группы:
- справочник магазина (customer_groups): имя уникально без учёта регистра,
  двойной запрос создаёт одну группу, удаление оставляет клиентов без группы;
- поле Group формы клиента: существующая, «No group», «+ New group…»;
  форма без поля группу не трогает; чужая (другого магазина) группа не
  принимается;
- управление группами — право customers.edit; список — customers.view;
- фильтр списков groups / groups_mode: только выбранные, скрыть выбранные,
  псевдо-группа «No group»; работает в списке клиентов, в списке WO (включая
  закреплённую группу In Work и тоталы), в сметах и платежах;
- фильтр рисуется только когда в магазине есть хотя бы одна группа;
- импорт / экспорт клиентов знают колонку Group.

PDF: кнопка в строке списка ведёт на download-pdf?download=1 — ответ
«attachment» (файл сохраняется), без параметра — по-прежнему «inline».
"""
from __future__ import annotations

import csv
import io
import json
import re
import threading
from datetime import datetime, timezone

import pytest
from bson import ObjectId
from pymongo import MongoClient
from werkzeug.security import generate_password_hash

from tests.conftest import SHOP_A_DB, TENANT_A_DB, TEST_MONGO_URI, get_csrf_token, login

PREFIX = "CG "  # все клиенты модуля — с этим префиксом
ADDRESS = "77 Group Street, Springfield"
PASSWORD = "password123"
VIEWER = "cg.viewer@test.local"
VIEWER_ROLE = "cg_viewer"
PAYMENT_NOTE = "CG test payment"


def _now():
    return datetime.now(timezone.utc)


@pytest.fixture(scope="module")
def mongo():
    client = MongoClient(TEST_MONGO_URI, serverSelectionTimeoutMS=3000)
    yield client
    client.close()


@pytest.fixture(scope="module")
def viewer(seed, mongo):
    """Пользователь, который видит клиентов и WO (с ценами — иначе это
    механик-режим со своим списком), но не правит клиентов и не выгружает PDF."""
    tdb = mongo[TENANT_A_DB]
    tdb.roles.update_one(
        {"key": VIEWER_ROLE},
        {"$set": {"key": VIEWER_ROLE, "name": "Customers viewer", "is_system": False,
                  "permissions": ["customers.view", "work_orders.view", "work_orders.view_costs"]}},
        upsert=True,
    )
    user = {
        "_id": ObjectId(), "email": VIEWER, "password_hash": generate_password_hash(PASSWORD),
        "first_name": "Vera", "last_name": "Viewer", "is_active": True,
        "tenant_id": seed["tenant_a"]["_id"], "shop_ids": [str(seed["shop_a"]["_id"])],
        "role": VIEWER_ROLE, "created_at": _now(),
    }
    mongo["roobico_test_master"].users.insert_one(user)
    return user


@pytest.fixture()
def clean(seed, mongo):
    """Чистый лист: ни групп, ни клиентов / WO модуля — до и после теста."""
    shop_db = mongo[SHOP_A_DB]

    def wipe():
        ids = [c["_id"] for c in shop_db.customers.find(
            {"company_name": {"$regex": "^" + re.escape(PREFIX)}}, {"_id": 1})]
        wo_ids = [w["_id"] for w in shop_db.work_orders.find({"customer_id": {"$in": ids}}, {"_id": 1})]
        shop_db.work_order_payments.delete_many({"work_order_id": {"$in": wo_ids}})
        # платежи модуля — ещё и по метке: WO, удалённый тестом напрямую,
        # оставил бы платёж-сироту следующим тестам
        shop_db.work_order_payments.delete_many({"notes": PAYMENT_NOTE})
        shop_db.work_orders.delete_many({"_id": {"$in": wo_ids}})
        shop_db.units.delete_many({"customer_id": {"$in": ids}})
        shop_db.customers.delete_many({"_id": {"$in": ids}})
        shop_db.customer_groups.delete_many({})
        shop_db.creation_claims.delete_many({"kind": "customer_group"})

    wipe()
    yield shop_db
    wipe()


def _group(shop_db, seed, name, shop=None):
    shop = shop or seed["shop_a"]
    doc = {"_id": ObjectId(), "shop_id": shop["_id"], "tenant_id": shop.get("tenant_id"),
           "name": name, "name_key": name.casefold(), "created_at": _now(), "updated_at": _now()}
    shop_db.customer_groups.insert_one(doc)
    return doc


def _customer(shop_db, seed, name, group=None, **extra):
    doc = {
        "_id": ObjectId(), "shop_id": seed["shop_a"]["_id"], "tenant_id": seed["tenant_a"]["_id"],
        "company_name": PREFIX + name, "contacts": [], "address": ADDRESS, "taxable": False,
        "default_labor_rate": seed["labor_rate"]["_id"], "is_active": True,
        "created_at": _now(), "updated_at": _now(),
    }
    if group is not None:
        doc["group_id"] = group["_id"]
    doc.update(extra)
    shop_db.customers.insert_one(doc)
    return doc


def _wo(shop_db, seed, customer, number, total=100.0, status="open", **extra):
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


def _form(client, url, data):
    data = dict(data)
    data["csrf_token"] = get_csrf_token(client)
    return client.post(url, data=data, follow_redirects=True)


def _json(client, url, payload=None):
    return client.post(url, json=payload or {}, headers={"X-CSRFToken": get_csrf_token(client)})


def _create_form(name, **extra):
    data = {"company_name": PREFIX + name, "address": ADDRESS}
    data.update(extra)
    return data


def _names_on_page(html):
    """Имена клиентов модуля в таблице страницы Customers."""
    return set(re.findall(re.escape(PREFIX) + r"[A-Za-z0-9 ]+?(?=\s*</a>)", html))


def _wo_numbers(html):
    return {int(n) for n in re.findall(r'<span class="badge text-bg-secondary">(\d+)</span>', html)}


# ───────────────────────── справочник ─────────────────────────


def test_group_name_is_cleaned_and_unique_without_case(app, seed, clean):
    from app.blueprints.customers.services import groups as g

    with app.app_context():
        first, created = g.get_or_create_group(clean, seed["shop_a"], "  Fleet   Accounts ")
        again, created_again = g.get_or_create_group(clean, seed["shop_a"], "FLEET accounts")
        empty, created_empty = g.get_or_create_group(clean, seed["shop_a"], "   ")

    assert created is True and first["name"] == "Fleet Accounts"
    assert created_again is False and again["_id"] == first["_id"]
    assert empty is None and created_empty is False
    assert clean.customer_groups.count_documents({}) == 1
    assert g.clean_group_name("x" * 200) == "x" * g.GROUP_NAME_MAX


def test_two_simultaneous_requests_create_one_group(app, seed, clean):
    """Двойной клик по Save с новой группой: группа одна, оба запроса её получают."""
    from app.blueprints.customers.services import groups as g

    results = []
    barrier = threading.Barrier(2)

    def worker():
        with app.app_context():
            barrier.wait()
            results.append(g.get_or_create_group(clean, seed["shop_a"], "Dealers"))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert clean.customer_groups.count_documents({"name_key": "dealers"}) == 1
    assert len({r[0]["_id"] for r in results}) == 1
    assert sorted(r[1] for r in results) == [False, True]


def test_filter_parsing_and_conditions(seed, clean):
    from app.blueprints.customers.services import groups as g

    fleet, dealers, internal = (_group(clean, seed, n) for n in ("Fleet", "Dealers", "Internal"))
    groups = g.list_groups(clean, seed["shop_a"]["_id"])
    assert [x["name"] for x in groups] == ["Dealers", "Fleet", "Internal"]

    def cond(query):
        return g.customers_condition(g.parse_group_filter(query, groups), groups)

    assert cond({}) is None
    assert cond({"groups": ""}) is None
    assert cond({"groups": str(ObjectId())}) is None  # удалённая группа — фильтра нет
    assert cond({"groups": str(fleet["_id"])}) == {"group_id": {"$in": [fleet["_id"]]}}
    assert cond({"groups": str(fleet["_id"]), "groups_mode": "exclude"}) == {"group_id": {"$nin": [fleet["_id"]]}}
    # «без группы» — не входит ни в одну существующую группу
    assert cond({"groups": "none"}) == {
        "group_id": {"$nin": [dealers["_id"], fleet["_id"], internal["_id"]]}}
    assert cond({"groups": f"{fleet['_id']},none"}) == {
        "group_id": {"$nin": [dealers["_id"], internal["_id"]]}}
    assert cond({"groups": f"{fleet['_id']},none", "groups_mode": "exclude"}) == {
        "group_id": {"$in": [dealers["_id"], internal["_id"]]}}

    filt = g.parse_group_filter({"groups": f"none,{internal['_id']},{fleet['_id']}", "groups_mode": "exclude"}, groups)
    ctx = g.filter_context(filt, groups)
    assert ctx["active"] and ctx["mode"] == "exclude"
    assert ctx["param"] == f"{fleet['_id']},{internal['_id']},none"
    assert ctx["label"] == "Groups: all but Fleet, Internal +1"
    assert g.filter_context(g.parse_group_filter({}, groups), groups)["label"] == "Groups"
    # нет групп — нет и фильтра, что бы ни стояло в адресе
    assert g.parse_group_filter({"groups": "none"}, []).active is False
    assert g.filter_context(g.parse_group_filter({"groups": "none"}, []), []) is None


# ───────────────────────── форма клиента ─────────────────────────


def test_no_groups_no_filter_on_the_lists(client, seed, clean):
    _customer(clean, seed, "Lonely")
    login(client)
    customers = client.get("/customers").get_data(as_text=True)
    work_orders = client.get("/work_orders").get_data(as_text=True)
    assert PREFIX + "Lonely" in customers
    assert "data-group-filter" not in customers and "data-group-filter" not in work_orders
    # адрес с фильтром от удалённых групп ничего не прячет
    assert PREFIX + "Lonely" in client.get("/customers?groups=none&groups_mode=exclude").get_data(as_text=True)
    # поле Group в диалоге Add Customer есть всегда — с него группы и начинаются
    assert 'name="group_id"' in customers and '<option value="__new__">' in customers
    assert 'id="customerGroupsModal"' in customers


def test_create_customer_with_a_new_group(client, seed, clean):
    login(client)
    html = _form(client, "/customers/create", _create_form(
        "Acme Hauling", group_id="__new__", new_group_name="  Fleet ")).get_data(as_text=True)
    assert "Customer created successfully." in html

    group = clean.customer_groups.find_one({"name_key": "fleet"})
    customer = clean.customers.find_one({"company_name": PREFIX + "Acme Hauling"})
    assert group["name"] == "Fleet" and group["shop_id"] == seed["shop_a"]["_id"]
    assert customer["group_id"] == group["_id"]

    # группа появилась — на странице есть фильтр и бейдж у клиента
    assert "data-group-filter" in html
    assert re.search(r'title="Customer group">Fleet</span>', html)

    # вторая «новая» группа с тем же именем — та же группа
    _form(client, "/customers/create", _create_form("Bolt Freight", group_id="__new__", new_group_name="FLEET"))
    assert clean.customer_groups.count_documents({}) == 1
    assert clean.customers.find_one({"company_name": PREFIX + "Bolt Freight"})["group_id"] == group["_id"]


def test_create_customer_with_existing_group_or_without(client, seed, clean):
    fleet = _group(clean, seed, "Fleet")
    login(client)
    _form(client, "/customers/create", _create_form("With Group", group_id=str(fleet["_id"])))
    _form(client, "/customers/create", _create_form("No Group", group_id=""))
    _form(client, "/customers/create", _create_form("Old Form"))  # формы без поля

    assert clean.customers.find_one({"company_name": PREFIX + "With Group"})["group_id"] == fleet["_id"]
    assert clean.customers.find_one({"company_name": PREFIX + "No Group"})["group_id"] is None
    assert clean.customers.find_one({"company_name": PREFIX + "Old Form"})["group_id"] is None


def test_create_customer_refuses_bad_group(client, seed, clean, mongo):
    other_shop_group = _group(clean, seed, "Foreign", shop=seed["shop_b"])
    login(client)

    html = _form(client, "/customers/create", _create_form("Ghost", group_id=str(ObjectId()))).get_data(as_text=True)
    assert "no longer exists" in html
    html = _form(client, "/customers/create", _create_form("Alien", group_id=str(other_shop_group["_id"]))).get_data(as_text=True)
    assert "no longer exists" in html
    html = _form(client, "/customers/create", _create_form("Nameless", group_id="__new__", new_group_name="  ")).get_data(as_text=True)
    assert "Enter a name for the new customer group." in html

    assert clean.customers.count_documents({"company_name": {"$regex": "^" + re.escape(PREFIX)}}) == 0
    # отказ по имени клиента не оставляет после себя группу
    _form(client, "/customers/create", {"company_name": "", "address": ADDRESS,
                                       "group_id": "__new__", "new_group_name": "Orphan"})
    assert clean.customer_groups.count_documents({"name_key": "orphan"}) == 0


def test_edit_customer_group(client, seed, clean, mongo):
    fleet, dealers = _group(clean, seed, "Fleet"), _group(clean, seed, "Dealers")
    customer = _customer(clean, seed, "Editable", group=fleet)
    url = f"/customers/{customer['_id']}/update"
    base = {"company_name": customer["company_name"], "address": ADDRESS,
            "default_labor_rate": str(seed["labor_rate"]["_id"])}
    login(client)

    page = client.get(f"/customers/{customer['_id']}?tab=details").get_data(as_text=True)
    assert re.search(rf'<option value="{fleet["_id"]}" selected>Fleet</option>', page)
    assert ">Dealers</option>" in page and '<option value="__new__">' in page

    _form(client, url, dict(base, group_id=str(dealers["_id"])))
    assert clean.customers.find_one({"_id": customer["_id"]})["group_id"] == dealers["_id"]
    event = mongo["roobico_test_master"].audit_journal.find_one(
        {"entity_type": "customer", "entity_id": str(customer["_id"])}, sort=[("_id", -1)])
    change = next(c for c in event["changes"] if c["label"] == "Group")
    assert (change["old"], change["new"]) == ("Fleet", "Dealers")

    # страница, открытая до появления поля: группу не трогает
    _form(client, url, base)
    assert clean.customers.find_one({"_id": customer["_id"]})["group_id"] == dealers["_id"]

    # новая группа прямо из правки
    _form(client, url, dict(base, group_id="__new__", new_group_name="Internal"))
    internal = clean.customer_groups.find_one({"name_key": "internal"})
    assert clean.customers.find_one({"_id": customer["_id"]})["group_id"] == internal["_id"]

    # снять группу
    html = _form(client, url, dict(base, group_id="")).get_data(as_text=True)
    assert clean.customers.find_one({"_id": customer["_id"]})["group_id"] is None
    assert "Customer updated successfully." in html

    # несуществующая группа — отказ, прежнее значение на месте
    html = _form(client, url, dict(base, group_id=str(ObjectId()))).get_data(as_text=True)
    assert "no longer exists" in html
    assert clean.customers.find_one({"_id": customer["_id"]})["group_id"] is None


def test_json_customer_update_keeps_the_group(client, seed, clean):
    """AJAX-правка клиента (страница WO) про группы не знает и не снимает их."""
    fleet = _group(clean, seed, "Fleet")
    customer = _customer(clean, seed, "Ajax", group=fleet)
    login(client)
    resp = _json(client, f"/customers/api/{customer['_id']}/update",
                 {"company_name": customer["company_name"], "address": ADDRESS, "contacts": []})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert clean.customers.find_one({"_id": customer["_id"]})["group_id"] == fleet["_id"]


# ───────────────────────── управление группами ─────────────────────────


def test_groups_api_add_rename_delete(client, seed, clean):
    login(client)
    assert client.get("/customers/api/groups").get_json() == {"ok": True, "groups": []}

    created = _json(client, "/customers/api/groups", {"name": " Fleet "}).get_json()
    assert created["ok"] and created["group"]["name"] == "Fleet"
    fleet_id = created["group"]["id"]
    dealers_id = _json(client, "/customers/api/groups", {"name": "Dealers"}).get_json()["group"]["id"]

    dup = _json(client, "/customers/api/groups", {"name": "fleet"})
    assert dup.status_code == 409 and "already exists" in dup.get_json()["error"]
    assert _json(client, "/customers/api/groups", {"name": "  "}).status_code == 400

    a = _customer(clean, seed, "In Fleet A", group={"_id": ObjectId(fleet_id)})
    b = _customer(clean, seed, "In Fleet B", group={"_id": ObjectId(fleet_id)}, is_active=False)
    c = _customer(clean, seed, "In Dealers", group={"_id": ObjectId(dealers_id)})
    listed = client.get("/customers/api/groups").get_json()["groups"]
    assert [(g["name"], g["customers"]) for g in listed] == [("Dealers", 1), ("Fleet", 2)]

    # переименование: занятое имя — отказ; правка регистра — можно
    clash = _json(client, f"/customers/api/groups/{fleet_id}/rename", {"name": "DEALERS"})
    assert clash.status_code == 409
    assert _json(client, f"/customers/api/groups/{fleet_id}/rename", {"name": "FLEET"}).get_json()["group"]["name"] == "FLEET"
    renamed = _json(client, f"/customers/api/groups/{fleet_id}/rename", {"name": "Fleet Accounts"}).get_json()
    assert renamed["group"]["name"] == "Fleet Accounts"
    assert _json(client, f"/customers/api/groups/{fleet_id}/rename", {"name": ""}).status_code == 400
    assert _json(client, f"/customers/api/groups/{ObjectId()}/rename", {"name": "X"}).status_code == 404

    # удаление: клиенты остаются, группа с них снята
    deleted = _json(client, f"/customers/api/groups/{fleet_id}/delete").get_json()
    assert deleted == {"ok": True, "customers_released": 2}
    assert clean.customer_groups.count_documents({"_id": ObjectId(fleet_id)}) == 0
    assert clean.customers.find_one({"_id": a["_id"]})["group_id"] is None
    assert clean.customers.find_one({"_id": b["_id"]})["group_id"] is None
    assert clean.customers.find_one({"_id": c["_id"]})["group_id"] == ObjectId(dealers_id)
    assert _json(client, f"/customers/api/groups/{fleet_id}/delete").status_code == 404


def test_groups_of_another_shop_are_invisible(client, seed, clean):
    foreign = _group(clean, seed, "Foreign", shop=seed["shop_b"])
    _group(clean, seed, "Fleet")
    login(client)
    assert [g["name"] for g in client.get("/customers/api/groups").get_json()["groups"]] == ["Fleet"]
    assert _json(client, f"/customers/api/groups/{foreign['_id']}/rename", {"name": "Mine"}).status_code == 404
    assert _json(client, f"/customers/api/groups/{foreign['_id']}/delete").status_code == 404
    assert clean.customer_groups.find_one({"_id": foreign["_id"]})["name"] == "Foreign"
    assert "Foreign" not in client.get("/customers").get_data(as_text=True)


def test_managing_groups_needs_customers_edit(client, seed, clean, viewer):
    fleet = _group(clean, seed, "Fleet")
    login(client, VIEWER, PASSWORD)

    assert client.get("/customers/api/groups").status_code == 200
    for url, payload in (
        ("/customers/api/groups", {"name": "Sneaky"}),
        (f"/customers/api/groups/{fleet['_id']}/rename", {"name": "Sneaky"}),
        (f"/customers/api/groups/{fleet['_id']}/delete", {}),
    ):
        resp = _json(client, url, payload)
        assert resp.status_code == 403, url
    assert [g["name"] for g in clean.customer_groups.find({})] == ["Fleet"]

    page = client.get("/customers").get_data(as_text=True)
    assert 'id="customerGroupsModal"' not in page  # кнопки Groups у него нет
    assert "data-group-filter" in page             # а фильтр — есть


# ───────────────────────── фильтр: клиенты ─────────────────────────


@pytest.fixture()
def grouped(seed, clean):
    """Fleet: Alpha, Bravo; Dealers: Charlie; без группы: Delta, Echo
    (у Echo ссылка на удалённую группу)."""
    fleet, dealers = _group(clean, seed, "Fleet"), _group(clean, seed, "Dealers")
    customers = {
        "Alpha": _customer(clean, seed, "Alpha", group=fleet),
        "Bravo": _customer(clean, seed, "Bravo", group=fleet),
        "Charlie": _customer(clean, seed, "Charlie", group=dealers),
        "Delta": _customer(clean, seed, "Delta"),
        "Echo": _customer(clean, seed, "Echo", group={"_id": ObjectId()}),
    }
    return {"db": clean, "fleet": fleet, "dealers": dealers, "customers": customers}


@pytest.mark.parametrize("query, expected", [
    ("", {"Alpha", "Bravo", "Charlie", "Delta", "Echo"}),
    ("groups={fleet}", {"Alpha", "Bravo"}),
    ("groups={fleet},{dealers}", {"Alpha", "Bravo", "Charlie"}),
    ("groups=none", {"Delta", "Echo"}),
    ("groups={dealers},none", {"Charlie", "Delta", "Echo"}),
    ("groups={fleet}&groups_mode=exclude", {"Charlie", "Delta", "Echo"}),
    ("groups={fleet},{dealers}&groups_mode=exclude", {"Delta", "Echo"}),
    ("groups=none&groups_mode=exclude", {"Alpha", "Bravo", "Charlie"}),
    ("groups={fleet},none&groups_mode=exclude", {"Charlie"}),
    ("groups={fleet},{dealers},none&groups_mode=exclude", set()),
    ("groups={fleet}&q=bravo", {"Bravo"}),
    ("groups={fleet}&groups_mode=exclude&q=bravo", set()),
])
def test_customers_list_group_filter(client, grouped, query, expected):
    login(client)
    query = query.format(fleet=grouped["fleet"]["_id"], dealers=grouped["dealers"]["_id"])
    html = client.get("/customers?" + query).get_data(as_text=True)
    assert _names_on_page(html) == {PREFIX + n for n in expected}


def test_customers_list_filter_control_shows_its_state(client, grouped):
    login(client)
    fleet = str(grouped["fleet"]["_id"])

    plain = client.get("/customers").get_data(as_text=True)
    assert re.search(r'<input type="hidden" name="groups" value="" disabled />', plain)
    assert re.search(r'<input type="hidden" name="groups_mode" value="only" disabled />', plain)
    assert ">Groups</button>" in plain

    html = client.get(f"/customers?groups={fleet},none&groups_mode=exclude").get_data(as_text=True)
    assert f'<input type="hidden" name="groups" value="{fleet},none"  />' in html
    assert '<input type="hidden" name="groups_mode" value="exclude"  />' in html
    assert ">Groups: all but Fleet, No group</button>" in html
    assert re.search(rf'value="{fleet}" data-group-option checked', html)
    assert re.search(r'value="none" data-group-option checked', html)
    assert re.search(rf'value="{grouped["dealers"]["_id"]}" data-group-option >', html)
    # режим — две кнопки, нажата «All except»
    assert re.search(r'flex-fill active"\s+data-group-mode-option="exclude" aria-pressed="true"', html)
    assert re.search(r'flex-fill"\s+data-group-mode-option="only" aria-pressed="false"', html)
    assert re.search(r'flex-fill active"\s+data-group-mode-option="only" aria-pressed="true"', plain)
    assert ">Show only</button>" in plain and ">All except</button>" in plain
    assert ">Reset</a>" in html  # включённый фильтр можно сбросить
    assert "No customers match these filters" not in html

    none_left = client.get(f"/customers?groups={fleet}&q=zzzz").get_data(as_text=True)
    assert "No customers match these filters" in none_left


def test_customers_list_filter_survives_pagination(client, seed, clean):
    fleet = _group(clean, seed, "Fleet")
    for i in range(3):
        _customer(clean, seed, f"Paged {i}", group=fleet)
    _customer(clean, seed, "Paged Other")
    login(client)
    html = client.get(f"/customers?groups={fleet['_id']}&per_page=2").get_data(as_text=True)
    assert "Page 1 of 2 · 3 total" in html
    assert f"groups={fleet['_id']}" in re.search(r'href="([^"]+)">Next</a>', html).group(1)


# ───────────────────────── фильтр: work orders ─────────────────────────


@pytest.fixture()
def grouped_wos(seed, grouped):
    db, c = grouped["db"], grouped["customers"]
    wos = {
        "alpha": _wo(db, seed, c["Alpha"], 910001, total=100.0),
        "bravo_inwork": _wo(db, seed, c["Bravo"], 910002, total=200.0, status="in_progress"),
        "charlie": _wo(db, seed, c["Charlie"], 910003, total=400.0),
        "delta": _wo(db, seed, c["Delta"], 910004, total=800.0),
        "alpha_estimate": _wo(db, seed, c["Alpha"], 910005, total=50.0, status="estimate"),
        "delta_estimate": _wo(db, seed, c["Delta"], 910006, total=60.0, status="estimate"),
    }
    payments = [
        {"_id": ObjectId(), "shop_id": seed["shop_a"]["_id"], "work_order_id": wos[key]["_id"],
         "amount": amount, "payment_method": "cash", "is_active": True, "notes": PAYMENT_NOTE,
         "payment_date": _now(), "created_at": _now()}
        for key, amount in (("alpha", 11.0), ("charlie", 22.0), ("delta", 33.0))
    ]
    db.work_order_payments.insert_many(payments)
    return dict(grouped, wos=wos)


def _mine(numbers):
    return {n for n in numbers if 910000 < n < 910100}


@pytest.mark.parametrize("query, expected, total", [
    # total — без WO Bravo ($200): он в группе In Work, а она в тоталы не входит.
    ("", {910001, 910002, 910003, 910004}, None),
    ("groups={fleet}", {910001, 910002}, "100.00"),
    ("groups={dealers}", {910003}, "400.00"),
    ("groups=none", {910004}, None),
    ("groups={fleet}&groups_mode=exclude", {910003, 910004}, None),
    ("groups={fleet},{dealers}&groups_mode=exclude", {910004}, None),
    ("groups=none&groups_mode=exclude", {910001, 910002, 910003}, "500.00"),
    ("groups={fleet},{dealers},none&groups_mode=exclude", set(), None),
])
def test_work_orders_list_group_filter(client, grouped_wos, query, expected, total):
    login(client)
    query = query.format(fleet=grouped_wos["fleet"]["_id"], dealers=grouped_wos["dealers"]["_id"])
    html = client.get("/work_orders?" + query).get_data(as_text=True)
    assert _mine(_wo_numbers(html)) == expected
    if total:
        # тоталы под списком считаются по тому же фильтру (строки ниже группы In Work)
        assert re.search(r"Total: <strong>\$" + re.escape(total) + "</strong>", html)
    # закреплённая группа In Work подчиняется фильтру: WO Bravo виден только с Fleet
    assert ("In Work · taken by mechanics" in html) == (910002 in expected)


def test_work_orders_page_has_the_filter_on_every_tab_and_in_pagination(client, seed, grouped_wos):
    db, fleet = grouped_wos["db"], grouped_wos["fleet"]
    for i in range(3):
        _wo(db, seed, grouped_wos["customers"]["Alpha"], 910010 + i)
    login(client)
    html = client.get(f"/work_orders?groups={fleet['_id']}&groups_mode=exclude&per_page=1").get_data(as_text=True)
    assert html.count("data-group-filter") == 3  # Work Orders, Payments, Estimates
    assert html.count(f'name="groups" value="{fleet["_id"]}"') == 3
    next_href = re.search(r'href="([^"]+)">Next</a>', html).group(1)
    assert f"groups={fleet['_id']}" in next_href and "groups_mode=exclude" in next_href


def test_estimates_and_payments_follow_the_group_filter(client, grouped_wos):
    login(client)
    fleet = grouped_wos["fleet"]["_id"]

    def estimates(query):
        data = client.get("/work_orders/api/estimates?date_preset=all_time&" + query).get_json()
        return _mine({int(e["wo_number"]) for e in data["estimates"]})

    assert estimates("") == {910005, 910006}
    assert estimates(f"groups={fleet}") == {910005}
    assert estimates(f"groups={fleet}&groups_mode=exclude") == {910006}
    assert estimates("groups=none") == {910006}

    def payments(query):
        data = client.get("/work_orders/api/work_orders/all-payments?date_preset=all_time&" + query).get_json()
        assert data["ok"], data
        return sorted(p["amount"] for p in data["payments"] if p["amount"] in (11.0, 22.0, 33.0))

    assert payments("") == [11.0, 22.0, 33.0]
    assert payments(f"groups={fleet}") == [11.0]
    assert payments(f"groups={fleet}&groups_mode=exclude") == [22.0, 33.0]
    assert payments("groups=none") == [33.0]
    assert payments("groups=none&groups_mode=exclude") == [11.0, 22.0]


# ───────────────────────── импорт / экспорт ─────────────────────────


def test_import_and_export_know_the_group_column(client, seed, clean):
    existing = _group(clean, seed, "Fleet")
    login(client)
    csv_text = (
        "Company Name,Address,Group\n"
        f'{PREFIX}Imported One,"{ADDRESS}",fleet\n'
        f'{PREFIX}Imported Two,"{ADDRESS}",Brokers\n'
        f'{PREFIX}Imported Three,"{ADDRESS}",\n'
    )
    resp = client.post("/import-export/import", data={
        "csrf_token": get_csrf_token(client), "entity_type": "customers",
        "mapping": json.dumps({"Company Name": "company_name", "Address": "address", "Group": "group_name"}),
        "file": (io.BytesIO(csv_text.encode("utf-8")), "customers.csv"),
    }, content_type="multipart/form-data")
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert resp.get_json()["imported"] == 3

    brokers = clean.customer_groups.find_one({"name_key": "brokers"})
    assert brokers is not None and clean.customer_groups.count_documents({}) == 2
    by_name = {c["company_name"]: c for c in clean.customers.find(
        {"company_name": {"$regex": "^" + re.escape(PREFIX) + "Imported"}})}
    assert by_name[PREFIX + "Imported One"]["group_id"] == existing["_id"]
    assert by_name[PREFIX + "Imported Two"]["group_id"] == brokers["_id"]
    assert not by_name[PREFIX + "Imported Three"].get("group_id")

    exported = client.get("/import-export/export/customers?fmt=csv").get_data(as_text=True)
    header = exported.splitlines()[0].lstrip("\ufeff")
    assert "Pricing Scale Name,Group,Taxable" in header
    column = header.split(",").index("Group")
    parsed = {r[0]: r for r in csv.reader(io.StringIO(exported.lstrip("\ufeff")))}
    assert parsed[PREFIX + "Imported One"][column] == "Fleet"
    assert parsed[PREFIX + "Imported Two"][column] == "Brokers"
    assert parsed[PREFIX + "Imported Three"][column] == ""


# ───────────────────────── PDF из списка ─────────────────────────


def test_list_pdf_button_downloads_a_file(client, seed, grouped_wos):
    login(client)
    wo = grouped_wos["wos"]["alpha"]
    html = client.get("/work_orders").get_data(as_text=True)
    link = re.search(
        r'<a class="[^"]*js-download-wo-pdf"\s+href="([^"]+)"\s+download="([^"]+)"', html)
    assert link, "PDF button is missing from the list row"
    href = next(m for m in re.findall(r'js-download-wo-pdf"\s+href="([^"]+)"', html) if str(wo["_id"]) in m)
    assert href.endswith("download=1") and 'target="_blank"' not in re.search(
        r'<a class="[^"]*js-download-wo-pdf"[^>]*>', html).group(0)
    assert f'download="WorkOrder-{wo["wo_number"]}.pdf"' in html

    resp = client.get(href)
    assert resp.status_code == 200 and resp.mimetype == "application/pdf"
    assert resp.headers["Content-Disposition"] == f'attachment; filename="WorkOrder-{wo["wo_number"]}.pdf"'
    assert resp.data[:4] == b"%PDF"

    # кнопка Download PDF на странице WO по-прежнему открывает PDF во вкладке
    inline = client.get(f"/work_orders/api/work_orders/{wo['_id']}/download-pdf")
    assert inline.headers["Content-Disposition"].startswith("inline;")

    estimate = grouped_wos["wos"]["alpha_estimate"]
    resp = client.get(f"/work_orders/api/work_orders/{estimate['_id']}/download-pdf?download=1")
    assert resp.headers["Content-Disposition"] == f'attachment; filename="Estimate-{estimate["wo_number"]}.pdf"'


def test_list_pdf_button_needs_export_permission(client, seed, grouped_wos, viewer):
    login(client, VIEWER, PASSWORD)
    html = client.get("/work_orders").get_data(as_text=True)
    assert "910001" in html and "js-download-wo-pdf" not in html
    wo = grouped_wos["wos"]["alpha"]
    assert client.get(f"/work_orders/api/work_orders/{wo['_id']}/download-pdf?download=1").status_code == 403


# ───────────────────────── AI-помощник и справка ─────────────────────────


def test_assistant_can_read_groups_and_schema_describes_them():
    """Помощник отвечает на «сколько клиентов в группе Fleet» только если
    коллекция в реестре, а связь customers.group_id → customer_groups есть в
    схеме (иначе модель фильтрует по несуществующему полю и получает ноль)."""
    from pathlib import Path

    from app.blueprints.assistant.services import data_tools

    assert data_tools.COLLECTIONS["customer_groups"] == {"perm": "customers.view", "costs_perm": None}
    assert "customer_groups" in data_tools.allowed_collections({"customers.view"})
    assert "customer_groups" not in data_tools.allowed_collections({"parts.view"})

    schema = " ".join(
        (Path(data_tools.__file__).parent / "db_schema.md").read_text(encoding="utf-8").split())
    assert "### customer_groups" in schema
    assert "`group_id` → customer_groups" in schema
    # у групп нет is_active: фильтр по нему дал бы ложный ноль
    no_flag = schema.split("These collections have NO `is_active` field", 1)[1].split("In general", 1)[0]
    assert "customer_groups" in no_flag


def test_help_explains_groups_and_list_pdf():
    from pathlib import Path

    help_dir = Path(__file__).resolve().parents[1] / "app" / "help"

    def flat(name):
        return " ".join((help_dir / name).read_text(encoding="utf-8").split())

    customers = flat("customers.md")
    assert "## Customer groups" in customers
    for phrase in ("One group per customer", "only when the shop has at least one group",
                   "No group", "Deleting a group", "Import / Export"):
        assert phrase in customers, phrase

    work_orders = flat("work_orders.md")
    assert "Groups filter" in work_orders
    assert "PDF button in a row" in work_orders and "WorkOrder-<number>.pdf" in work_orders

    recipes = flat("recipes.md")
    for title in ("Download a work order PDF without opening it.",
                  "Sort customers into groups",
                  "Hide a group from the list",
                  "I don't see the Groups filter."):
        assert title in recipes, title

    assert "Scale Name, Group." in flat("settings.md")
