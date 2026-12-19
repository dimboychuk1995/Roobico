"""AVIR (годовая инспекция): чеклист компонентов, история и срок действия.

- create сохраняет отметки чеклиста (мусорные ключи/статусы отбрасываются);
- история юнита не затирается — вторая инспекция не удаляет первую;
- PDF собирается с отметками (X / NA / дата ремонта);
- delete-эндпоинт удаляет запись (нужен work_orders.delete);
- срок действия: +12 месяцев, статусы valid / expiring / expired;
- номер юнита из диалога хранится в самой инспекции и печатается в PDF
  вместо номера из карточки юнита (запись без поля — номер из карточки);
- правка сохранённой инспекции (нужен work_orders.edit): меняются поля
  диалога и чеклист, привязка к юниту и дата записи остаются.
"""
from __future__ import annotations

from datetime import datetime

import pytest
from bson import ObjectId
from pymongo import MongoClient

from werkzeug.security import generate_password_hash

from tests.conftest import SHOP_A_DB, SHOP_B_DB, TENANT_A_DB, TEST_MASTER, TEST_MONGO_URI, get_csrf_token, login

CREATOR = "avi.creator@test.local"
CREATOR_ROLE = "avi_creator"
PASSWORD = "password123"


@pytest.fixture(scope="module")
def mongo():
    client = MongoClient(TEST_MONGO_URI, serverSelectionTimeoutMS=3000)
    yield client
    client.close()


@pytest.fixture()
def avi_unit(seed, mongo):
    shop_db = mongo[SHOP_A_DB]
    shop_a = seed["shop_a"]

    customer = {
        "_id": ObjectId(),
        "shop_id": shop_a["_id"],
        "company_name": "AVIR Fleet LLC",
        "is_active": True,
    }
    unit = {
        "_id": ObjectId(),
        "shop_id": shop_a["_id"],
        "customer_id": customer["_id"],
        "vin": "1FUJA6CK14LM99999",
        "unit_number": "AVIR-1",
        "type": "semi_truck",
        "is_active": True,
    }
    shop_db.customers.insert_one(customer)
    shop_db.units.insert_one(unit)

    yield {"customer": customer, "unit": unit, "shop_db": shop_db}

    shop_db.annual_inspections.delete_many({"unit_id": unit["_id"]})
    shop_db.units.delete_one({"_id": unit["_id"]})
    shop_db.customers.delete_one({"_id": customer["_id"]})


def _create_inspection(client, unit, components=None, date="2026-03-01"):
    payload = {
        "unit_id": str(unit["_id"]),
        "customer_id": str(unit["customer_id"]),
        "date": date,
        "motor_carrier_operator": "AVIR Fleet LLC",
        "inspector_name": "Test Inspector",
        "vin": unit["vin"],
        "vehicle_type": "semi_truck",
    }
    if components is not None:
        payload["components"] = components
    resp = client.post(
        "/work_orders/api/annual_inspections/create",
        json=payload,
        headers={"X-CSRFToken": get_csrf_token(client)},
    )
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["ok"] is True, data
    return data["id"]


def test_create_stores_sanitized_components_and_keeps_history(client, avi_unit):
    login(client)
    shop_db = avi_unit["shop_db"]
    unit = avi_unit["unit"]

    first_id = _create_inspection(client, unit, components={
        "1a": {"status": "ok"},
        "7c": {"status": "repair", "repaired_date": "2026-03-02"},
        "12": {"status": "na"},
        "zzz": {"status": "ok"},              # неизвестный ключ — отброшен
        "2a": {"status": "great"},            # неизвестный статус — отброшен
        "3a": "ok",                            # не dict — отброшен
    })

    doc = shop_db.annual_inspections.find_one({"_id": ObjectId(first_id)})
    assert doc["components"] == {
        "1a": {"status": "ok"},
        "7c": {"status": "repair", "repaired_date": "2026-03-02"},
        "12": {"status": "na"},
    }

    # Вторая инспекция не затирает первую — история сохраняется
    second_id = _create_inspection(client, unit, components={"1a": {"status": "ok"}}, date="2026-04-01")
    assert second_id != first_id
    assert shop_db.annual_inspections.count_documents({"unit_id": unit["_id"]}) == 2

    # PDF последней инспекции скачивается
    resp = client.get(f"/work_orders/api/annual_inspections/{second_id}/download-pdf")
    assert resp.status_code == 200
    assert resp.headers["Content-Type"] == "application/pdf"


def test_preview_pdf_post_with_components(client, avi_unit):
    login(client)
    resp = client.post(
        "/work_orders/api/annual_inspections/preview-pdf",
        json={
            "unit_id": str(avi_unit["unit"]["_id"]),
            "date": "2026-03-01",
            "inspector_name": "Test Inspector",
            "vin": avi_unit["unit"]["vin"],
            "vehicle_type": "semi_truck",
            "components": {"1a": {"status": "ok"}},
        },
        headers={"X-CSRFToken": get_csrf_token(client)},
    )
    assert resp.status_code == 200
    assert resp.headers["Content-Type"] == "application/pdf"


def test_delete_inspection(client, avi_unit):
    login(client)
    shop_db = avi_unit["shop_db"]
    inspection_id = _create_inspection(client, avi_unit["unit"])

    resp = client.post(
        f"/work_orders/api/annual_inspections/{inspection_id}/delete",
        headers={"X-CSRFToken": get_csrf_token(client)},
    )
    assert resp.status_code == 200
    assert resp.get_json()["ok"] is True
    assert shop_db.annual_inspections.find_one({"_id": ObjectId(inspection_id)}) is None

    # Повторное удаление — inspection_not_found
    resp = client.post(
        f"/work_orders/api/annual_inspections/{inspection_id}/delete",
        headers={"X-CSRFToken": get_csrf_token(client)},
    )
    assert resp.get_json()["ok"] is False


def test_marked_columns_render_states():
    from app.blueprints.work_orders.services.pdf_contexts import _annual_inspection_marked_columns

    cols = _annual_inspection_marked_columns({
        "1a": {"status": "ok"},
        "1b": {"status": "repair", "repaired_date": "2026-03-02"},
        "1c": {"status": "na"},
    })
    by_letter = {i["text"][0]: i for i in cols[0][0]["items"]}
    # OK — галочка в 1-й колонке
    assert by_letter["a"]["ok_mark"] == "✔" and by_letter["a"]["repair_mark"] == ""
    # Needs repair — X во 2-й + дата в 3-й
    assert by_letter["b"]["repair_mark"] == "X" and by_letter["b"]["repaired_date"] == "03/02/26"
    # N/A — отметка в 3-й колонке, 1-я и 2-я пустые
    assert by_letter["c"]["ok_mark"] == "" and by_letter["c"]["repair_mark"] == ""
    assert by_letter["c"]["repaired_date"] == "N/A"
    # Неотмеченный пункт — пустые клетки
    assert by_letter["d"]["ok_mark"] == "" and by_letter["d"]["repair_mark"] == ""
    assert by_letter["d"]["repaired_date"] == ""


def test_type_defaults_cover_full_checklist():
    from app.blueprints.work_orders.services.inspections import (
        VEHICLE_TYPE_COMPONENT_DEFAULTS,
        annual_inspection_component_keys,
        default_components_for_type,
    )

    # Каждый пресет покрывает все пункты формы валидными статусами
    all_keys = annual_inspection_component_keys()
    for vehicle_type, defaults in VEHICLE_TYPE_COMPONENT_DEFAULTS.items():
        assert set(defaults.keys()) == all_keys, vehicle_type
        assert set(defaults.values()) <= {"ok", "na"}, vehicle_type

    trailer = default_components_for_type("semi_trailer")
    assert trailer["1g"] == {"status": "na"}   # tractor protection valve
    assert trailer["7a"] == {"status": "na"}   # steering — трейлеру не применимо
    assert trailer["10a"] == {"status": "na"}  # steering-axle tires

    truck = default_components_for_type("semi_truck")
    assert truck["1g"] == {"status": "ok"}
    assert truck["7a"] == {"status": "ok"}
    assert truck["6a"] == {"status": "na"}     # safe loading — не про тягач
    assert truck["12"] == {"status": "ok"}

    # Hot shot: electric и hydraulic различаются только тормозами 1j
    electric = default_components_for_type("hot_shot_electric")
    hydraulic = default_components_for_type("hot_shot_hydraulic")
    assert electric["1i"] == {"status": "ok"} and electric["1j"] == {"status": "na"}
    assert hydraulic["1i"] == {"status": "ok"} and hydraulic["1j"] == {"status": "ok"}
    diff = {k for k in electric if electric[k] != hydraulic[k]}
    assert diff == {"1j"}

    pickup = default_components_for_type("pickup_truck")
    assert pickup["1k"] == {"status": "ok"}    # vacuum systems
    assert pickup["9c"] == {"status": "na"}

    # Для неизвестного типа пресета нет
    assert default_components_for_type("bus") == {}


def test_create_stores_report_number(client, avi_unit):
    login(client)
    shop_db = avi_unit["shop_db"]
    unit = avi_unit["unit"]

    resp = client.post(
        "/work_orders/api/annual_inspections/create",
        json={
            "unit_id": str(unit["_id"]),
            "customer_id": str(unit["customer_id"]),
            "date": "2026-05-01",
            "vin": unit["vin"],
            "vehicle_type": "semi_trailer",
            "report_number": "LTS-000123",
        },
        headers={"X-CSRFToken": get_csrf_token(client)},
    )
    data = resp.get_json()
    assert data["ok"] is True
    doc = shop_db.annual_inspections.find_one({"_id": ObjectId(data["id"])})
    assert doc["report_number"] == "LTS-000123"

    # Вписанный номер попадает в PDF-контекст вместо хвоста _id
    from app.blueprints.work_orders.services.pdf_contexts import _build_annual_inspection_pdf_context
    ctx = _build_annual_inspection_pdf_context(shop_db, doc)
    assert ctx["report_number"] == "LTS-000123"


def test_inspection_expiry_and_status():
    from app.blueprints.work_orders.services.inspections import (
        inspection_expiry,
        inspection_expiry_status,
    )

    base = datetime(2026, 3, 1, 12, 0, 0)
    expires = inspection_expiry({"inspection_date": base})
    assert expires == datetime(2027, 3, 1, 12, 0, 0)

    now = datetime(2026, 8, 1)
    assert inspection_expiry_status(expires, now=now) == "valid"
    assert inspection_expiry_status(expires, now=datetime(2027, 2, 15)) == "expiring"
    assert inspection_expiry_status(expires, now=datetime(2027, 3, 2)) == "expired"
    assert inspection_expiry_status(None) == ""

    # 29 февраля не ломает расчёт
    leap = inspection_expiry({"inspection_date": datetime(2028, 2, 29)})
    assert leap == datetime(2029, 2, 28)


def test_inspection_modal_available_on_customer_pages(client, avi_unit):
    """Модалка и кнопка запуска есть на странице юнита и в списке юнитов."""
    login(client)
    unit = avi_unit["unit"]
    cid, uid = str(unit["customer_id"]), str(unit["_id"])

    resp = client.get(f"/customers/{cid}/units/{uid}")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'id="annualInspectionModal"' in html
    assert "data-avi-open" in html
    assert f'data-avi-unit-id="{uid}"' in html

    resp = client.get(f"/customers/{cid}?tab=units")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'id="annualInspectionModal"' in html
    assert f'data-avi-unit-id="{uid}"' in html


def test_standalone_inspection_without_unit(client, avi_unit):
    """Perks: инспекция без юнита в системе — достаточно VIN + типа."""
    login(client)
    shop_db = avi_unit["shop_db"]

    # Без юнита и без VIN — отказ
    resp = client.post(
        "/work_orders/api/annual_inspections/create",
        json={"vehicle_type": "semi_trailer"},
        headers={"X-CSRFToken": get_csrf_token(client)},
    )
    assert resp.get_json()["ok"] is False
    assert resp.get_json()["error"] == "vin_required"

    resp = client.post(
        "/work_orders/api/annual_inspections/create",
        json={
            "vin": "QUICKVIN123456789",
            "vehicle_type": "semi_trailer",
            "motor_carrier_operator": "Walk-in Fleet LLC",
            "date": "2026-06-01",
            "components": {"1a": {"status": "ok"}},
        },
        headers={"X-CSRFToken": get_csrf_token(client)},
    )
    data = resp.get_json()
    assert data["ok"] is True, data
    doc = shop_db.annual_inspections.find_one({"_id": ObjectId(data["id"])})
    assert doc["unit_id"] is None
    assert doc["vin"] == "QUICKVIN123456789"
    assert doc["motor_carrier_operator"] == "Walk-in Fleet LLC"

    # PDF скачивается и без юнита
    resp = client.get(f"/work_orders/api/annual_inspections/{data['id']}/download-pdf")
    assert resp.status_code == 200
    assert resp.headers["Content-Type"] == "application/pdf"

    shop_db.annual_inspections.delete_one({"_id": ObjectId(data["id"])})


def test_perks_pages(client, avi_unit):
    """Perks: индекс с карточкой и страница AVIR с реестром и модалкой."""
    login(client)
    inspection_id = _create_inspection(client, avi_unit["unit"])

    resp = client.get("/perks")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Annual Inspection" in html

    resp = client.get("/perks/annual-inspection")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'id="annualInspectionModal"' in html
    assert 'data-avi-standalone="1"' in html
    # Созданная инспекция видна в реестре (по хвосту id — report number)
    assert inspection_id[-6:].upper() in html
    assert f'data-avi-delete="{inspection_id}"' in html


def test_component_keys_are_unique_and_stable():
    from app.blueprints.work_orders.services.inspections import (
        annual_inspection_checklist,
        annual_inspection_component_keys,
    )

    keys = [
        item["key"]
        for column in annual_inspection_checklist()
        for section in column
        for item in section["items"]
    ]
    assert len(keys) == len(set(keys)), "component keys must be unique"
    known = annual_inspection_component_keys()
    for expected in ("1a", "1k", "2f", "5", "7j", "12", "13"):
        assert expected in known


# ── номер юнита в инспекции ─────────────────────────────────────────────

def _post(client, path, payload):
    return client.post(path, json=payload, headers={"X-CSRFToken": get_csrf_token(client)})


def _pdf_context(shop_db, inspection_id):
    from app.blueprints.work_orders.services.pdf_contexts import _build_annual_inspection_pdf_context

    doc = shop_db.annual_inspections.find_one({"_id": ObjectId(inspection_id)})
    return doc, _build_annual_inspection_pdf_context(shop_db, doc)


def _pdf_text(pdf_bytes) -> str:
    fitz = pytest.importorskip("fitz")
    with fitz.open(stream=pdf_bytes, filetype="pdf") as pdf:
        return "\n".join(page.get_text() for page in pdf)


def test_unit_number_from_the_dialog_is_stored_and_printed(client, avi_unit):
    login(client)
    shop_db = avi_unit["shop_db"]
    unit = avi_unit["unit"]
    base = {
        "unit_id": str(unit["_id"]),
        "customer_id": str(unit["customer_id"]),
        "date": "2026-03-01",
        "vin": unit["vin"],
        "vehicle_type": "semi_truck",
    }

    # Вписанный номер печатается вместо номера из карточки юнита (AVIR-1)
    data = _post(client, "/work_orders/api/annual_inspections/create",
                 {**base, "fleet_unit_number": "  FLEET-77 "}).get_json()
    assert data["ok"] is True, data
    doc, ctx = _pdf_context(shop_db, data["id"])
    assert doc["fleet_unit_number"] == "FLEET-77"
    assert ctx["fleet_unit_number"] == "FLEET-77"

    resp = client.get(f"/work_orders/api/annual_inspections/{data['id']}/download-pdf")
    assert resp.status_code == 200
    assert "AnnualInspection-FLEET-77-" in resp.headers["Content-Disposition"]
    text = _pdf_text(resp.data)
    assert "FLEET-77" in text and "AVIR-1" not in text

    # Поле очистили в диалоге — клетка пустая, номер юнита сам не подставляется
    data = _post(client, "/work_orders/api/annual_inspections/create",
                 {**base, "fleet_unit_number": ""}).get_json()
    doc, ctx = _pdf_context(shop_db, data["id"])
    assert doc["fleet_unit_number"] == ""
    assert ctx["fleet_unit_number"] == ""

    # Запрос без поля (запись «как раньше») — печатается номер из карточки
    data = _post(client, "/work_orders/api/annual_inspections/create", base).get_json()
    doc, ctx = _pdf_context(shop_db, data["id"])
    assert "fleet_unit_number" not in doc
    assert ctx["fleet_unit_number"] == "AVIR-1"

    # Карточку юнита инспекция не меняет
    assert shop_db.units.find_one({"_id": unit["_id"]})["unit_number"] == "AVIR-1"


def test_preview_prints_the_typed_unit_number(client, avi_unit):
    login(client)
    resp = _post(client, "/work_orders/api/annual_inspections/preview-pdf", {
        "unit_id": str(avi_unit["unit"]["_id"]),
        "date": "2026-03-01",
        "vin": avi_unit["unit"]["vin"],
        "vehicle_type": "semi_truck",
        "fleet_unit_number": "PREVIEW-5",
    })
    assert resp.status_code == 200
    text = _pdf_text(resp.data)
    assert "PREVIEW-5" in text and "AVIR-1" not in text


def test_quick_inspection_has_its_own_unit_number(client, avi_unit):
    """Perks: юнита в системе нет — номер берётся только из диалога."""
    login(client)
    shop_db = avi_unit["shop_db"]
    data = _post(client, "/work_orders/api/annual_inspections/create", {
        "vin": "QUICKVIN000000077",
        "vehicle_type": "semi_trailer",
        "motor_carrier_operator": "Walk-in Fleet LLC",
        "date": "2026-06-01",
        "fleet_unit_number": "TRL-9",
    }).get_json()
    assert data["ok"] is True, data
    try:
        doc, ctx = _pdf_context(shop_db, data["id"])
        assert doc["unit_id"] is None
        assert ctx["fleet_unit_number"] == "TRL-9"

        html = client.get("/perks/annual-inspection").get_data(as_text=True)
        assert "TRL-9" in html
        assert f'data-avi-edit="{data["id"]}"' in html
    finally:
        shop_db.annual_inspections.delete_one({"_id": ObjectId(data["id"])})


# ── правка сохранённой инспекции ────────────────────────────────────────

@pytest.fixture(scope="module")
def creator(seed, mongo):
    """Создаёт инспекции, но не правит: work_orders.create без work_orders.edit."""
    mongo[TENANT_A_DB].roles.update_one(
        {"key": CREATOR_ROLE},
        {"$set": {"key": CREATOR_ROLE, "name": "Inspection creator", "is_system": False,
                  "permissions": ["customers.view", "work_orders.view", "work_orders.view_costs",
                                  "work_orders.create"]}},
        upsert=True,
    )
    user = {
        "_id": ObjectId(), "email": CREATOR, "password_hash": generate_password_hash(PASSWORD),
        "first_name": "Cora", "last_name": "Creator", "is_active": True,
        "tenant_id": seed["tenant_a"]["_id"], "shop_ids": [str(seed["shop_a"]["_id"])],
        "role": CREATOR_ROLE, "created_at": datetime.utcnow(),
    }
    mongo[TEST_MASTER].users.insert_one(user)
    yield user
    mongo[TEST_MASTER].users.delete_one({"_id": user["_id"]})
    mongo[TENANT_A_DB].roles.delete_one({"key": CREATOR_ROLE})


def test_edit_endpoint_returns_what_the_pdf_shows(client, avi_unit):
    login(client)
    unit = avi_unit["unit"]
    inspection_id = _create_inspection(client, unit, components={
        "1a": {"status": "ok"},
        "7c": {"status": "repair", "repaired_date": "2026-03-02"},
    })

    resp = client.get(f"/work_orders/api/annual_inspections/{inspection_id}")
    assert resp.status_code == 200
    item = resp.get_json()["item"]
    assert item["id"] == inspection_id
    assert item["unit_id"] == str(unit["_id"])
    assert item["date"] == "2026-03-01"
    assert item["vin"] == unit["vin"]
    assert item["vehicle_type"] == "semi_truck"
    assert item["inspector_name"] == "Test Inspector"
    assert item["motor_carrier_operator"] == "AVIR Fleet LLC"
    assert item["report_number"] == ""          # авто-номер в поле не подставляется
    assert item["inspector_qualified"] is True
    # Своего номера у записи нет — отдаём номер юнита, который печатается в PDF
    assert item["fleet_unit_number"] == "AVIR-1"
    assert item["components"] == {
        "1a": {"status": "ok"},
        "7c": {"status": "repair", "repaired_date": "2026-03-02"},
    }

    assert client.get("/work_orders/api/annual_inspections/not-an-id").status_code == 400
    assert client.get(f"/work_orders/api/annual_inspections/{ObjectId()}").status_code == 404


def test_update_changes_the_form_fields_and_keeps_the_record(client, avi_unit):
    login(client)
    shop_db = avi_unit["shop_db"]
    unit = avi_unit["unit"]
    inspection_id = _create_inspection(client, unit, components={"1a": {"status": "ok"}})
    before = shop_db.annual_inspections.find_one({"_id": ObjectId(inspection_id)})

    resp = _post(client, f"/work_orders/api/annual_inspections/{inspection_id}/update", {
        # привязку правка не меняет, даже если клиент прислал другую
        "unit_id": str(ObjectId()),
        "customer_id": str(ObjectId()),
        "work_order_id": str(ObjectId()),
        "date": "2026-04-15",
        "report_number": "LTS-000777",
        "fleet_unit_number": "T-204",
        "motor_carrier_operator": "Renamed Fleet Inc",
        "address": "1 Main St",
        "city_state_zip": "Joliet, IL 60431",
        "inspector_name": "Second Inspector",
        "inspector_qualified": False,
        "vin": "1fuja6ck14lm00001",
        "inspection_agency": "Shop A",
        "vehicle_type": "semi_trailer",
        "components": {
            "1a": {"status": "repair", "repaired_date": "2026-04-16"},
            "12": {"status": "na"},
            "zzz": {"status": "ok"},          # неизвестный ключ — отброшен
        },
    })
    assert resp.status_code == 200
    assert resp.get_json() == {"ok": True, "id": inspection_id}

    doc = shop_db.annual_inspections.find_one({"_id": ObjectId(inspection_id)})
    assert doc["report_number"] == "LTS-000777"
    assert doc["fleet_unit_number"] == "T-204"
    assert doc["motor_carrier_operator"] == "Renamed Fleet Inc"
    assert doc["address"] == "1 Main St"
    assert doc["city_state_zip"] == "Joliet, IL 60431"
    assert doc["inspector_name"] == "Second Inspector"
    assert doc["inspector_qualified"] is False
    assert doc["vin"] == "1FUJA6CK14LM00001"
    assert doc["inspection_agency"] == "Shop A"
    assert doc["vehicle_type"] == "semi_trailer"
    assert doc["components"] == {
        "1a": {"status": "repair", "repaired_date": "2026-04-16"},
        "12": {"status": "na"},
    }
    assert doc["inspection_date"] != before["inspection_date"]
    assert doc["updated_at"] is not None

    # Запись та же: привязка, автор и дата записи не тронуты, новых записей нет
    for key in ("unit_id", "customer_id", "work_order_id", "created_at", "created_by", "shop_id"):
        assert doc[key] == before[key], key
    assert shop_db.annual_inspections.count_documents({"unit_id": unit["_id"]}) == 1

    # PDF и диалог правки показывают новые значения
    _doc, ctx = _pdf_context(shop_db, inspection_id)
    assert ctx["fleet_unit_number"] == "T-204"
    assert ctx["report_number"] == "LTS-000777"
    assert ctx["inspection_date_label"] == "04/15/2026"
    item = client.get(f"/work_orders/api/annual_inspections/{inspection_id}").get_json()["item"]
    assert item["date"] == "2026-04-15"
    assert item["fleet_unit_number"] == "T-204"

    # Срок действия считается от новой даты инспекции
    html = client.get(f"/customers/{unit['customer_id']}/units/{unit['_id']}").get_data(as_text=True)
    assert "04/15/2027" in html


def test_update_writes_what_changed_to_the_audit_journal(client, avi_unit, mongo):
    login(client)
    unit = avi_unit["unit"]
    inspection_id = _create_inspection(client, unit, components={"1a": {"status": "ok"}})
    journal = mongo[TEST_MASTER].audit_journal

    resp = _post(client, f"/work_orders/api/annual_inspections/{inspection_id}/update", {
        "date": "2026-03-01",
        "motor_carrier_operator": "AVIR Fleet LLC",
        "inspector_name": "Test Inspector",
        "vin": unit["vin"],
        "vehicle_type": "semi_truck",
        "fleet_unit_number": "T-204",
        "components": {"1a": {"status": "repair", "repaired_date": "2026-03-02"}},
    })
    assert resp.get_json()["ok"] is True

    event = journal.find_one({"entity_id": inspection_id, "action": "update"})
    if event is None:
        event = journal.find_one({"entity_id": ObjectId(inspection_id), "action": "update"})
    assert event is not None
    changes = {c["label"]: (c["old"], c["new"]) for c in event["changes"]}
    # Только то, что реально поменялось; «было» у номера — номер из карточки юнита
    assert changes == {
        "Unit number": ("AVIR-1", "T-204"),
        "Checklist": ("1a OK", "1a NR 2026-03-02"),
    }


def test_update_refusals(client, avi_unit, seed, mongo):
    login(client)
    shop_db = avi_unit["shop_db"]

    assert _post(client, "/work_orders/api/annual_inspections/not-an-id/update", {}).status_code == 400
    resp = _post(client, f"/work_orders/api/annual_inspections/{ObjectId()}/update", {"vin": "X"})
    assert resp.status_code == 404
    assert resp.get_json()["error"] == "inspection_not_found"

    # Быстрая инспекция (без юнита) не может остаться без VIN
    data = _post(client, "/work_orders/api/annual_inspections/create",
                 {"vin": "QUICKVIN000000088", "vehicle_type": "semi_trailer"}).get_json()
    quick_id = data["id"]
    try:
        resp = _post(client, f"/work_orders/api/annual_inspections/{quick_id}/update",
                     {"vin": "  ", "vehicle_type": "semi_trailer"})
        assert resp.status_code == 400
        assert resp.get_json()["error"] == "vin_required"
        assert shop_db.annual_inspections.find_one({"_id": ObjectId(quick_id)})["vin"] == "QUICKVIN000000088"
    finally:
        shop_db.annual_inspections.delete_one({"_id": ObjectId(quick_id)})

    # Инспекция чужого магазина не читается и не правится
    foreign = {
        "_id": ObjectId(), "shop_id": seed["shop_b"]["_id"], "unit_id": None,
        "vin": "FOREIGNVIN0000001", "vehicle_type": "semi_trailer",
        "inspector_name": "Shop B Inspector", "created_at": datetime.utcnow(),
    }
    mongo[SHOP_B_DB].annual_inspections.insert_one(foreign)
    try:
        assert client.get(f"/work_orders/api/annual_inspections/{foreign['_id']}").status_code == 404
        resp = _post(client, f"/work_orders/api/annual_inspections/{foreign['_id']}/update",
                     {"vin": "HIJACKED", "vehicle_type": "semi_trailer"})
        assert resp.status_code == 404
        assert mongo[SHOP_B_DB].annual_inspections.find_one({"_id": foreign["_id"]})["vin"] == "FOREIGNVIN0000001"
    finally:
        mongo[SHOP_B_DB].annual_inspections.delete_one({"_id": foreign["_id"]})


def test_edit_needs_the_edit_permission(client, avi_unit, creator):
    """Создавать инспекции можно и без права правки WO — править нельзя."""
    login(client)
    unit = avi_unit["unit"]
    shop_db = avi_unit["shop_db"]
    inspection_id = _create_inspection(client, unit)
    cid, uid = str(unit["customer_id"]), str(unit["_id"])

    # Владелец видит кнопки правки
    assert f'data-avi-edit="{inspection_id}"' in client.get(f"/customers/{cid}/units/{uid}").get_data(as_text=True)
    assert f'data-avi-edit="{inspection_id}"' in client.get("/perks/annual-inspection").get_data(as_text=True)

    client.get("/logout")
    login(client, email=CREATOR, password=PASSWORD)

    html = client.get(f"/customers/{cid}/units/{uid}").get_data(as_text=True)
    assert "data-avi-open" in html                      # создавать по-прежнему можно
    assert "data-avi-edit" not in html
    assert "data-avi-edit" not in client.get("/perks/annual-inspection").get_data(as_text=True)

    resp = client.get(f"/work_orders/api/annual_inspections/{inspection_id}")
    assert resp.status_code == 403
    resp = _post(client, f"/work_orders/api/annual_inspections/{inspection_id}/update",
                 {"vin": unit["vin"], "vehicle_type": "semi_truck", "inspector_name": "Changed"})
    assert resp.status_code == 403
    assert resp.get_json()["required"] == "work_orders.edit"
    assert shop_db.annual_inspections.find_one({"_id": ObjectId(inspection_id)})["inspector_name"] == "Test Inspector"

    # Превью при создании ему по-прежнему доступно
    resp = _post(client, "/work_orders/api/annual_inspections/preview-pdf",
                 {"vin": unit["vin"], "vehicle_type": "semi_truck"})
    assert resp.status_code == 200


def test_dialog_has_the_unit_number_field_prefilled_from_the_unit(client, avi_unit):
    login(client)
    unit = avi_unit["unit"]
    cid, uid = str(unit["customer_id"]), str(unit["_id"])

    html = client.get(f"/customers/{cid}/units/{uid}").get_data(as_text=True)
    assert 'id="aviUnitNumberInput"' in html
    assert 'data-avi-unit-number="AVIR-1"' in html

    html = client.get(f"/customers/{cid}?tab=units").get_data(as_text=True)
    assert 'data-avi-unit-number="AVIR-1"' in html
    assert f'data-avi-vin="{unit["vin"]}"' in html

    # Юнит без номера и без VIN: в диалог уходят пустые поля, а не прочерки
    bare = {"_id": ObjectId(), "shop_id": unit["shop_id"], "customer_id": unit["customer_id"],
            "make": "Bare", "is_active": True, "created_at": datetime.utcnow()}
    avi_unit["shop_db"].units.insert_one(bare)
    try:
        html = client.get(f"/customers/{cid}?tab=units").get_data(as_text=True)
        button = html.split(f'data-avi-unit-id="{bare["_id"]}"', 1)[1].split("</button>", 1)[0]
        assert 'data-avi-vin=""' in button
        assert 'data-avi-unit-number=""' in button
    finally:
        avi_unit["shop_db"].units.delete_one({"_id": bare["_id"]})
