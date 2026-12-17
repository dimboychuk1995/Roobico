# -*- coding: utf-8 -*-
"""
Скидка на work order (totals.discount_type / discount_value / discount_total).

Одна скидка на весь WO, в долларах или процентах, до налога. База — работа +
shop supply + запчасти + misc (коры и налог не входят). Суммы Labor / Parts и
суммы блоков остаются до скидки; итог:
    grand_total = labor_total + parts_total − discount_total + sales_tax_total.

Что закреплено:
- расчёт (services/totals.py) и его зеркало в JS страницы WO;
- без скидки всё считается как раньше;
- право work_orders.apply_discount: без него скидку не поставить, не поменять
  и не снять — ни из формы, ни подделанным запросом;
- скидку не теряют пути, которые собирают тоталы на сервере (механик,
  transfer) и вкладка, открытая до того, как скидку поставил другой;
- платежи: скидка «в ноль» закрывает WO, скидка ниже оплаченного отклоняется;
- клиентские документы (PDF, письмо, портал, авторизация), список WO,
  экспорт и отчёты печатают скидку так, что суммы сходятся с итогом.
"""
from __future__ import annotations

import json
import re
import secrets
from datetime import datetime, timezone

import pytest
from bson import ObjectId
from flask import render_template
from pymongo import MongoClient
from werkzeug.security import generate_password_hash

from tests.conftest import OWNER_EMAIL, SHOP_A_DB, TENANT_A_DB, TEST_MONGO_URI, get_csrf_token, login
from tests.test_wo_concurrent_office import Mech, OfficeTab, _insert_wo, _post, _script_json
from tests.test_wo_details_js import _module_function, _node, _src

PASSWORD = "password123"  # тот же, что у Mech и у владельца из conftest
NO_DISCOUNT = "wd.advisor@test.local"
MECHANIC = "wd.mech@test.local"
NO_DISCOUNT_ROLE = "wd_no_discount"
TAX_RATE = 0.0825


def _now():
    return datetime.now(timezone.utc)


def _r2(v):
    return round(float(v or 0) + 1e-12, 2)


# ───────────────────────── расчёт ─────────────────────────


def _apply(totals, rate=0.10, taxable=True):
    from app.blueprints.work_orders.services.totals import _apply_sales_tax_to_totals

    return _apply_sales_tax_to_totals(totals, rate, taxable)


# WO со скриншота владельца: работа 497.05 + supply 44.75, запчасти 351.60.
SCREENSHOT = {"labor": 497.05, "shop_supply_total": 44.75, "parts": 351.60}


@pytest.mark.parametrize("taxable", [False, True])
def test_without_discount_totals_are_what_they_were(taxable):
    """Поле скидки пустое — ни одна сумма не меняется."""
    t = _apply(dict(SCREENSHOT), 0.10, taxable)
    tax = 35.16 if taxable else 0.0
    assert (t["labor_total"], t["parts_total"]) == (541.80, 351.60)
    assert t["sales_tax_total"] == tax
    assert t["grand_total"] == _r2(893.40 + tax)
    assert (t["discount_type"], t["discount_value"]) == ("amount", 0.0)
    assert (t["discount_total"], t["discount_taxable_total"]) == (0.0, 0.0)


def test_dollar_discount_comes_off_before_tax():
    """$50 со всего WO: на запчасти приходится 50 × 351.60 / 893.40 = 19.68,
    налог 10% — с 351.60 − 19.68."""
    t = _apply(dict(SCREENSHOT, discount_type="amount", discount_value=50))
    assert t["discount_total"] == 50.0
    assert t["discount_taxable_total"] == 19.68
    assert t["sales_tax_total"] == 33.19
    assert t["grand_total"] == 876.59
    # Суммы до скидки не тронуты.
    assert (t["labor_total"], t["parts_total"], t["labor"], t["parts"]) == (541.80, 351.60, 497.05, 351.60)

    untaxed = _apply(dict(SCREENSHOT, discount_type="amount", discount_value=50), 0.10, False)
    assert (untaxed["sales_tax_total"], untaxed["grand_total"]) == (0.0, 843.40)


def test_percent_discount():
    t = _apply(dict(SCREENSHOT, discount_type="percent", discount_value=10))
    assert (t["discount_type"], t["discount_value"]) == ("percent", 10.0)
    assert t["discount_total"] == 89.34
    assert t["discount_taxable_total"] == 35.16
    assert t["sales_tax_total"] == 31.64
    assert t["grand_total"] == 835.70


def test_help_example_half_labor_half_parts():
    """Пример из справки: работа 500 + запчасти 500, скидка 10% = $100,
    половина — на запчасти, налог с 450."""
    t = _apply({"labor": 500, "parts": 500, "discount_type": "percent", "discount_value": 10}, 0.08, True)
    assert (t["discount_total"], t["discount_taxable_total"]) == (100.0, 50.0)
    assert t["sales_tax_total"] == 36.0
    assert t["grand_total"] == 936.0


def test_cores_are_not_discounted():
    """Кор — залог, возвращается полной суммой: в базу скидки не входит."""
    t = _apply({"labor": 100, "parts": 200, "core_total": 50, "discount_type": "percent", "discount_value": 10})
    assert (t["labor_total"], t["parts_total"]) == (100.0, 250.0)
    assert t["discount_total"] == 30.0          # 10% от 100 + 200, без кора 50
    assert t["discount_taxable_total"] == 20.0  # доля запчастей 200 / 300
    assert t["sales_tax_total"] == 18.0
    assert t["grand_total"] == 338.0


def test_dollar_discount_never_exceeds_what_can_be_discounted():
    """Фиксированная скидка больше WO: итог не уходит в минус, коры остаются."""
    t = _apply({"labor": 100, "parts": 200, "core_total": 50, "discount_type": "amount", "discount_value": 99999})
    assert t["discount_value"] == 99999.0       # что ввёл пользователь
    assert t["discount_total"] == 300.0         # сколько реально снято
    assert t["sales_tax_total"] == 0.0
    assert t["grand_total"] == 50.0


@pytest.mark.parametrize("kind,value,expected", [
    ("percent", 250, ("percent", 100.0)),
    ("percent", "12.5", ("percent", 12.5)),
    ("AMOUNT", " 20 ", ("amount", 20.0)),
    ("amount", -5, ("amount", 0.0)),
    ("percent", 0, ("amount", 0.0)),      # «скидки нет» всегда в одном виде
    ("percent", "", ("amount", 0.0)),
    ("bogus", "abc", ("amount", 0.0)),
    (None, None, ("amount", 0.0)),
    ("amount", float("nan"), ("amount", 0.0)),
    ("amount", float("inf"), ("amount", 0.0)),
    ("percent", 0.004, ("amount", 0.0)),
])
def test_discount_input_is_normalized(kind, value, expected):
    from app.blueprints.work_orders.services.totals import normalize_discount_input

    assert normalize_discount_input(kind, value) == expected


def test_discount_total_from_the_client_is_not_trusted():
    """Сумму скидки сервер считает сам из типа и значения."""
    from app.blueprints.work_orders.services.totals import normalize_totals_payload

    n = normalize_totals_payload({
        "labor": 100, "parts": 50, "discount_type": "amount", "discount_value": 20, "discount_total": 9999,
    })
    assert n["discount_total"] == 20.0
    assert n["grand_total"] == 130.0


def test_align_keeps_the_discount_and_recounts_it_for_the_lines():
    from app.blueprints.work_orders.services.totals import align_totals_with_labors

    labors = [{"parts": [{"part_number": "A", "qty": 2, "price": 100.0}]}]
    a = align_totals_with_labors(
        {"labors": [{"labor": 300}], "discount_type": "percent", "discount_value": 10}, labors,
    )
    assert (a["labor_total"], a["parts_total"]) == (300.0, 200.0)
    assert (a["discount_type"], a["discount_value"], a["discount_total"]) == ("percent", 10.0, 50.0)
    assert a["grand_total"] == 450.0


def test_carry_discount_takes_only_the_definition():
    from app.blueprints.work_orders.services.totals import carry_discount

    stored = {"discount_type": "percent", "discount_value": 15, "discount_total": 77, "grand_total": 1}
    out = carry_discount({"labor": 10, "discount_type": "amount", "discount_value": 3}, stored)
    assert (out["discount_type"], out["discount_value"]) == ("percent", 15.0)
    assert "discount_total" not in out and out["labor"] == 10
    # WO без скидки / новый WO — скидка из формы стирается.
    cleared = carry_discount({"discount_type": "amount", "discount_value": 3}, None)
    assert (cleared["discount_type"], cleared["discount_value"]) == ("amount", 0.0)


@pytest.mark.parametrize("taxable", [False, True])
def test_largest_discount_keeps_the_total_at_the_paid_amount(taxable):
    """Скидка снижает и налог, поэтому «итог − оплачено» на WO с налогом —
    уже слишком много; подсказка даёт точную границу."""
    from app.blueprints.work_orders.services.totals import largest_discount_amount

    plain = _apply(dict(SCREENSHOT), 0.10, taxable)
    paid = 800.0
    best = largest_discount_amount(plain, paid)
    at_best = _apply(dict(plain, discount_type="amount", discount_value=best), 0.10, taxable)
    one_more = _apply(dict(plain, discount_type="amount", discount_value=_r2(best + 0.01)), 0.10, taxable)
    assert at_best["grand_total"] >= paid
    assert at_best["grand_total"] - paid <= 0.01
    assert one_more["grand_total"] < paid
    if taxable:
        assert best < _r2(plain["grand_total"] - paid)
    else:
        assert best == _r2(plain["grand_total"] - paid)
    assert largest_discount_amount(plain, plain["grand_total"] + 5) == 0.0


def test_js_discount_math_matches_the_server(tmp_path):
    """Страница WO считает скидку той же формулой, что сервер: иначе до
    перезагрузки показывала бы другие суммы, чем сохранены."""
    import subprocess

    from app.blueprints.work_orders.services.totals import (
        discount_base,
        discount_taxable_share,
        resolve_discount,
    )

    sums = [
        (541.80, 351.60, 0, 351.60), (100, 250, 50, 200), (893.45, 0, 0, 0), (0, 199.99, 0, 199.99),
        (33.33, 66.67, 0, 71.67), (1234.56, 789.01, 120, 669.01), (0, 0, 0, 0), (0.01, 0.02, 0, 0.02),
        (310.05, 77.77, 15, 62.77), (89.345, 10.005, 0, 10.005),
    ]
    values = [0, 0.01, 5, 7.5, 10, 12.345, 33.33, 50, 99.99, 100, 150, 893.4, 99999, -3, "", "abc"]
    cases = [[kind, value, {"laborTotal": s[0], "partsTotal": s[1], "coreTotal": s[2], "taxableBase": s[3]}]
             for kind in ("amount", "percent", "PERCENT", "") for value in values for s in sums]

    node = _node()
    script = (
        '"use strict";\n' + _module_function(_src(), "computeWoDiscount") + "\n"
        + "const cases = " + json.dumps(cases) + ";\n"
        + "process.stdout.write(JSON.stringify(cases.map((c) => computeWoDiscount(c[0], c[1], c[2]))));\n"
    )
    path = tmp_path / "wo_discount.js"
    path.write_text(script, encoding="utf-8")
    proc = subprocess.run([node, str(path)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    got = json.loads(proc.stdout)
    assert len(got) == len(cases)

    for (kind, value, s), js in zip(cases, got):
        totals = {"labor_total": s["laborTotal"], "parts_total": s["partsTotal"], "core_total": s["coreTotal"],
                  "discount_type": kind, "discount_value": value}
        py = resolve_discount(totals)
        share = discount_taxable_share(py["discount_total"], discount_base(totals), s["taxableBase"])
        assert (js["type"], js["value"], js["total"], js["taxableShare"]) == (
            py["discount_type"], py["discount_value"], py["discount_total"], share,
        ), (kind, value, s)


# ───────────────────────── права ─────────────────────────


def test_permission_is_in_the_catalog_and_default_roles():
    from app.constants.permissions import PERMISSION_GROUPS, PERMISSIONS, build_default_roles

    key = "work_orders.apply_discount"
    assert key in PERMISSIONS
    group = next(g for g in PERMISSION_GROUPS if g["key"] == "work_orders")
    assert key in group["items"]
    roles = {r["key"]: set(r["permissions"]) for r in build_default_roles()}
    for role in ("owner", "general_manager", "manager"):
        assert key in roles[role], role
    for role in ("parts_manager", "senior_mechanic", "mechanic", "viewer"):
        assert key not in roles[role], role


def test_mechanic_list_strips_the_discount():
    from app.blueprints.work_orders.services.mechanic_view import WO_LIST_MONEY_KEYS

    assert "discount_total" in WO_LIST_MONEY_KEYS


# ───────────────────────── окружение для HTTP ─────────────────────────


@pytest.fixture(scope="module")
def mongo():
    client = MongoClient(TEST_MONGO_URI, serverSelectionTimeoutMS=3000)
    yield client
    client.close()


@pytest.fixture(scope="module")
def wd(app, seed, mongo):
    """Облагаемый налогом клиент с юнитом, второй клиент (transfer),
    каталожная запчасть, советник без права на скидку и механик."""
    from app.constants.permissions import build_default_roles

    master = mongo["roobico_test_master"]
    tdb = mongo[TENANT_A_DB]
    shop_db = mongo[SHOP_A_DB]
    shop = seed["shop_a"]
    now = _now()

    roles = {r["key"]: r for r in build_default_roles()}
    tdb.roles.update_one({"key": "mechanic"}, {"$set": roles["mechanic"]}, upsert=True)
    tdb.roles.update_one(
        {"key": NO_DISCOUNT_ROLE},
        {"$set": {
            "key": NO_DISCOUNT_ROLE, "name": "Advisor without discounts", "is_system": False,
            "permissions": sorted(set(roles["manager"]["permissions"]) - {"work_orders.apply_discount"}),
        }},
        upsert=True,
    )

    users = {}
    for email, first, role in ((NO_DISCOUNT, "Ada", NO_DISCOUNT_ROLE), (MECHANIC, "Mick", "mechanic")):
        user = {
            "_id": ObjectId(), "email": email, "password_hash": generate_password_hash(PASSWORD),
            "first_name": first, "last_name": "Discount", "is_active": True,
            "tenant_id": seed["tenant_a"]["_id"], "shop_ids": [str(shop["_id"])],
            "role": role, "created_at": now,
        }
        master.users.insert_one(user)
        users[email] = user

    customer = {
        "_id": ObjectId(), "shop_id": shop["_id"], "tenant_id": seed["tenant_a"]["_id"],
        "company_name": "WD Price Fleet", "taxable": True, "is_active": True, "created_at": now,
    }
    other = {
        "_id": ObjectId(), "shop_id": shop["_id"], "tenant_id": seed["tenant_a"]["_id"],
        "company_name": "WD Transfer Target", "taxable": True, "is_active": True, "created_at": now,
    }
    shop_db.customers.insert_many([customer, other])
    unit = {
        "_id": ObjectId(), "shop_id": shop["_id"], "customer_id": customer["_id"],
        "vin": "WODISC12345678901", "unit_number": "WD-1", "mileage": 80000,
        "is_active": True, "created_at": now,
    }
    shop_db.units.insert_one(unit)
    part = {
        "_id": ObjectId(), "shop_id": shop["_id"], "part_number": "WD-FILTER",
        "description": "Fuel filter", "average_cost": 6.0, "has_selling_price": True,
        "selling_price": 20.0, "in_stock": 100, "is_active": True, "created_at": now,
    }
    shop_db.parts.insert_one(part)

    yield {"shop": shop, "customer": customer, "other": other, "unit": unit, "part": part, "users": users}

    customer_ids = [customer["_id"], other["_id"]]
    wo_ids = [w["_id"] for w in shop_db.work_orders.find({"customer_id": {"$in": customer_ids}}, {"_id": 1})]
    shop_db.work_order_payments.delete_many({"work_order_id": {"$in": wo_ids}})
    shop_db.work_orders.delete_many({"_id": {"$in": wo_ids}})
    shop_db.units.delete_many({"customer_id": {"$in": customer_ids}})
    shop_db.customers.delete_many({"_id": {"$in": customer_ids}})
    shop_db.parts.delete_one({"_id": part["_id"]})
    master.users.delete_many({"_id": {"$in": [u["_id"] for u in users.values()]}})
    master.work_order_authorizations.delete_many({"customer_id": {"$in": customer_ids}})
    master.customer_portal_tokens.delete_many({"customer_id": {"$in": customer_ids}})
    tdb.roles.delete_one({"key": NO_DISCOUNT_ROLE})


def _rows():
    """Две работы; у первой — запчасть 2 × $100 с кором $25 (кор в скидку не входит)."""
    return [
        {"description": "Brake job", "hours": "2", "rate_code": "standard", "issue_description": "",
         "assigned_mechanics": [],
         "parts": [{"part_id": "", "part_number": "WD-PAD", "description": "Brake pads", "qty": 2,
                    "cost": 40.0, "price": 100.0, "core_charge": 25.0, "misc_charge": 0,
                    "misc_charge_description": "", "one_time_part": True, "unit": "each"}]},
        {"description": "Inspection", "hours": "1", "rate_code": "standard", "issue_description": "",
         "assigned_mechanics": [], "parts": []},
    ]


def _new_wo(app, mongo, wd, **kwargs):
    kwargs.setdefault("tax_rate", TAX_RATE)
    return _insert_wo(app, mongo, wd, _rows(), **kwargs)


def _with_discount(app, mongo, wo, kind, value):
    """Поставить на уже лежащий в базе WO скидку — как это делает Save."""
    with app.app_context():
        t = wo["totals"]
        totals = _apply(dict(t, discount_type=kind, discount_value=value), t["sales_tax_rate"], t["is_taxable"])
    mongo[SHOP_A_DB].work_orders.update_one({"_id": wo["_id"]}, {"$set": {"totals": totals}})
    return dict(wo, totals=totals)


def _doc(mongo, wo_id):
    return mongo[SHOP_A_DB].work_orders.find_one({"_id": ObjectId(str(wo_id))})


def _client(app, email=OWNER_EMAIL):
    c = app.test_client()
    assert login(c, email, PASSWORD).status_code == 302
    return c


def _pay(mongo, wd, wo, amount):
    mongo[SHOP_A_DB].work_order_payments.insert_one({
        "work_order_id": wo["_id"], "shop_id": wd["shop"]["_id"], "amount": amount,
        "payment_method": "cash", "is_active": True, "created_at": _now(), "payment_date": _now(),
    })


def _assert_money_adds_up(t):
    """Скидка, её облагаемая доля, налог и итог сходятся с суммами WO."""
    base = _r2(t["labor_total"] + t["parts_total"] - t["core_total"])
    value = t["discount_value"]
    discount = _r2(base * value / 100.0) if t["discount_type"] == "percent" else min(value, base)
    taxable = _r2(t["parts"] + t["misc_taxable_total"])
    share = min(_r2(discount * (taxable / base)), taxable) if discount > 0 and base > 0 else 0.0
    tax = _r2(_r2(taxable - share) * t["sales_tax_rate"]) if t["is_taxable"] else 0.0
    assert t["discount_total"] == discount
    assert t["discount_taxable_total"] == share
    assert t["sales_tax_total"] == tax
    assert t["grand_total"] == _r2(t["labor_total"] + t["parts_total"] - discount + tax)


class DiscountTab(OfficeTab):
    """Вкладка редактора WO с полем скидки (serializeTotals шлёт тип и значение)."""

    sends_discount = True

    def load(self):
        super().load()
        self.discount_type = self.snapshot.get("discount_type") or "amount"
        self.discount_value = float(self.snapshot.get("discount_value") or 0)

    def set_discount(self, kind, value):
        self.discount_type, self.discount_value = kind, float(value or 0)
        self.edit()

    def totals(self):
        totals = super().totals()
        if self.sends_discount:
            totals["discount_type"] = self.discount_type if self.discount_value > 0 else "amount"
            totals["discount_value"] = self.discount_value
        return totals


class OldTab(DiscountTab):
    """Страница, открытая до появления скидок: полей скидки не шлёт."""

    sends_discount = False


# ───────────────────────── офисный Save ─────────────────────────


def test_save_with_a_percent_discount_recalculates_everything(app, mongo, wd):
    wo = _new_wo(app, mongo, wd)
    before = wo["totals"]
    assert before["core_total"] == 50.0 and before["sales_tax_total"] > 0

    tab = DiscountTab(_client(app), wo["_id"])
    assert (tab.discount_type, tab.discount_value) == ("amount", 0.0)
    tab.set_discount("percent", 10)
    assert tab.save()["status"] == "open"

    t = _doc(mongo, wo["_id"])["totals"]
    assert (t["discount_type"], t["discount_value"]) == ("percent", 10.0)
    # 10% от работы + supply + запчастей, без коров.
    assert t["discount_total"] == _r2((before["labor_total"] + before["parts_total"] - 50.0) * 0.10)
    _assert_money_adds_up(t)
    assert t["sales_tax_total"] < before["sales_tax_total"]
    assert t["grand_total"] < before["grand_total"]
    # Суммы до скидки и суммы блоков не изменились.
    for key in ("labor", "labor_total", "parts", "parts_total", "core_total", "shop_supply_total"):
        assert t[key] == before[key], key
    assert t["labors"] == before["labors"]

    # Страница после перезагрузки показывает сохранённую скидку.
    again = DiscountTab(_client(app), wo["_id"])
    assert (again.discount_type, again.discount_value) == ("percent", 10.0)
    assert again.snapshot["discount_total"] == t["discount_total"]

    # Поле очистили — WO снова без скидки, суммы прежние.
    again.set_discount("percent", 0)
    again.save()
    cleared = _doc(mongo, wo["_id"])["totals"]
    assert (cleared["discount_type"], cleared["discount_value"], cleared["discount_total"]) == ("amount", 0.0, 0.0)
    assert cleared["sales_tax_total"] == before["sales_tax_total"]
    assert cleared["grand_total"] == before["grand_total"]


def test_dollar_discount_stays_and_percent_follows_when_the_wo_grows(app, mongo, wd):
    """Количество запчасти выросло: процентная скидка растёт вместе с WO,
    фиксированная остаётся той же суммой."""
    for kind, value in (("percent", 10), ("amount", 40)):
        wo = _new_wo(app, mongo, wd)
        tab = DiscountTab(_client(app), wo["_id"])
        tab.set_discount(kind, value)
        tab.save()
        first = _doc(mongo, wo["_id"])["totals"]

        tab = DiscountTab(_client(app), wo["_id"])
        tab.set_part(0, 0, qty=4)
        tab.save()
        second = _doc(mongo, wo["_id"])["totals"]
        assert second["parts"] == 400.0
        _assert_money_adds_up(second)
        if kind == "percent":
            assert second["discount_total"] == _r2(first["discount_total"] + 20.0)  # +$200 запчастей
        else:
            assert second["discount_total"] == first["discount_total"] == 40.0


def test_page_renders_the_discount_input_only_with_the_permission(app, mongo, wd):
    wo = _with_discount(app, mongo, _new_wo(app, mongo, wd), "amount", 25)
    url = f"/work_orders/details?work_order_id={wo['_id']}"

    owner_html = _client(app).get(url).get_data(as_text=True)
    assert 'id="discountChip"' in owner_html
    assert 'id="discountValueInput"' in owner_html and 'id="discountTypeSelect"' in owner_html
    assert _script_json(owner_html, "woPermissionsData")["apply_discount"] is True

    advisor_html = _client(app, NO_DISCOUNT).get(url).get_data(as_text=True)
    # Чип есть (JS показывает его, раз скидка стоит), полей ввода нет.
    assert 'id="discountChip"' in advisor_html
    assert 'id="discountValueInput"' not in advisor_html and 'id="discountTypeSelect"' not in advisor_html
    assert _script_json(advisor_html, "woPermissionsData")["apply_discount"] is False
    assert _script_json(advisor_html, "workOrderInitialTotalsData")["discount_total"] == 25.0


def test_user_without_permission_cannot_set_a_discount(app, mongo, wd):
    """Подделанный запрос со скидкой сохраняет остальное, а скидку — нет."""
    wo = _new_wo(app, mongo, wd)
    tab = DiscountTab(_client(app, NO_DISCOUNT), wo["_id"])
    tab.set_discount("amount", 50)
    tab.set_description(1, "Inspection (updated)")
    j = tab.save()

    doc = _doc(mongo, wo["_id"])
    assert doc["labors"][1]["labor"]["description"] == "Inspection (updated)"
    assert doc["totals"]["discount_total"] == 0.0
    assert doc["totals"]["grand_total"] == wo["totals"]["grand_total"]
    # Вкладка показывает не ту скидку, что на WO, — её просят перечитать.
    assert j["merged_foreign"] is True


def test_user_without_permission_keeps_the_existing_discount(app, mongo, wd):
    """Советник правит WO со скидкой: скидка остаётся (процент — пересчитан),
    убрать или поменять её он не может."""
    wo = _with_discount(app, mongo, _new_wo(app, mongo, wd), "percent", 10)
    advisor = _client(app, NO_DISCOUNT)

    tab = DiscountTab(advisor, wo["_id"])
    assert (tab.discount_type, tab.discount_value) == ("percent", 10.0)
    tab.set_part(0, 0, qty=3)
    j = tab.save()
    t = _doc(mongo, wo["_id"])["totals"]
    assert (t["discount_type"], t["discount_value"]) == ("percent", 10.0)
    assert t["parts"] == 300.0
    assert t["discount_total"] == _r2(wo["totals"]["discount_total"] + 10.0)
    _assert_money_adds_up(t)
    assert j["merged_foreign"] is False   # скидку он не трогал — перечитывать нечего

    for kind, value in (("amount", 0), ("percent", 50), ("amount", 5)):
        tab = DiscountTab(advisor, wo["_id"])
        tab.set_discount(kind, value)
        tab.save()
        kept = _doc(mongo, wo["_id"])["totals"]
        assert (kept["discount_type"], kept["discount_value"]) == ("percent", 10.0), (kind, value)
        assert kept["discount_total"] == t["discount_total"]


def test_tab_opened_before_discounts_existed_keeps_the_discount(app, mongo, wd):
    """Старый JS полей скидки не шлёт — Save такой вкладки скидку не стирает."""
    wo = _with_discount(app, mongo, _new_wo(app, mongo, wd), "amount", 30)
    tab = OldTab(_client(app), wo["_id"])
    tab.set_description(0, "Brake job (front)")
    tab.save()
    t = _doc(mongo, wo["_id"])["totals"]
    assert (t["discount_type"], t["discount_value"], t["discount_total"]) == ("amount", 30.0, 30.0)
    _assert_money_adds_up(t)


def test_stale_tab_does_not_undo_a_discount_set_by_someone_else(app, mongo, wd):
    wo = _new_wo(app, mongo, wd)
    stale = DiscountTab(_client(app), wo["_id"])      # открыта до скидки
    other = DiscountTab(_client(app), wo["_id"])
    other.set_discount("percent", 10)
    other.save()

    stale.set_description(0, "Brake job (rear)")
    j = stale.save()
    doc = _doc(mongo, wo["_id"])
    assert doc["labors"][0]["labor"]["description"] == "Brake job (rear)"
    assert (doc["totals"]["discount_type"], doc["totals"]["discount_value"]) == ("percent", 10.0)
    _assert_money_adds_up(doc["totals"])
    assert j["merged_foreign"] is True
    assert "The discount was changed by another user." in j["merge_notes"]


def test_both_tabs_changed_the_discount_the_saving_one_wins(app, mongo, wd):
    wo = _new_wo(app, mongo, wd)
    mine = DiscountTab(_client(app), wo["_id"])
    other = DiscountTab(_client(app), wo["_id"])
    other.set_discount("percent", 10)
    other.save()

    mine.set_discount("amount", 25)
    j = mine.save()
    t = _doc(mongo, wo["_id"])["totals"]
    assert (t["discount_type"], t["discount_value"], t["discount_total"]) == ("amount", 25.0, 25.0)
    assert "The discount was also changed by another user; your value was kept." in j["merge_notes"]


# ───────────────────────── создание WO ─────────────────────────


def _create_form(wd, totals):
    return {
        "customer_id": str(wd["customer"]["_id"]), "unit_id": str(wd["unit"]["_id"]),
        "unit_mileage": "80100", "work_order_date": "",
        "labors[0][labor_description]": "Created with a discount",
        "labors[0][labor_hours]": "1", "labors[0][labor_rate_code]": "standard",
        "labors[0][parts][0][part_number]": "WD-NEW", "labors[0][parts][0][description]": "One-time part",
        "labors[0][parts][0][qty]": "1", "labors[0][parts][0][price]": "200",
        "labors[0][parts][0][cost]": "90", "labors[0][parts][0][one_time_part]": "1",
        "totals_json": json.dumps(totals),
    }


def _create(app, mongo, wd, client):
    totals = {
        "labor": 100, "parts": 200, "shop_supply_total": 0, "is_taxable": False,
        "labors": [{"labor": 100, "parts": 200}],
        "discount_type": "amount", "discount_value": 30, "discount_total": 30,
    }
    shop_db = mongo[SHOP_A_DB]
    known = {w["_id"] for w in shop_db.work_orders.find({"customer_id": wd["customer"]["_id"]}, {"_id": 1})}
    resp = client.post(
        "/work_orders/create",
        data={**_create_form(wd, totals), "csrf_token": get_csrf_token(client)},
    )
    assert resp.status_code in (200, 302), resp.status_code
    created = [w for w in shop_db.work_orders.find({"customer_id": wd["customer"]["_id"]}) if w["_id"] not in known]
    assert len(created) == 1, "work order was not created"
    return created[0]["totals"]


def test_create_takes_the_discount_with_the_permission(app, mongo, wd):
    t = _create(app, mongo, wd, _client(app))
    assert (t["labor"], t["parts"]) == (100.0, 200.0)
    assert (t["discount_type"], t["discount_value"], t["discount_total"]) == ("amount", 30.0, 30.0)
    assert t["grand_total"] == _r2(t["labor_total"] + t["parts_total"] - 30.0)


def test_create_ignores_the_discount_without_the_permission(app, mongo, wd):
    t = _create(app, mongo, wd, _client(app, NO_DISCOUNT))
    assert (t["discount_type"], t["discount_value"], t["discount_total"]) == ("amount", 0.0, 0.0)
    assert t["grand_total"] == _r2(t["labor_total"] + t["parts_total"])


# ───────────────────────── серверные пересчёты ─────────────────────────


def test_mechanic_save_keeps_the_discount_and_never_sees_it(app, mongo, wd):
    """Механик добавил запчасть: тоталы собирает сервер, скидка 10% остаётся
    и пересчитывается; в ответах механику про скидку ничего нет."""
    wo = _with_discount(app, mongo, _new_wo(app, mongo, wd), "percent", 10)
    mech = Mech(app, MECHANIC)
    rows = mech.open(wo["_id"])
    details = mech.c.get(f"/api/mobile/work_orders/{wo['_id']}?mp=1").get_data(as_text=True)
    assert "discount" not in details.lower()

    rows[0]["parts"].append({"part_id": str(wd["part"]["_id"]), "part_number": "WD-FILTER",
                             "description": "Fuel filter", "qty": 1, "one_time_part": False})
    saved = mech.save()
    assert "discount" not in json.dumps(saved).lower()

    t = _doc(mongo, wo["_id"])["totals"]
    assert t["parts"] > wo["totals"]["parts"]            # запчасть получила цену от сервера
    assert (t["discount_type"], t["discount_value"]) == ("percent", 10.0)
    assert t["discount_total"] > wo["totals"]["discount_total"]
    _assert_money_adds_up(t)


def test_mobile_manager_sees_the_discount_line(app, mongo, wd):
    wo = _with_discount(app, mongo, _new_wo(app, mongo, wd), "percent", 10)
    manager = Mech(app, OWNER_EMAIL)
    details = manager.c.get(f"/api/mobile/work_orders/{wo['_id']}?mp=1").get_json()
    assert details["t"]["discount_total"] == wo["totals"]["discount_total"]
    assert details["t"]["discount_label"] == "Discount (10%)"
    assert details["t"]["grand_total"] == wo["totals"]["grand_total"]


def test_transfer_to_another_customer_keeps_the_discount(app, mongo, wd):
    from app.blueprints.work_orders.services.mechanic_editor import reprice_wo_for_customer

    wo = _with_discount(app, mongo, _new_wo(app, mongo, wd), "amount", 45)
    with app.app_context():
        out = reprice_wo_for_customer(mongo[SHOP_A_DB], wd["shop"], wo, wd["other"]["_id"])
    t = out["totals"]
    assert (t["discount_type"], t["discount_value"], t["discount_total"]) == ("amount", 45.0, 45.0)
    _assert_money_adds_up(t)


# ───────────────────────── платежи ─────────────────────────


def test_discount_that_covers_the_balance_marks_the_wo_paid(app, mongo, wd):
    """Клиент оплатил часть, остаток простили скидкой — WO становится paid."""
    wo = _new_wo(app, mongo, wd, taxable=False)
    grand = wo["totals"]["grand_total"]
    _pay(mongo, wd, wo, 100.0)

    tab = DiscountTab(_client(app), wo["_id"])
    tab.set_discount("amount", _r2(grand - 100.0))
    j = tab.save()
    assert j["status"] == "paid"

    doc = _doc(mongo, wo["_id"])
    assert doc["status"] == "paid"
    assert doc["totals"]["grand_total"] == 100.0


def test_discount_below_the_paid_amount_is_refused_with_the_exact_limit(app, mongo, wd):
    """На WO с налогом скидка «на весь остаток» снижает и налог — итог стал
    бы меньше оплаченного. Save отклонён и называет точную границу; с ней
    WO закрывается."""
    wo = _new_wo(app, mongo, wd)                       # taxable, 8.25%
    grand = wo["totals"]["grand_total"]
    _pay(mongo, wd, wo, 100.0)

    tab = DiscountTab(_client(app), wo["_id"])
    tab.set_discount("amount", _r2(grand - 100.0))
    j = tab.save(expect_ok=False)
    assert j["ok"] is False and j["error"] == "discount_below_paid"
    assert "has already paid $100.00" in j["message"]
    largest = j["largest_discount"]
    assert 0 < largest < _r2(grand - 100.0)
    assert f"${largest:,.2f}" in j["message"]

    untouched = _doc(mongo, wo["_id"])
    assert untouched["status"] == "open"
    assert untouched["totals"]["discount_total"] == 0.0
    assert untouched["totals"]["grand_total"] == grand

    tab = DiscountTab(_client(app), wo["_id"])
    tab.set_discount("amount", largest)
    assert tab.save()["status"] == "paid"
    doc = _doc(mongo, wo["_id"])
    assert doc["status"] == "paid"
    assert 0 <= doc["totals"]["grand_total"] - 100.0 <= 0.01


def test_full_discount_without_payments_leaves_the_wo_open(app, mongo, wd):
    wo = _new_wo(app, mongo, wd, taxable=False)
    tab = DiscountTab(_client(app), wo["_id"])
    tab.set_discount("percent", 100)
    assert tab.save()["status"] == "open"
    doc = _doc(mongo, wo["_id"])
    assert doc["status"] == "open"
    assert doc["totals"]["grand_total"] == 50.0        # остались только коры


# ───────────────────────── закрытие WO без платежа ─────────────────────────


def _zero_total_wo(app, mongo, wd, **kwargs):
    """WO, у которого скидка 100% съела весь итог (коров нет): Total $0.00,
    платить нечего — платёж на $0 сервер не принимает."""
    rows = _rows()
    rows[0]["parts"][0]["core_charge"] = 0
    wo = _insert_wo(app, mongo, wd, rows, taxable=False, **kwargs)
    wo = _with_discount(app, mongo, wo, "percent", 100)
    assert wo["totals"]["grand_total"] == 0.0 and wo["totals"]["discount_total"] > 0
    return wo


def _mark_paid(client, wo):
    return _post(client, f"/work_orders/api/work_orders/{wo['_id']}/mark-paid", {})


def _payments(mongo, wo):
    return list(mongo[SHOP_A_DB].work_order_payments.find({"work_order_id": wo["_id"], "is_active": True}))


def _status_events(mongo, wo):
    return list(mongo["roobico_test_master"].audit_journal.find(
        {"entity_id": str(wo["_id"]), "action": "status"}))


def test_wo_discounted_to_zero_is_closed_without_a_payment(app, mongo, wd):
    """Скидка на весь итог: окно оплаты узнаёт, что платить нечего, и WO
    закрывается отдельным действием — без записи платежа."""
    wo = _zero_total_wo(app, mongo, wd)
    client = _client(app)

    info = client.get(f"/work_orders/api/work_orders/{wo['_id']}/payments").get_json()
    assert info["grand_total"] == 0.0 and info["remaining_balance"] == 0.0
    assert info["nothing_to_pay"] is True

    # платёж на $0 по-прежнему не принимается — на этом владелец и застревал
    j = _post(client, f"/work_orders/api/work_orders/{wo['_id']}/payment",
              {"amount": 0, "payment_method": "cash"}).get_json()
    assert j["ok"] is False and j["error"] == "invalid_amount"
    assert _doc(mongo, wo["_id"])["status"] == "open"

    j = _mark_paid(client, wo).get_json()
    assert j == {"ok": True, "status": "paid", "is_fully_paid": True, "amount_paid": 0.0, "remaining_balance": 0.0}

    doc = _doc(mongo, wo["_id"])
    assert doc["status"] == "paid"
    assert doc["totals"] == wo["totals"] and doc["labors_rev"] == wo["labors_rev"]
    assert _payments(mongo, wo) == [], "closing a zero total must not invent a payment"
    events = _status_events(mongo, wo)
    assert len(events) == 1
    assert "nothing left to pay" in events[0]["summary"]
    assert events[0]["changes"][0]["old"] == "open" and events[0]["changes"][0]["new"] == "paid"

    # второй клик (двойное нажатие) — тот же ответ, без второй записи в журнале
    assert _mark_paid(client, wo).get_json()["ok"] is True
    assert len(_status_events(mongo, wo)) == 1

    # закрытый так WO — обычный paid: Unpaid его открывает
    j = _post(client, f"/work_orders/api/work_orders/{wo['_id']}/status", {"status": "open"}).get_json()
    assert j["ok"] is True and _doc(mongo, wo["_id"])["status"] == "open"


def test_wo_in_progress_with_a_zero_total_can_be_closed_too(app, mongo, wd):
    wo = _zero_total_wo(app, mongo, wd, status="in_progress")
    assert _mark_paid(_client(app), wo).get_json()["status"] == "paid"
    assert _doc(mongo, wo["_id"])["status"] == "paid"


def test_wo_whose_payments_already_cover_the_total_is_closed(app, mongo, wd):
    """Итог уменьшили до уже внесённого (например, убрали позицию после
    платежа): остаток $0.00, статус open — закрывается, платежи на месте."""
    wo = _new_wo(app, mongo, wd, taxable=False)
    _pay(mongo, wd, wo, 100.0)
    wo = _with_discount(app, mongo, wo, "amount", _r2(wo["totals"]["grand_total"] - 100.0))
    assert wo["totals"]["grand_total"] == 100.0 and _doc(mongo, wo["_id"])["status"] == "open"

    client = _client(app)
    info = client.get(f"/work_orders/api/work_orders/{wo['_id']}/payments").get_json()
    assert info["remaining_balance"] == 0.0 and info["nothing_to_pay"] is True

    j = _mark_paid(client, wo).get_json()
    assert j["ok"] is True and j["amount_paid"] == 100.0 and j["remaining_balance"] == 0.0
    assert _doc(mongo, wo["_id"])["status"] == "paid"
    assert [p["amount"] for p in _payments(mongo, wo)] == [100.0]


@pytest.mark.parametrize("status", ["open", "in_progress"])
def test_mark_paid_is_refused_while_a_balance_remains(app, mongo, wd, status):
    """Кнопка не становится способом закрыть неоплаченный счёт: с остатком —
    отказ с суммой, WO и его статус не тронуты."""
    wo = _new_wo(app, mongo, wd, taxable=False, status=status)
    _pay(mongo, wd, wo, 100.0)
    remaining = _r2(wo["totals"]["grand_total"] - 100.0)
    client = _client(app)

    info = client.get(f"/work_orders/api/work_orders/{wo['_id']}/payments").get_json()
    assert info["nothing_to_pay"] is False and info["remaining_balance"] == remaining
    before = _doc(mongo, wo["_id"])

    j = _mark_paid(client, wo).get_json()
    assert j["ok"] is False and j["error"] == "balance_remaining"
    assert j["remaining_balance"] == remaining
    assert j["message"] == f"This work order still has ${remaining:,.2f} to pay — record a payment instead."

    assert _doc(mongo, wo["_id"]) == before, "a refusal must not write anything"
    assert before["status"] == status
    assert _status_events(mongo, wo) == []


def test_mark_paid_rechecks_the_total_at_the_moment_of_writing(app, mongo, wd, monkeypatch):
    """Между чтением и записью WO подорожал (сохранение другого человека
    двигает labors_rev): статус пишется по свежим суммам — paid не станет."""
    from app.blueprints.work_orders.services import payments as pay_service

    wo = _zero_total_wo(app, mongo, wd)
    real_summary = pay_service._payment_status_summary
    grown = {"done": False}

    def summary_then_someone_saves(shop_db, doc, session=None):
        result = real_summary(shop_db, doc, session=session)
        if not grown["done"]:
            grown["done"] = True
            mongo[SHOP_A_DB].work_orders.update_one(
                {"_id": wo["_id"]},
                {"$set": {"totals.grand_total": 75.0, "totals.discount_total": 0.0, "totals.discount_value": 0.0},
                 "$inc": {"labors_rev": 1}})
        return result

    monkeypatch.setattr(pay_service, "_payment_status_summary", summary_then_someone_saves)
    j = _mark_paid(_client(app), wo).get_json()
    assert j["ok"] is False and j["error"] == "balance_remaining"
    assert j["remaining_balance"] == 75.0
    assert _doc(mongo, wo["_id"])["status"] == "open"


def test_estimate_cannot_be_marked_paid(app, mongo, wd):
    wo = _zero_total_wo(app, mongo, wd, status="estimate")
    j = _mark_paid(_client(app), wo).get_json()
    assert j["ok"] is False and j["error"] == "estimate_cannot_receive_payments"
    assert _doc(mongo, wo["_id"])["status"] == "estimate"


def test_mark_paid_needs_the_payments_permission(app, mongo, wd):
    wo = _zero_total_wo(app, mongo, wd)
    assert _mark_paid(_client(app, MECHANIC), wo).status_code == 403
    assert _doc(mongo, wo["_id"])["status"] == "open"
    # советник без права на скидку платежи принимает — и закрыть может
    assert _mark_paid(_client(app, NO_DISCOUNT), wo).get_json()["ok"] is True


def test_another_shops_work_order_cannot_be_marked_paid(app, mongo, wd):
    wo = _zero_total_wo(app, mongo, wd)
    mongo[SHOP_A_DB].work_orders.update_one({"_id": wo["_id"]}, {"$set": {"shop_id": ObjectId()}})
    j = _mark_paid(_client(app), wo).get_json()
    assert j["ok"] is False and j["error"] == "work_order_not_found"
    assert _doc(mongo, wo["_id"])["status"] == "open"
    mongo[SHOP_A_DB].work_orders.delete_one({"_id": wo["_id"]})


def test_payment_dialogs_offer_to_close_a_work_order_with_nothing_to_pay(app, mongo, wd):
    """Оба окна Record Payment (список и страница WO) несут блок «платить
    нечего» и обёртку полей платежа, которые переключает JS."""
    wo = _zero_total_wo(app, mongo, wd)
    client = _client(app)

    listing = client.get("/work_orders").get_data(as_text=True)
    assert 'id="paymentListFields"' in listing and 'id="paymentListNothingToPay"' in listing
    assert "There is nothing left to pay on this work order." in listing
    assert 'data-wo-cell="balance"' in listing and 'data-wo-cell="status"' in listing

    details = client.get(f"/work_orders/details?work_order_id={wo['_id']}")
    assert details.status_code == 200
    html = details.get_data(as_text=True)
    assert 'id="paymentFields"' in html and 'id="paymentNothingToPay"' in html
    assert "There is nothing left to pay on this work order." in html


def test_lowering_a_discount_is_never_refused(app, mongo, wd):
    """Итог уже ниже оплаченного (позиции убрали после платежа) — уменьшить
    скидку, чтобы это исправить, можно."""
    wo = _with_discount(app, mongo, _new_wo(app, mongo, wd, taxable=False), "amount", 200)
    _pay(mongo, wd, wo, _r2(wo["totals"]["grand_total"] + 50.0))

    tab = DiscountTab(_client(app), wo["_id"])
    tab.set_discount("amount", 170)
    tab.save()
    assert _doc(mongo, wo["_id"])["totals"]["discount_total"] == 170.0


# ───────────────────────── клиентские документы ─────────────────────────


def _money(pattern, html):
    match = re.search(pattern, html)
    assert match, pattern
    return float(match.group(1).replace(",", ""))


def test_pdf_prints_the_discount_and_still_adds_up(app, mongo, wd, monkeypatch):
    import app.blueprints.work_orders.routes as wo_routes

    wo = _with_discount(app, mongo, _new_wo(app, mongo, wd), "percent", 10)
    captured = {}
    monkeypatch.setattr(wo_routes, "render_html_to_pdf", lambda html: captured.update(html=html) or b"%PDF-fake")
    resp = _client(app).get(f"/work_orders/api/work_orders/{wo['_id']}/download-pdf")
    assert resp.status_code == 200
    html = captured["html"]

    def row(label, sign=""):
        match = re.search(
            r'<td class="tot-lbl">' + re.escape(label) + r'</td>\s*<td class="tot-val">'
            + re.escape(sign) + r'\$([\d.,]+)</td>', html,
        )
        return float(match.group(1).replace(",", "")) if match else 0.0

    t = wo["totals"]
    assert row("Discount (10%)", "-") == t["discount_total"]
    printed = (
        row("Labor") + row("Parts") + row("Core Charges") + row("Shop Supplies") + row("Misc")
        - row("Discount (10%)", "-") + row("Sales Tax")
    )
    assert _r2(printed) == row("Total") == t["grand_total"]
    # Строка скидки стоит после надбавок и перед налогом.
    assert html.index("Discount (10%)") < html.index(">Sales Tax<")


def test_pdf_without_a_discount_has_no_discount_line(app, mongo, wd, monkeypatch):
    import app.blueprints.work_orders.routes as wo_routes

    wo = _new_wo(app, mongo, wd)
    captured = {}
    monkeypatch.setattr(wo_routes, "render_html_to_pdf", lambda html: captured.update(html=html) or b"%PDF-fake")
    assert _client(app).get(f"/work_orders/api/work_orders/{wo['_id']}/download-pdf").status_code == 200
    assert "Discount" not in captured["html"]


def test_context_email_portal_and_authorization_show_the_discount(app, mongo, wd, seed):
    from app.blueprints.customer_portal.routes import get_or_create_portal_token
    from app.blueprints.work_orders.services.authorizations import _build_authorization_context
    from app.blueprints.work_orders.services.pdf_contexts import _build_wo_pdf_context
    from app.extensions import get_master_db

    shop_db = mongo[SHOP_A_DB]
    wo = _with_discount(app, mongo, _new_wo(app, mongo, wd), "amount", 40)
    t = wo["totals"]

    token = secrets.token_urlsafe(32)
    with app.test_request_context():
        ctx = _build_wo_pdf_context(shop_db, wd["shop"], wo)
        email_html = render_template("emails/work_order_email.html", **ctx)
        auth_ctx = _build_authorization_context(shop_db, wd["shop"], wo, "work_order", None)
        auth_email = render_template(
            "emails/authorization_email.html", **auth_ctx,
            approve_url="https://example.test/authorize/x", recipient_email="fleet@example.com",
        )
        portal_token = get_or_create_portal_token(seed["shop_a"], wd["customer"]["_id"])["token"]
        get_master_db().work_order_authorizations.insert_one({
            "token": token, "shop_id": wd["shop"]["_id"], "db_name": SHOP_A_DB,
            "work_order_id": wo["_id"], "wo_number": wo["wo_number"], "scope": "work_order",
            "labor_index": None, "recipient_email": "fleet@example.com",
            "customer_id": wd["customer"]["_id"], "status": "pending", "created_at": _now(),
        })

    assert ctx["t"]["discount_total"] == 40.0
    assert ctx["t"]["discount_label"] == "Discount"      # фиксированная — без процента
    assert ctx["t"]["grand_total"] == t["grand_total"]

    assert _money(r'Discount</td><td[^>]*>-\$([\d.,]+)</td>', email_html) == 40.0
    assert _money(r'Total Due</td>\s*<td[^>]*>\$([\d.,]+)</td>', email_html) == t["grand_total"]
    assert _money(r'Discount</td>\s*<td[^>]*>-\$([\d.,]+)</td>', auth_email) == 40.0

    client = app.test_client()
    portal = client.get(f"/portal/{portal_token}/work-orders/{wo['_id']}")
    assert portal.status_code == 200
    portal_html = portal.get_data(as_text=True)
    assert _money(r'<td>Discount</td><td class="text-end">-\$([\d.,]+)</td>', portal_html) == 40.0
    assert _money(r'Grand Total</td><td class="text-end">\$([\d.,]+)</td>', portal_html) == t["grand_total"]

    page = client.get(f"/authorize/{token}")
    assert page.status_code == 200
    page_html = page.get_data(as_text=True)
    assert "Discount: -$40.00" in page_html
    assert f"Grand total: ${t['grand_total']:.2f}" in page_html


# ───────────────────────── список, экспорт, отчёты ─────────────────────────


def _first_by_category(rows):
    """Строки General Revenue по названию; «Total Revenue» встречается дважды
    (Money In и Bottom Line) — берётся первая."""
    out = {}
    for row in rows:
        out.setdefault(row["category"], row)
    return out


def test_list_export_and_reports_account_for_the_discount(app, mongo, wd):
    import app.blueprints.reports.audit.routes as R
    from app.blueprints.import_export.routes import _export_work_orders
    from app.blueprints.work_orders.services.listing import get_work_orders_totals

    shop_db = mongo[SHOP_A_DB]
    shop_id = wd["shop"]["_id"]
    # Отдельный клиент: в отчётах только этот WO и WO без скидки рядом.
    customer = {
        "_id": ObjectId(), "shop_id": shop_id, "company_name": "Discount Reports Fleet",
        "taxable": True, "is_active": True, "created_at": _now(),
    }
    shop_db.customers.insert_one(customer)
    try:
        wo = _with_discount(app, mongo, _new_wo(app, mongo, wd, customer=customer), "percent", 10)
        plain = _new_wo(app, mongo, wd, customer=customer)
        t, p = wo["totals"], plain["totals"]
        date_ctx = {"created_from": None, "created_to_exclusive": None}

        with app.app_context():
            headers, rows = _export_work_orders(shop_db, shop_id)
            totals = get_work_orders_totals(shop_db, {"shop_id": shop_id, "customer_id": customer["_id"]})
            sales = R._report_sales_summary(shop_db, shop_id, date_ctx, [customer["_id"]], None, {})
            revenue = R._report_general_revenue(
                shop_db, shop_id, date_ctx, include_customer_ids=[customer["_id"]], shop=wd["shop"],
            )
            no_discounts = R._report_sales_summary(shop_db, shop_id, date_ctx, [wd["other"]["_id"]], None, {})

        # Экспорт: Labor + Parts − Discount + Tax = Grand.
        col = {name: i for i, name in enumerate(headers)}
        exported = next(r for r in rows if r[col["WO Number"]] == wo["wo_number"])
        assert exported[col["Discount"]] == t["discount_total"]
        assert _r2(exported[col["Labor Total"]] + exported[col["Parts Total"]] - exported[col["Discount"]]
                   + exported[col["Sales Tax"]]) == exported[col["Grand Total"]] == t["grand_total"]

        # Полоса тоталов списка WO.
        assert totals["discount_total"] == t["discount_total"]
        assert _r2(totals["labor_total"] + totals["parts_total"] + totals["sales_tax_total"]
                   - totals["discount_total"]) == totals["grand_total"]

        # Sales Summary: колонка и карточка скидки, строка сходится с Revenue.
        row = sales["rows"][0]
        assert row["discount_total"] == t["discount_total"]
        assert _r2(row["labor_total"] + row["parts_total"] + row["sales_tax_total"]
                   - row["discount_total"]) == row["grand_total"] == _r2(t["grand_total"] + p["grand_total"])
        assert sales["summary"]["discount_total"] == t["discount_total"]
        assert sales["summary"]["revenue_total"] == row["grand_total"]
        # За период без скидок колонки и карточки нет — отчёт как раньше.
        assert "discount_total" not in no_discounts["summary"]
        assert all("discount_total" not in r for r in no_discounts["rows"])

        # General Revenue: строка «Discounts given» перед Total Revenue.
        by_category = _first_by_category(revenue["rows"])
        assert by_category["Discounts given"]["amount"] == t["discount_total"]
        assert by_category["Total Revenue"]["amount"] == _r2(t["grand_total"] + p["grand_total"])
        assert "- discounts" in by_category["Total Revenue"]["desc"]
        categories = [r["category"] for r in revenue["rows"]]
        assert categories.index("Discounts given") == categories.index("Total Revenue") - 1

        # Список WO: пометка под Total у WO со скидкой.
        page = _client(app).get(f"/work_orders?q={wo['wo_number']}").get_data(as_text=True)
        assert f"incl. -${t['discount_total']:.2f} discount" in page
    finally:
        shop_db.work_orders.delete_many({"customer_id": customer["_id"]})
        shop_db.customers.delete_one({"_id": customer["_id"]})


def test_general_revenue_without_discounts_has_no_discount_row(app, mongo, wd):
    import app.blueprints.reports.audit.routes as R

    shop_db = mongo[SHOP_A_DB]
    customer = {
        "_id": ObjectId(), "shop_id": wd["shop"]["_id"], "company_name": "No Discount Reports Fleet",
        "taxable": True, "is_active": True, "created_at": _now(),
    }
    shop_db.customers.insert_one(customer)
    try:
        _new_wo(app, mongo, wd, customer=customer)
        with app.app_context():
            revenue = R._report_general_revenue(
                shop_db, wd["shop"]["_id"], {"created_from": None, "created_to_exclusive": None},
                include_customer_ids=[customer["_id"]], shop=wd["shop"],
            )
        by_category = _first_by_category(revenue["rows"])
        assert "Discounts given" not in by_category
        assert by_category["Total Revenue"]["desc"] == (
            "Labor + parts + cores + misc + tax = everything billed in this period."
        )
    finally:
        shop_db.work_orders.delete_many({"customer_id": customer["_id"]})
        shop_db.customers.delete_one({"_id": customer["_id"]})


def test_audit_journal_tracks_the_discount():
    from app.utils import audit_log

    before = {"totals": {"discount_total": 0.0, "grand_total": 100.0}}
    after = {"totals": {"discount_total": 10.0, "grand_total": 90.0}}
    labels = {c.get("label") for c in audit_log.wo_changes(before, after)}
    assert {"Discount", "Grand total"} <= labels
