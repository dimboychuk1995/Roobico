"""
Механик-режим: сборка и merge сохранений WO.

Механик присылает только описание работ и парты (part_id/part_number + qty);
клиентские цены/часы/ставки/статусы игнорируются. Цены проставляет сервер:
cost = average_cost из каталога, price = suggest_part_price (те же
прайсинг-правила, что в веб-автозаполнении). Сохранение существующего WO —
трёхсторонний merge (labor_merge.py, merge_mechanic_edit) по стабильному
labor_id: менеджерские поля (hours, rate, назначения, подправленные цены) и
правки коллег, которых клиент не видел, не затираются. Все записи labors
здесь — CAS по labors_rev (edit_views.py).
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from app.constants.part_units import DEFAULT_PART_UNIT
from app.blueprints.work_orders.services.common import catalog_part_unit, f64, i32, round2
from app.blueprints.work_orders.services.mobile_editor import suggest_part_price

_log = logging.getLogger(__name__)


def parse_mileage(value):
    """Пробег из формы: None, если не передан/мусор — тогда юнит не трогаем."""
    if value is None or str(value).strip() == "":
        return None
    try:
        n = int(float(str(value).strip().replace(",", "")))
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


# Сохранение механика без текущего пробега юнита не принимается: ввод
# пробега — обязательный шаг перед работой (окно подтверждения в приложении
# и на веб-странице механика).
MILEAGE_REQUIRED_ERROR = {
    "ok": False,
    "error": "mileage_required",
    "message": "Enter the unit's current mileage before saving.",
}


def odometer_moves_forward(current_value, new_value) -> bool:
    """Одометр юнита двигаем только вперёд: меньшее значение остаётся
    снимком на WO (опечатка, старый WO), но юнит не откатывает."""
    current = parse_mileage(current_value)
    return current is None or new_value >= current


def _resolve_part_doc(shop_db, shop_id, part_id_raw, part_number):
    from app.blueprints.work_orders.services.common import oid

    part_id = oid(part_id_raw)
    if part_id:
        doc = shop_db.parts.find_one({"_id": part_id, "shop_id": shop_id, "is_active": True})
        if doc:
            return doc
    pn = str(part_number or "").strip()
    if pn:
        return shop_db.parts.find_one(
            {"part_number": pn, "shop_id": shop_id, "is_active": True}
        )
    return None


def _catalog_misc_items(part_doc: dict) -> list[dict]:
    """Misc-чарджи запчасти из каталога — в формате misc-items JSON WO."""
    if not part_doc.get("misc_has_charge"):
        return []
    items = []
    for ch in part_doc.get("misc_charges") or []:
        if not isinstance(ch, dict):
            continue
        description = str(ch.get("description") or "").strip()
        price = round2(ch.get("price") or 0)
        if not description or price <= 0:
            continue
        items.append({
            "description": description,
            "price": price,
            "taxable": ch.get("taxable") is not False,
        })
    return items


def _attach_catalog_misc_items(parts: list[dict]) -> None:
    """
    Misc-чарджи каталога с новых строк механика → JSON-список на ПЕРВОЙ
    строке партов блока — тот же формат и место, куда пишет веб-автозаполнение
    менеджера (quantity = qty строки, partIndex — индекс строки-источника).
    Уже сохранённые в JSON позиции (ручные и от других строк) не трогаем.
    """
    new_items = []
    for idx, p in enumerate(parts):
        items = p.pop("_catalog_misc_items", None) or []
        qty = i32(p.get("qty")) or 0
        if qty <= 0:
            continue
        for it in items:
            new_items.append({**it, "quantity": qty, "partIndex": idx})

    if not parts or not new_items:
        return

    existing = []
    raw = str(parts[0].get("misc_charge_description") or "").strip()
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                existing = parsed
        except ValueError:
            existing = []
    parts[0]["misc_charge_description"] = json.dumps(existing + new_items)


def _customer_default_rate_code(shop_db, customer_id) -> str:
    """
    default_labor_rate кастомера: ObjectId ставки (новый формат) или
    legacy-код строкой ("standart" — старая опечатка в данных).
    """
    from bson import ObjectId

    from app.blueprints.work_orders.services.common import oid

    cid = oid(customer_id)
    if not cid:
        return ""
    doc = shop_db.customers.find_one({"_id": cid}, {"default_labor_rate": 1})
    value = (doc or {}).get("default_labor_rate")
    if isinstance(value, ObjectId):
        rate = shop_db.labor_rates.find_one({"_id": value}, {"code": 1})
        return str((rate or {}).get("code") or "").strip()
    legacy = str(value or "").strip()
    if legacy.lower() == "standart":
        return "standard"
    return legacy


def _default_rate_code(shop_db, shop_id, customer_id=None) -> str:
    """
    Ставка для работ механика без пресета: дефолтная ставка кастомера
    (как в веб-форме менеджера), иначе "standard", иначе первая активная
    ставка магазина. Без ставки labor total был бы $0.
    """
    from app.blueprints.work_orders.services.lookups import get_labor_rates

    rates = get_labor_rates(shop_db, shop_id)
    if not rates:
        return ""

    by_code = {
        str(r.get("code") or "").strip().lower(): str(r.get("code") or "")
        for r in rates
    }
    customer_code = _customer_default_rate_code(shop_db, customer_id).strip().lower()
    if customer_code and customer_code in by_code:
        return by_code[customer_code]
    if "standard" in by_code:
        return by_code["standard"]
    return str(rates[0].get("code") or "")


def _autofill_part(shop_db, shop_id, customer_id, raw_part: dict, pinned_prices: dict | None = None) -> dict:
    """
    Новая строка запчасти от механика: qty от клиента, деньги — с сервера.

    pinned_prices — закреплённые цены пресета (см. _preset_pinned_prices):
    строка, пришедшая из сервис-темплейта с ручной ценой, получает её,
    как при применении того же пресета менеджером на вебе.
    """
    qty = i32(raw_part.get("qty")) or 0
    part_doc = _resolve_part_doc(
        shop_db, shop_id, raw_part.get("part_id"), raw_part.get("part_number")
    )
    if part_doc:
        core_charge = (
            round2(part_doc.get("core_cost") or 0)
            if part_doc.get("core_has_charge")
            else 0.0
        )
        pinned_price = None
        if pinned_prices:
            pinned_price = pinned_prices.get(f"id:{part_doc['_id']}")
            if pinned_price is None:
                pn_key = str(part_doc.get("part_number") or "").strip().lower()
                if pn_key:
                    pinned_price = pinned_prices.get(f"pn:{pn_key}")
        return {
            "part_id": str(part_doc["_id"]),
            "part_number": str(part_doc.get("part_number") or "").strip(),
            "description": (
                str(raw_part.get("description") or "").strip()
                or str(part_doc.get("description") or "").strip()
            ),
            "qty": qty,
            "cost": round2(part_doc.get("average_cost") or 0),
            "price": suggest_part_price(
                shop_db, shop_id, customer_id, part_doc, pinned_price=pinned_price
            ),
            "core_charge": core_charge,
            "misc_charge": 0,
            "misc_charge_description": "",
            "one_time_part": False,
            # Единица измерения — из каталога (gal/qt/…), как при выборе на вебе
            "unit": catalog_part_unit(part_doc),
            # Временный ключ: misc-чарджи каталога, забирает
            # _attach_catalog_misc_items при сборке блока.
            "_catalog_misc_items": _catalog_misc_items(part_doc),
        }
    # Не нашли в каталоге — ручная строка без цен, менеджер заполнит.
    return {
        "part_id": "",
        "part_number": str(raw_part.get("part_number") or "").strip(),
        "description": str(raw_part.get("description") or "").strip(),
        "qty": qty,
        "cost": 0,
        "price": 0,
        "core_charge": 0,
        "misc_charge": 0,
        "misc_charge_description": "",
        "one_time_part": True,
        "unit": DEFAULT_PART_UNIT,
    }


def _stored_part_key(p: dict) -> str:
    part_id = str(p.get("part_id") or "").strip()
    if part_id:
        return f"id:{part_id}"
    return f"pn:{str(p.get('part_number') or '').strip().lower()}"


def _stored_block_to_payload(block: dict, block_totals: dict) -> dict:
    """Существующий блок WO -> payload-форма compute_labors_and_totals.

    Метки merge блока (client_key, minted — см. labor_merge.py) переносятся:
    без них пересчёт WO (таймеры, transfer) стирал бы их, и id-less строка
    старого клиента после стопа таймера превращалась бы в дубль.
    """
    labor_src = block.get("labor") if isinstance(block.get("labor"), dict) else {}
    labor_base = round2((block_totals or {}).get("labor") or 0)
    stored_parts = block.get("parts") if isinstance(block.get("parts"), list) else []
    out = {
        "labor_id": str(block.get("labor_id") or ""),
        "description": str(labor_src.get("description") or "").strip(),
        "hours": str(labor_src.get("hours") or "").strip(),
        "rate_code": str(labor_src.get("rate_code") or "").strip(),
        # Фиксируем сохранённую labor base как ручной total, чтобы merge
        # не пересчитал сумму по текущей (возможно изменённой) ставке.
        "labor_total": labor_base if labor_base > 0 else None,
        "issue_description": str(labor_src.get("issue_description") or "").strip(),
        "hours_source": str(labor_src.get("hours_source") or "").strip(),
        "assigned_mechanics": labor_src.get("assigned_mechanics") or [],
        "parts": [dict(p) for p in stored_parts if isinstance(p, dict)],
    }
    client_key = str(block.get("client_key") or "").strip()
    if client_key:
        out["client_key"] = client_key
    if isinstance(block.get("minted"), dict):
        out["minted"] = dict(block["minted"])
    return out


def _preset_defaults(shop_db, shop_id, preset_id_raw) -> dict:
    """
    Часы/ставка пресета для новой работы механика: часы биллинга фиксированы
    пресетом и не зависят от фактически затреканного времени.
    """
    from app.blueprints.work_orders.services.common import oid

    pid = oid(preset_id_raw)
    if not pid:
        return {}
    doc = shop_db.wo_presets.find_one(
        {"_id": pid, "shop_id": shop_id, "is_active": True},
        {"labor_hours": 1, "labor_rate_code": 1, "parts": 1},
    )
    if not doc:
        return {}

    out: dict = {}
    try:
        hours = float(doc.get("labor_hours") or 0)
    except (TypeError, ValueError):
        hours = 0.0
    if hours > 0:
        out["hours"] = str(doc.get("labor_hours"))
        out["hours_source"] = "preset"
    rate_code = str(doc.get("labor_rate_code") or "").strip()
    if rate_code:
        out["rate_code"] = rate_code
    pinned = _preset_pinned_prices(doc)
    if pinned:
        out["pinned_prices"] = pinned
    return out


def _preset_pinned_prices(preset_doc: dict) -> dict:
    """
    Закреплённые вручную цены партов пресета (price_overridden) →
    {"id:<part_id>": price, "pn:<part_number lower>": price}. Механик
    шлёт из пресета только парт и qty, поэтому ручную цену темплейта
    сервер должен подхватить сам — иначе строка уходит по selling price /
    матрице, а на вебе тот же пресет даёт закреплённую цену.
    Первое закреплённое вхождение парта побеждает.
    """
    out: dict = {}
    for p in preset_doc.get("parts") or []:
        if not isinstance(p, dict) or not p.get("price_overridden"):
            continue
        try:
            price = float(p.get("price"))
        except (TypeError, ValueError):
            continue
        part_id = str(p.get("part_id") or "").strip()
        if part_id:
            out.setdefault(f"id:{part_id}", price)
        pn = str(p.get("part_number") or "").strip().lower()
        if pn:
            out.setdefault(f"pn:{pn}", price)
    return out


def build_mechanic_labors_payload(shop_db, shop, customer_id, payload_labors) -> list[dict]:
    """Создание WO механиком: все парты автозаполняются сервером."""
    default_rate_code = _default_rate_code(shop_db, shop["_id"], customer_id)
    out = []
    for raw in payload_labors or []:
        if not isinstance(raw, dict):
            continue
        # Работа из пресета: часы, ставка и закреплённые цены партов — из
        # пресета (клиентские значения механика игнорируются, как и
        # остальные денежные поля). Без пресета ставка — дефолтная ставка
        # магазина, чтобы затреканные часы биллинговались, а не давали $0.
        preset = _preset_defaults(shop_db, shop["_id"], raw.get("preset_id"))
        pinned_prices = preset.get("pinned_prices")
        raw_parts = raw.get("parts") if isinstance(raw.get("parts"), list) else []
        parts = [
            _autofill_part(shop_db, shop["_id"], customer_id, p, pinned_prices)
            for p in raw_parts
            if isinstance(p, dict) and (
                str(p.get("part_id") or "").strip()
                or str(p.get("part_number") or "").strip()
                or str(p.get("description") or "").strip()
            )
        ]
        _attach_catalog_misc_items(parts)
        row = {
            "labor_id": str(raw.get("labor_id") or ""),
            "description": str(raw.get("description") or "").strip(),
            "hours": preset.get("hours", ""),
            "rate_code": preset.get("rate_code") or default_rate_code,
            "labor_total": None,
            "issue_description": str(raw.get("issue_description") or "").strip(),
            "hours_source": preset.get("hours_source", ""),
            "assigned_mechanics": [],
            "parts": parts,
        }
        # Ключ новой строки от клиента (merge_protocol 1) — на сохранённый блок.
        client_key = str(raw.get("client_key") or "").strip()
        if client_key:
            row["client_key"] = client_key
        out.append(row)
    return out


def _is_blank_part(p: dict) -> bool:
    return not (
        str(p.get("part_id") or "").strip()
        or str(p.get("part_number") or "").strip()
        or str(p.get("description") or "").strip()
    )


def merge_mechanic_edit(shop_db, shop, existing_wo: dict, payload_labors, *, base=None, **ctx):
    """
    Сохранение механика (веб-страница механика, приложение механика):
    трёхсторонний merge base × current × mine по MECHANIC_SPEC
    (labor_merge.merge_labors). Возвращает MergeResult; .rows — payload для
    compute_labors_and_totals.

    Механик правит только тексты работ и состав/qty/описания запчастей:
    hours/ставка/назначения/цены остаются из текущего WO (клиентские деньги
    игнорируются). Новая строка — build_mechanic_labors_payload (дефолтная
    ставка, пресет), новая запчасть — _autofill_part (цены сервера, misc
    каталога становится auto-позициями блока). Строка, которой нет в
    payload, удаляется, только если клиент её видел (она есть в base) и её
    никто не менял и не ведёт таймер; без base (старый клиент без своей
    вьюхи) по отсутствию ничего не удаляется.

    base — BaseChoice.rows (компактные строки edit view) или None;
    ctx — поля MergeContext (user_id, sid, now, legacy, running_labor_ids,
    is_mechanic_web, base_minted, extra_notes, force_foreign, ...).
    Вызывать на каждой попытке CAS с документом этой попытки.
    """
    from app.blueprints.work_orders.services import edit_views as ev
    from app.blueprints.work_orders.services.labor_merge import MECHANIC_SPEC, MergeContext, merge_labors

    customer_id = existing_wo.get("customer_id")

    def new_block(raw: dict) -> dict:
        return build_mechanic_labors_payload(shop_db, shop, customer_id, [raw])[0]

    def new_part(raw: dict):
        # Пустую строку запчасти (ни id, ни номера, ни описания) не создаём.
        if _is_blank_part(raw):
            return None
        return _autofill_part(shop_db, shop["_id"], customer_id, raw)

    merge_ctx = MergeContext(**{"new_block": new_block, "new_part": new_part, **ctx})
    current = ev.work_rows_from_wo(existing_wo)
    return merge_labors(base, current, list(payload_labors or []), MECHANIC_SPEC, ctx=merge_ctx)


def mechanic_work_fingerprint(labors) -> list[tuple]:
    """То, что механик реально меняет в WO: описание работ, описание проблемы,
    запчасти (ключ + qty). Цены/часы/ставки/назначения — не его, в отпечаток
    не входят."""
    out: list[tuple] = []
    for block in labors or []:
        if not isinstance(block, dict):
            continue
        labor = block.get("labor") if isinstance(block.get("labor"), dict) else {}
        parts = []
        for p in block.get("parts") or []:
            if not isinstance(p, dict):
                continue
            parts.append((_stored_part_key(p), i32(p.get("qty")) or 0, str(p.get("description") or "").strip()))
        out.append((
            str(block.get("labor_id") or "").strip(),
            str(labor.get("description") or "").strip(),
            str(labor.get("issue_description") or "").strip(),
            tuple(sorted(parts)),
        ))
    return out


def mechanic_save_touched_work(existing_wo: dict, new_labors, data: dict, set_fields: dict, user_id, unit_mileage=None) -> bool:
    """
    Сохранение механика что-то изменило по сути — работы/запчасти, пробег
    или впервые нажатое «Done». Мобильное приложение шлёт автосейв и при
    простом открытии WO (с пробегом, подставленным из юнита): такой пустой
    запрос «сохранением работы» не считается — пробег считается изменённым,
    только если он отличается и от WO, и от текущего пробега юнита
    (unit_mileage — значение ДО этого сохранения).
    """
    if mechanic_work_fingerprint(existing_wo.get("labors")) != mechanic_work_fingerprint(new_labors):
        return True
    if "mileage" in set_fields:
        new_mileage = parse_mileage(set_fields["mileage"])
        known = (parse_mileage(existing_wo.get("mileage")), parse_mileage(unit_mileage))
        if new_mileage is not None and new_mileage not in known:
            return True
    state = str((data or {}).get("mechanic_state") or "").strip().lower()
    if state == "done":
        from app.blueprints.work_orders.services.mechanic_done import done_marks
        from app.utils.tenant import oid

        uid = oid(user_id)
        if uid and uid not in {oid(m.get("user_id")) for m in done_marks(existing_wo)}:
            return True
    return False


def mechanic_save_date_fields(existing_wo: dict, new_labors, data: dict, set_fields: dict, user_id, now: datetime, unit_mileage=None) -> dict:
    """
    Дата WO (она же дата инвойса) = день, когда механик последний раз
    реально что-то сохранил, а не день создания. Значение — полночь этого
    дня по времени магазина (как у даты, введённой в офисе), и пишется
    только если день изменился: сохранения в тот же день не трогают поле
    (нет шума в журнале и перестановок в списках). Пустой автосейв при
    открытии WO дату не двигает.
    """
    from app.utils.display_datetime import shop_local_date_to_utc

    if not mechanic_save_touched_work(existing_wo, new_labors, data, set_fields, user_id, unit_mileage=unit_mileage):
        return {}
    today_utc = shop_local_date_to_utc(now)
    current = existing_wo.get("work_order_date")
    if isinstance(current, datetime):
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        if current == today_utc:
            return {}
    return {"work_order_date": today_utc}


def refresh_time_derived_fields(shop_db, shop, work_order_id, mechanics_by_id=None):
    """
    Пересчёт полей WO, производных от тайм-логов (вызывается после остановки
    таймера, в т.ч. auto_switch):
      - assigned_mechanics — кто фактически работал, пропорционально времени;
      - часы работы — сумма завершённого времени всех механиков строки.
        Исключения: работы из пресета (часы фиксированы пресетом) и часы,
        введённые менеджером вручную (нет метки hours_source="tracked");
      - totals — пересчитываются с зафиксированной налоговой ставкой WO.
    Запись — CAS по labors_rev (+ status != paid в фильтре): сохранение,
    успевшее между чтением и записью, не откатывается — цикл перечитывает
    WO и считает заново (≤ MAX_CAS_ATTEMPTS). Возвращает True, если WO
    обновлён; при исчерпании попыток — warning в лог и False (эндпоинты
    таймеров из-за этого не падают).
    """
    from flask import current_app, has_app_context

    from app.blueprints.work_orders.services import edit_views as ev
    from app.blueprints.work_orders.services.common import oid

    wo_id = oid(work_order_id)
    if not wo_id:
        return False
    try:
        for _attempt in range(ev.MAX_CAS_ATTEMPTS):
            outcome = _refresh_time_derived_attempt(shop_db, shop, wo_id, mechanics_by_id)
            if outcome is not None:
                return outcome
    except Exception:
        # Таймер уже остановлен/сессия поправлена — эндпоинт не должен падать.
        if has_app_context():
            current_app.logger.exception("refresh_time_derived_fields failed (wo %s)", wo_id)
        else:
            _log.exception("refresh_time_derived_fields failed (wo %s)", wo_id)
        return False
    if has_app_context():
        current_app.logger.warning(
            "refresh_time_derived_fields: labors_rev kept changing (wo %s), refresh skipped", wo_id,
        )
    else:
        _log.warning("refresh_time_derived_fields: labors_rev kept changing (wo %s), refresh skipped", wo_id)
    return False


def _refresh_time_derived_attempt(shop_db, shop, wo_id, mechanics_by_id):
    """Одна попытка refresh_time_derived_fields: True/False — готово, None — CAS не прошёл."""
    from app.blueprints.work_orders.services import edit_views as ev
    from app.blueprints.work_orders.services import time_tracking
    from app.blueprints.work_orders.services.common import utcnow
    from app.blueprints.work_orders.services.mobile_editor import compute_labors_and_totals
    from app.blueprints.work_orders.services.totals import (
        _apply_sales_tax_to_totals,
        carry_discount,
        _get_shop_sales_tax_context,
        _is_customer_taxable,
        align_totals_with_labors,
        normalize_totals_payload,
    )

    wo = shop_db.work_orders.find_one(
        {"_id": wo_id, "shop_id": shop["_id"], "is_active": True}
    )
    if not wo:
        return False
    # Оплаченный WO — деньги зафиксированы платежом: сессия, остановленная
    # после оплаты, остаётся в логах (payroll/отчёты), но часы и totals
    # самого WO уже не переписывает.
    if (wo.get("status") or "").strip().lower() == "paid":
        return False

    assignments = time_tracking.time_based_assignments(shop_db, shop["_id"], wo_id)
    summary = time_tracking.summarize_wo_time(shop_db, shop["_id"], wo_id)
    if not assignments and not summary:
        return False

    totals_doc = wo.get("totals") if isinstance(wo.get("totals"), dict) else {}
    totals_blocks = totals_doc.get("labors") if isinstance(totals_doc.get("labors"), list) else []

    changed = False
    payload = []
    for i, block in enumerate(wo.get("labors") or []):
        if not isinstance(block, dict):
            continue
        block_totals = (
            totals_blocks[i]
            if i < len(totals_blocks) and isinstance(totals_blocks[i], dict)
            else {}
        )
        base = _stored_block_to_payload(block, block_totals)
        labor_id = base["labor_id"]

        assigned = assignments.get(labor_id)
        if assigned is not None:
            for a in assigned:
                m = (mechanics_by_id or {}).get(str(a["user_id"]))
                if m:
                    a["name"] = m.get("name") or a["name"]
                    a["role"] = m.get("role") or ""
            if assigned != base.get("assigned_mechanics"):
                base["assigned_mechanics"] = assigned
                changed = True

        seconds = int((summary.get(labor_id) or {}).get("completed_seconds") or 0)
        source = base.get("hours_source") or ""
        if seconds > 0 and source != "preset" and (not base.get("hours") or source == "tracked"):
            new_hours = str(round2(seconds / 3600.0))
            if new_hours != base.get("hours"):
                base["hours"] = new_hours
                # Сумма должна пересчитаться из новых часов, а не из
                # зафиксированной прежней labor base.
                base["labor_total"] = None
                base["hours_source"] = "tracked"
                changed = True

        payload.append(base)

    if not changed:
        return False

    labors, totals_raw = compute_labors_and_totals(shop_db, shop, payload)
    totals = align_totals_with_labors(normalize_totals_payload(totals_raw), labors)

    locked_tax_rate = totals_doc.get("sales_tax_rate")
    if locked_tax_rate is None:
        locked_tax_rate = _get_shop_sales_tax_context(shop, shop_db).get("rate") or 0
    is_taxable = totals_doc.get("is_taxable")
    if is_taxable is None:
        is_taxable = _is_customer_taxable(shop_db, wo.get("customer_id"))
    # Скидка WO переносится как есть (процентная пересчитается от новых сумм).
    totals = _apply_sales_tax_to_totals(carry_discount(totals, totals_doc), locked_tax_rate, bool(is_taxable))

    res = shop_db.work_orders.update_one(
        {
            "_id": wo_id, "shop_id": shop["_id"], "status": {"$ne": "paid"},
            **ev.rev_filter(ev.labors_rev(wo)),
        },
        ev.bump_rev({"$set": {"labors": labors, "totals": totals, "updated_at": utcnow()}}),
    )
    return True if res.matched_count else None


def reprice_wo_for_customer(shop_db, shop, wo: dict, customer_id) -> dict:
    """
    Переоценка WO под другого клиента (transfer): все «клиентские» деньги
    берутся заново от целевого клиента, а не остаются от исходного.

      - ставка каждой работы → дефолтная ставка нового клиента (ставка из
        пресета сохраняется — она задана пресетом, а не клиентом);
      - labor base пересчитывается из часов × новая ставка; ручной total
        менеджера (сумма без часов) не трогается;
      - цена каждой запчасти из каталога → по прайс-матрице нового клиента
        (cost, core, misc не меняются); ручные строки без part_id — как были;
      - налог — по флагу taxable нового клиента, ставка налога WO остаётся
        зафиксированной.

    Возвращает {"labors": ..., "totals": ...} для $set в документ WO.
    """
    from app.blueprints.work_orders.services.common import oid
    from app.blueprints.work_orders.services.mobile_editor import compute_labors_and_totals
    from app.blueprints.work_orders.services.totals import (
        _apply_sales_tax_to_totals,
        carry_discount,
        _get_shop_sales_tax_context,
        _is_customer_taxable,
        align_totals_with_labors,
        normalize_totals_payload,
    )

    shop_id = shop["_id"]
    default_rate_code = _default_rate_code(shop_db, shop_id, customer_id)
    totals_doc = wo.get("totals") if isinstance(wo.get("totals"), dict) else {}
    totals_blocks = totals_doc.get("labors") if isinstance(totals_doc.get("labors"), list) else []

    part_cache: dict = {}

    def _catalog_part(part_id_raw):
        pid = oid(part_id_raw)
        if not pid:
            return None
        if pid not in part_cache:
            part_cache[pid] = shop_db.parts.find_one(
                {"_id": pid, "shop_id": shop_id, "is_active": True}
            )
        return part_cache[pid]

    payload = []
    for i, block in enumerate(wo.get("labors") or []):
        if not isinstance(block, dict):
            continue
        block_totals = (
            totals_blocks[i]
            if i < len(totals_blocks) and isinstance(totals_blocks[i], dict)
            else {}
        )
        base = _stored_block_to_payload(block, block_totals)

        if base.get("hours_source") != "preset" or not base.get("rate_code"):
            base["rate_code"] = default_rate_code
        if f64(base.get("hours")):
            # Есть часы — сумма считается из них по новой ставке.
            base["labor_total"] = None

        for p in base["parts"]:
            part_doc = _catalog_part(p.get("part_id"))
            if part_doc is not None:
                p["price"] = suggest_part_price(shop_db, shop_id, customer_id, part_doc)

        payload.append(base)

    labors, totals_raw = compute_labors_and_totals(shop_db, shop, payload)
    totals = align_totals_with_labors(normalize_totals_payload(totals_raw), labors)

    locked_tax_rate = totals_doc.get("sales_tax_rate")
    if locked_tax_rate is None:
        locked_tax_rate = _get_shop_sales_tax_context(shop, shop_db).get("rate") or 0
    # Скидка остаётся на WO: transfer меняет клиента, а не договорённость о цене.
    totals = _apply_sales_tax_to_totals(
        carry_discount(totals, totals_doc), locked_tax_rate, _is_customer_taxable(shop_db, customer_id)
    )
    return {"labors": labors, "totals": totals}


def assign_crew_from_appointment(shop_db, shop, work_order_id, mechanic_ids, previous_mechanic_ids=None) -> bool:
    """
    Бригаду привязанной записи календаря поменяли (перетащили между
    дорожками / модалка) — назначения строк WO следуют за ней, пока работа
    не началась: WO open/in_progress без единого тайм-лога (идущий таймер
    — тоже работа). Назначения — вход в payroll, поэтому роут календаря
    зовёт функцию только у пользователя с правом work_orders.edit.
    Какие строки переписываются (previous_mechanic_ids — прежняя бригада записи):
      * без назначений — получают новую бригаду целиком;
      * назначенные на прежнюю бригаду (или её часть) — тоже целиком;
      * бригада строки шире прежней бригады записи (строка [m1, m2], запись
        [m1] перетащена к m3) — прежние участники заменяются новыми,
        остальные остаются: [m3, m2];
      * без пересечения с прежней бригадой (чужие ручные назначения) и
        строки с затреканными часами (hours_source "tracked") не трогаем.
    Доли — поровну (crew_assignments), неизвестные/неактивные механики
    отбрасываются. Возвращает True, если WO обновлён (updated_at сдвинут).
    """
    from app.blueprints.work_orders.services import edit_views as ev
    from app.blueprints.work_orders.services.appointment_prefill import crew_assignments
    from app.blueprints.work_orders.services.common import oid, utcnow

    wo_id = oid(work_order_id)
    ids = [str(m) for m in (mechanic_ids or []) if str(m or "").strip()]
    if not wo_id or not ids:
        return False
    wo = shop_db.work_orders.find_one(
        {"_id": wo_id, "shop_id": shop["_id"], "is_active": True},
        ev.with_rev({"labors": 1, "status": 1}),
    )
    if not wo or (wo.get("status") or "open").strip().lower() not in ("open", "in_progress"):
        return False
    # Любой тайм-лог — идущий или завершённый — значит, работа началась.
    if shop_db.wo_time_logs.find_one({"shop_id": shop["_id"], "work_order_id": wo_id}, {"_id": 1}):
        return False

    # Назначения для одного и того же состава считаем один раз: у
    # crew_assignments запрос к списку механиков магазина.
    assignments_cache: dict[tuple, list[dict]] = {}

    def _assignments_for(ordered_ids):
        key = tuple(ordered_ids)
        if key not in assignments_cache:
            assignments_cache[key] = crew_assignments(shop, [{"id": mid} for mid in key])
        return assignments_cache[key]

    if not _assignments_for(ids):
        return False
    previous = {str(m) for m in (previous_mechanic_ids or [])}
    now = utcnow()
    changed = False
    for idx, block in enumerate(wo.get("labors") or []):
        if not isinstance(block, dict):
            continue
        labor = block.get("labor") if isinstance(block.get("labor"), dict) else {}
        if str(labor.get("hours_source") or "").strip() == "tracked":
            continue
        current: list[str] = []
        for a in (labor.get("assigned_mechanics") or block.get("assigned_mechanics") or []):
            uid = str(a.get("user_id") or a.get("id") or "") if isinstance(a, dict) else ""
            if uid and uid not in current:
                current.append(uid)
        if current and not (set(current) & previous):
            continue  # чужие ручные назначения — эта запись их не планировала
        # Прежняя бригада записи уступает место новой, остальные участники
        # строки остаются (доли пересчитываются поровну).
        others = [uid for uid in current if uid not in previous and uid not in ids]
        assignments = _assignments_for(ids + others)
        if not assignments:
            continue
        assigned = [dict(a) for a in assignments]
        labor_id = str(block.get("labor_id") or "").strip()
        # Любая запись labors двигает labors_rev (сохранения клиентов — CAS по ней).
        if labor_id:
            res = shop_db.work_orders.update_one(
                {"_id": wo_id, "shop_id": shop["_id"], "labors.labor_id": labor_id},
                ev.bump_rev({"$set": {"labors.$[b].labor.assigned_mechanics": assigned, "updated_at": now}}),
                array_filters=[{"b.labor_id": labor_id}],
            )
        else:
            # Легаси-строка без labor_id — по позиции, только если массив с
            # момента чтения не менялся (иначе позиция могла указать на чужую строку).
            res = shop_db.work_orders.update_one(
                {"_id": wo_id, "shop_id": shop["_id"], **ev.rev_filter(ev.labors_rev(wo))},
                ev.bump_rev({"$set": {f"labors.{idx}.labor.assigned_mechanics": assigned, "updated_at": now}}),
            )
        if res.modified_count:
            wo["labors_rev"] = ev.labors_rev(wo) + 1
        changed = changed or res.modified_count > 0
    return changed
