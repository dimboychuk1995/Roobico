"""
Дашборд: график часов Actual / Invoiced / uAttend (блок mechanic-hours)
и парсеры ответа uAttend /reports/punch.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from bson import ObjectId
from pymongo import MongoClient

from tests.conftest import SHOP_A_DB, TEST_MONGO_URI, login

ALICE_ID = ObjectId()
BOB_ID = ObjectId()


@pytest.fixture(scope="module")
def mongo():
    client = MongoClient(TEST_MONGO_URI, serverSelectionTimeoutMS=3000)
    yield client
    client.close()


def _utc(y, m, d, hh=12):
    # 12:00 UTC = утро по таймзоне магазина (America/Chicago) — середина
    # локального дня, никаких сюрпризов на границах суток.
    return datetime(y, m, d, hh, 0, 0, tzinfo=timezone.utc)


@pytest.fixture()
def hours_seed(seed, mongo):
    """WO с labor-часами + завершённые таймер-логи в марте 2020 —
    далёкое окно, чтобы данные других тестов (created_at = сейчас) не попадали.

    Alice и Bob — механики в master.users: в Actual идут только таймеры
    пользователей с ролью механика."""
    master = mongo["roobico_test_master"]
    shop_db = mongo[SHOP_A_DB]
    shop_a = seed["shop_a"]

    mechanics = [
        {
            "_id": ALICE_ID,
            "email": "alice.mech@test.local",
            "first_name": "Alice",
            "last_name": "Wrench",
            "is_active": True,
            "tenant_id": seed["tenant_a"]["_id"],
            "shop_ids": [str(shop_a["_id"])],
            "role": "mechanic",
            "created_at": _utc(2020, 1, 1),
        },
        {
            "_id": BOB_ID,
            "email": "bob.mech@test.local",
            "first_name": "Bob",
            "last_name": "Spanner",
            "is_active": True,
            "tenant_id": seed["tenant_a"]["_id"],
            "shop_ids": [str(shop_a["_id"])],
            "role": "senior_mechanic",
            "created_at": _utc(2020, 1, 1),
        },
    ]
    master.users.insert_many(mechanics)

    wo = {
        "_id": ObjectId(),
        "shop_id": shop_a["_id"],
        "is_active": True,
        "status": "in_progress",
        "work_order_date": _utc(2020, 3, 3),
        "created_at": _utc(2020, 3, 3),
        "labors": [
            {
                "labor_id": "L1",
                "labor": {
                    "description": "Brakes",
                    "hours": 5,
                    "assigned_mechanics": [
                        {"user_id": str(ALICE_ID), "name": "Alice", "percent": 50},
                        {"user_id": str(BOB_ID), "name": "Bob", "percent": 25},
                    ],
                },
            }
        ],
    }
    shop_db.work_orders.insert_one(wo)

    logs = [
        {
            "shop_id": shop_a["_id"],
            "work_order_id": wo["_id"],
            "labor_id": "L1",
            "user_id": str(ALICE_ID),
            "user_name": "Alice",
            "started_at": _utc(2020, 3, 4),
            "stopped_at": _utc(2020, 3, 4, 13),
            "seconds": 3600,
        },
        {
            "shop_id": shop_a["_id"],
            "work_order_id": wo["_id"],
            "labor_id": "L1",
            "user_id": str(BOB_ID),
            "user_name": "Bob",
            "started_at": _utc(2020, 3, 4),
            "stopped_at": _utc(2020, 3, 4, 13),
            "seconds": 1800,
        },
        # Не механик (нет в master.users с ролью механика) — не должен
        # попадать ни в Actual, ни в строки summary.
        {
            "shop_id": shop_a["_id"],
            "work_order_id": wo["_id"],
            "labor_id": "L1",
            "user_id": str(ObjectId()),
            "user_name": "Manager Mike",
            "started_at": _utc(2020, 3, 4),
            "stopped_at": _utc(2020, 3, 4, 13),
            "seconds": 7200,
        },
    ]
    shop_db.wo_time_logs.insert_many(logs)

    yield {"wo": wo}

    shop_db.work_orders.delete_one({"_id": wo["_id"]})
    shop_db.wo_time_logs.delete_many({"work_order_id": wo["_id"]})
    master.users.delete_many({"_id": {"$in": [ALICE_ID, BOB_ID]}})


def _fetch_block(client, query=""):
    resp = client.get(f"/dashboard/api/metrics/mechanic-hours{query}")
    assert resp.status_code == 200, resp.get_data(as_text=True)
    data = resp.get_json()
    assert data["ok"] is True
    return data["data"]


def test_hours_chart_actual_and_invoiced_series(client, hours_seed):
    login(client)
    data = _fetch_block(
        client, "?date_preset=custom&date_from=2020-03-02&date_to=2020-03-08"
    )

    chart = data["hours_chart"]
    assert chart["bucket"] == "day"
    assert chart["labels"][0] == "2020-03-02"
    assert len(chart["labels"]) == 7

    invoiced_idx = chart["labels"].index("2020-03-03")
    actual_idx = chart["labels"].index("2020-03-04")
    assert chart["invoiced"][invoiced_idx] == 5.0
    # Таймер "Manager Mike" (не механик) не считается: 1.0 + 0.5, без его 2.0
    assert chart["actual"][actual_idx] == 1.5
    # uAttend не подключён: линии нет, флаг False
    assert chart["uattend"] is None
    assert chart["uattend_connected"] is False

    summary = chart["summary"]
    assert summary["invoiced_total"] == 5.0
    assert summary["actual_total"] == 1.5
    assert summary["uattend_total"] is None
    assert summary["efficiency_percent"] == 333.33
    assert summary["utilization_percent"] is None
    assert summary["invoiced_vs_uattend_percent"] is None

    rows = {r["name"]: r for r in chart["rows"]}
    # Имя из списка механиков магазина (master.users), не из WO
    assert rows["Alice Wrench"]["actual"] == 1.0
    assert rows["Alice Wrench"]["invoiced"] == 2.5
    assert rows["Bob Spanner"]["actual"] == 0.5
    assert rows["Bob Spanner"]["invoiced"] == 1.25
    assert "Manager Mike" not in rows
    # 25% часов никому не назначены — отдельная строка, чтобы цифры сходились
    assert rows["Unassigned labor"]["invoiced"] == 1.25
    # Без uAttend долей смены нет ни в итогах, ни в строках
    for row in chart["rows"]:
        assert row["utilization_percent"] is None, row
        assert row["invoiced_vs_uattend_percent"] is None, row

    # Легаси-набор (назначенные часы) остаётся в ответе — тоже с живыми
    # именами из master.users, а не со снимками «Alice» / «Bob» из WO.
    legacy = {r["name"]: r["hours"] for r in data["mechanic_hours_rows"]}
    assert legacy == {"Alice Wrench": 2.5, "Bob Spanner": 1.25}


def test_hours_chart_uattend_series_when_connected(client, hours_seed, seed, mongo, monkeypatch):
    """Дашборд матчит по ТЕКУЩЕМУ составу (deterministic, без OPENAI_API_KEY):
    uid 88 «Greg Manager» — менеджер (исключается из запроса часов),
    uid 99 «Alice Wrench» — механик (часы вливаются в её строку),
    uid 77 «Random Person» — без внутреннего аккаунта (отдельная строка).
    Протухший кэш-документ чужого состава игнорируется, свежий матч
    пишется в кэш автоматически."""
    import app.utils.integrations.uattend_hours as uattend_hours

    shop_db = mongo[SHOP_A_DB]
    master = mongo["roobico_test_master"]
    shop_id = hours_seed["wo"]["shop_id"]

    greg_id = ObjectId()
    master.users.insert_one({
        "_id": greg_id,
        "email": "greg.manager@test.local",
        "first_name": "Greg",
        "last_name": "Manager",
        "is_active": True,
        "tenant_id": seed["tenant_a"]["_id"],
        "role": "general_manager",
    })
    shop_db.uattend_employees.insert_many([
        {"shop_id": shop_id, "uattend_user_id": 88, "first_name": "Greg",
         "last_name": "Manager", "email": "", "is_active": True, "selected": True},
        {"shop_id": shop_id, "uattend_user_id": 99, "first_name": "Alice",
         "last_name": "Wrench", "email": "", "is_active": True, "selected": True},
        {"shop_id": shop_id, "uattend_user_id": 77, "first_name": "Random",
         "last_name": "Person", "email": "", "is_active": True, "selected": True},
    ])
    # Протухший документ другого состава — раньше дашборд читал «последний
    # по _id» и вечно жил на таких; теперь он должен игнорироваться.
    shop_db.uattend_match_cache.insert_one({
        "shop_id": shop_id,
        "key": "stale-key",
        "matches": {"77": {"internal_id": str(ObjectId()), "internal_name": "Ghost"}},
    })

    def fake_load(shop_db, shop_id, date_from, date_to, exclude_uids=None):
        assert date_from == "2020-03-02"
        assert date_to == "2020-03-08"
        # Заматченный на менеджера uid исключается ещё до запроса к API
        assert set(exclude_uids or ()) == {88}
        return {
            "connected": True,
            "by_day": {"2020-03-05": 8.0},
            "by_uid": {77: 5.0, 99: 3.0},
            "error": None,
        }

    monkeypatch.setattr(uattend_hours, "load_uattend_period_hours", fake_load)

    login(client)
    try:
        data = _fetch_block(
            client, "?date_preset=custom&date_from=2020-03-02&date_to=2020-03-08"
        )

        # Свежий матч закэширован под ключом текущего состава
        fresh = shop_db.uattend_match_cache.find_one(
            {"shop_id": shop_id, "key": {"$ne": "stale-key"}}
        )
        assert fresh is not None
        assert fresh["matches"]["88"]["internal_id"] == str(greg_id)
        assert fresh["matches"]["99"]["internal_id"] == str(ALICE_ID)
        assert "77" not in fresh["matches"]
    finally:
        shop_db.uattend_match_cache.delete_many({"shop_id": shop_id})
        shop_db.uattend_employees.delete_many({"shop_id": shop_id})
        master.users.delete_one({"_id": greg_id})

    chart = data["hours_chart"]
    assert chart["uattend_connected"] is True
    uattend_idx = chart["labels"].index("2020-03-05")
    assert chart["uattend"][uattend_idx] == 8.0

    summary = chart["summary"]
    assert summary["uattend_total"] == 8.0
    assert summary["utilization_percent"] == 18.75  # 1.5 / 8.0
    assert summary["invoiced_vs_uattend_percent"] == 62.5  # 5.0 / 8.0

    rows = {r["name"]: r for r in chart["rows"]}
    # Незаматченный сотрудник uAttend — отдельной строкой (имя из синка)
    assert rows["Random Person"]["uattend"] == 5.0
    assert rows["Random Person"]["actual"] is None
    # Заматченный на механика — часы в строке механика
    assert rows["Alice Wrench"]["uattend"] == 3.0

    # Доли смены по каждому механику — те же формулы, что в итогах
    assert rows["Alice Wrench"]["utilization_percent"] == 33.33          # 1.0 / 3.0
    assert rows["Alice Wrench"]["invoiced_vs_uattend_percent"] == 83.33  # 2.5 / 3.0
    # На смене был, но ни таймеров, ни проданных часов — 0%, а не прочерк
    assert rows["Random Person"]["utilization_percent"] == 0.0
    assert rows["Random Person"]["invoiced_vs_uattend_percent"] == 0.0
    # Часов uAttend у строки нет — делить не на что
    assert rows["Bob Spanner"]["uattend"] is None
    assert rows["Bob Spanner"]["utilization_percent"] is None
    assert rows["Bob Spanner"]["invoiced_vs_uattend_percent"] is None
    assert rows["Unassigned labor"]["utilization_percent"] is None
    assert rows["Unassigned labor"]["invoiced_vs_uattend_percent"] is None
    assert rows["Alice Wrench"]["actual"] == 1.0
    assert "Greg Manager" not in rows


VITALIY_ID = ObjectId()
RITA_ID = ObjectId()
UMA_ID = ObjectId()
RENAME_WINDOW = "?date_preset=custom&date_from=2019-06-03&date_to=2019-06-09"


@pytest.fixture()
def rename_seed(seed, mongo):
    """Июнь 2019 — своё окно. Vitaliy без таймеров (строка рождается в
    Invoiced): первый WO сохранён до переименования (снимок «Vitalii
    Mechanick», id строкой), второй — после (id ObjectId). Rita уволена:
    назначенные часы есть, её таймер в Actual не идёт. Uma — механик только
    с часами uAttend."""
    master = mongo["roobico_test_master"]
    shop_db = mongo[SHOP_A_DB]
    shop_a = seed["shop_a"]

    def _user(_id, email, first, last, is_active=True):
        return {
            "_id": _id, "email": email, "first_name": first, "last_name": last,
            "name": f"{first} {last}", "is_active": is_active, "tenant_id": seed["tenant_a"]["_id"],
            "shop_ids": [str(shop_a["_id"])], "role": "mechanic", "created_at": _utc(2019, 1, 1),
        }

    master.users.insert_many([
        _user(VITALIY_ID, "vitaliy.dash@test.local", "Vitaliy", "Pryyemskyy"),
        _user(RITA_ID, "rita.dash@test.local", "Rita", "Retired", is_active=False),
        _user(UMA_ID, "uma.dash@test.local", "Uma", "Attend"),
    ])

    def _wo(day, labors):
        return {
            "_id": ObjectId(), "shop_id": shop_a["_id"], "is_active": True, "status": "open",
            "work_order_date": _utc(2019, 6, day), "created_at": _utc(2019, 6, day), "labors": labors,
        }

    old_wo = _wo(4, [{"labor_id": "R1", "labor": {"description": "Brakes", "hours": 2, "assigned_mechanics": [
        {"user_id": str(VITALIY_ID), "name": "Vitalii Mechanick", "percent": 100}]}}])
    new_wo = _wo(5, [
        {"labor_id": "R2", "labor": {"description": "Oil", "hours": 1, "assigned_mechanics": [
            {"user_id": VITALIY_ID, "name": "Vitaliy Pryyemskyy", "percent": 100}]}},
        {"labor_id": "R3", "labor": {"description": "Tires", "hours": 3, "assigned_mechanics": [
            {"user_id": RITA_ID, "name": "Rita Retired", "percent": 100}]}},
    ])
    shop_db.work_orders.insert_many([old_wo, new_wo])
    shop_db.wo_time_logs.insert_one({
        "shop_id": shop_a["_id"], "work_order_id": new_wo["_id"], "labor_id": "R3",
        "user_id": RITA_ID, "user_name": "Rita Retired",
        "started_at": _utc(2019, 6, 5), "stopped_at": _utc(2019, 6, 5, 13), "seconds": 3600,
    })

    yield {"shop_id": shop_a["_id"], "wo_ids": [old_wo["_id"], new_wo["_id"]]}

    shop_db.work_orders.delete_many({"_id": {"$in": [old_wo["_id"], new_wo["_id"]]}})
    shop_db.wo_time_logs.delete_many({"work_order_id": {"$in": [old_wo["_id"], new_wo["_id"]]}})
    master.users.delete_many({"_id": {"$in": [VITALIY_ID, RITA_ID, UMA_ID]}})


def test_hours_rows_follow_current_user_name(client, rename_seed, mongo):
    """Жалоба владельца: строка механика только с Invoiced-часами называлась
    по снимку первого WO («Vitalii Mechanick»). Теперь — текущее имя из
    master.users, одна строка на человека (id строкой и ObjectId), уволенный
    помечен « (inactive)», какие часы считаются — как раньше."""
    login(client)
    data = _fetch_block(client, RENAME_WINDOW)
    chart = data["hours_chart"]
    rows = {r["name"]: r for r in chart["rows"]}

    assert rows["Vitaliy Pryyemskyy"]["invoiced"] == 3.0
    assert rows["Vitaliy Pryyemskyy"]["actual"] is None
    assert "Vitalii Mechanick" not in rows
    # Таймер уволенного (не назначаемый механик) в Actual не идёт; Invoiced — его.
    assert rows["Rita Retired (inactive)"]["invoiced"] == 3.0
    assert rows["Rita Retired (inactive)"]["actual"] is None
    assert chart["summary"]["invoiced_total"] == 6.0
    assert chart["summary"]["actual_total"] == 0.0
    legacy = {r["name"]: r["hours"] for r in data["mechanic_hours_rows"]}
    assert legacy == {"Vitaliy Pryyemskyy": 3.0, "Rita Retired (inactive)": 3.0}

    # Ещё одно переименование — дашборд сразу показывает новое имя, хотя
    # ни один WO не пересохранялся.
    master = mongo["roobico_test_master"]
    master.users.update_one({"_id": VITALIY_ID}, {"$set": {"first_name": "Vitalik", "name": "Vitalik Pryyemskyy"}})
    rows = {r["name"]: r for r in _fetch_block(client, RENAME_WINDOW)["hours_chart"]["rows"]}
    assert rows["Vitalik Pryyemskyy"]["invoiced"] == 3.0
    assert "Vitaliy Pryyemskyy" not in rows and "Vitalii Mechanick" not in rows

    # Удалённый пользователь — снимок из какого-то из его WO, строка одна.
    master.users.delete_one({"_id": VITALIY_ID})
    rows = {r["name"]: r for r in _fetch_block(client, RENAME_WINDOW)["hours_chart"]["rows"]}
    snapshot_rows = [rows[n] for n in ("Vitalii Mechanick", "Vitaliy Pryyemskyy") if n in rows]
    assert len(snapshot_rows) == 1 and snapshot_rows[0]["invoiced"] == 3.0


def test_matched_uattend_only_row_uses_live_name(client, rename_seed, seed, mongo, monkeypatch):
    """Строка механика только с часами uAttend (нет Actual и Invoiced)
    называется по internal_id, а не по закэшированному internal_name."""
    import app.utils.integrations.uattend_hours as uattend_hours
    import app.utils.integrations.uattend_match as uattend_match

    shop_db = mongo[SHOP_A_DB]
    shop_id = rename_seed["shop_id"]
    shop_db.uattend_employees.insert_one({
        "shop_id": shop_id, "uattend_user_id": 55, "first_name": "Uma", "last_name": "A.",
        "email": "", "is_active": True, "selected": True,
    })

    def fake_match(internal_for_ai, uattend_for_ai):
        return {55: {"internal_id": str(UMA_ID), "internal_name": "Stale Cache Name",
                     "internal_email": "", "confidence": 0.99}}

    def fake_load(shop_db, shop_id, date_from, date_to, exclude_uids=None):
        return {"connected": True, "by_day": {"2019-06-06": 6.0}, "by_uid": {55: 6.0}, "error": None}

    monkeypatch.setattr(uattend_match, "match_employees", fake_match)
    monkeypatch.setattr(uattend_hours, "load_uattend_period_hours", fake_load)

    login(client)
    try:
        rows = {r["name"]: r for r in _fetch_block(client, RENAME_WINDOW)["hours_chart"]["rows"]}
    finally:
        shop_db.uattend_match_cache.delete_many({"shop_id": shop_id})
        shop_db.uattend_employees.delete_many({"shop_id": shop_id})

    assert rows["Uma Attend"]["uattend"] == 6.0
    assert rows["Uma Attend"]["actual"] is None and rows["Uma Attend"]["invoiced"] is None
    assert "Stale Cache Name" not in rows


def test_hours_chart_daily_buckets_for_long_ranges(client, hours_seed):
    """Шаг графика всегда один день, даже на полугодовом диапазоне."""
    login(client)
    data = _fetch_block(
        client, "?date_preset=custom&date_from=2020-01-01&date_to=2020-06-30"
    )

    chart = data["hours_chart"]
    assert chart["bucket"] == "day"
    assert chart["labels"][0] == "2020-01-01"
    assert chart["labels"][-1] == "2020-06-30"
    assert len(chart["labels"]) == 182  # 2020 — високосный
    assert chart["invoiced"][chart["labels"].index("2020-03-03")] == 5.0
    assert chart["actual"][chart["labels"].index("2020-03-04")] == 1.5


# ── Парсеры ответа uAttend ──────────────────────────────────────────────


def test_aggregate_hours_by_day_line_items():
    from app.utils.integrations.uattend_hours import aggregate_hours_by_day

    report = {
        "Body": {
            "PunchReportLineItems": [
                {"UserId": 1, "Tot": "8:30", "Date": "03/05/2020"},
                {"UserId": 2, "Tot": 2, "Date": "2020-03-06"},
                {"UserId": 3, "Tot": "0:00", "Date": "03/05/2020"},
            ]
        }
    }
    assert aggregate_hours_by_day(report) == {"2020-03-05": 8.5, "2020-03-06": 2.0}


def test_aggregate_hours_by_day_punch_pairs():
    from app.utils.integrations.uattend_hours import aggregate_hours_by_day

    report = {
        "Punches": [
            {
                "UserId": 3,
                "PunchIn": "2020-03-07T08:00:00Z",
                "PunchOut": "2020-03-07T12:00:00Z",
            }
        ]
    }
    assert aggregate_hours_by_day(report) == {"2020-03-07": 4.0}


def test_aggregate_hours_by_user_line_items():
    from app.utils.integrations.uattend_hours import aggregate_hours_by_user

    report = {
        "Body": {
            "PunchReportLineItems": [
                {"UserId": 1, "Tot": "8:30", "Date": "03/05/2020"},
                {"UserId": 1, "Tot": "1:30", "Date": "03/06/2020"},
                {"UserId": 2, "Tot": 2, "Date": "2020-03-06"},
            ]
        }
    }
    assert aggregate_hours_by_user(report) == {1: 10.0, 2: 2.0}
