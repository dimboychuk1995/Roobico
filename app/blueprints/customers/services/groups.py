"""
Группы клиентов (Fleet, Dealers, Internal…): справочник магазина и фильтр
списков «показать только / скрыть».

Данные:
- ``customer_groups`` (shop-база): ``shop_id``, ``tenant_id``, ``name``,
  ``name_key`` (имя без регистра и лишних пробелов — по нему уникальность).
- ``customers.group_id`` — одна группа на клиента; нет поля / ``None`` — без
  группы.

Фильтр списков приходит двумя GET-параметрами:
- ``groups`` — id групп через запятую, ``none`` — клиенты без группы;
- ``groups_mode`` — ``only`` (по умолчанию) или ``exclude``.

«Без группы» — это клиент, чей ``group_id`` не указывает ни на одну
существующую группу (в том числе пустой). Поэтому любое сочетание сводится к
одному условию ``group_id $in / $nin [...существующие id...]`` и считается по
индексу; список клиентов «без группы» (их обычно большинство) в запрос не
попадает.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from bson import ObjectId
from pymongo.errors import DuplicateKeyError

from app.utils.duplicates import creation_claim
from app.utils.tenant import oid

GROUP_NAME_MAX = 60

# Значение селекта формы клиента «создать новую группу» (имя — в new_group_name).
NEW_GROUP_VALUE = "__new__"
# Псевдо-группа фильтра: клиенты без группы.
NO_GROUP_VALUE = "none"

MODE_ONLY = "only"
MODE_EXCLUDE = "exclude"


def clean_group_name(raw) -> str:
    """Имя группы как его хранят: без лишних пробелов, не длиннее лимита."""
    return re.sub(r"\s+", " ", str(raw or "").strip())[:GROUP_NAME_MAX].strip()


def group_key(name) -> str:
    """Ключ уникальности: «Fleet», «fleet » и «FLEET» — одна группа."""
    return clean_group_name(name).casefold()


def _now():
    return datetime.now(timezone.utc)


# ── справочник ────────────────────────────────────────────────────────


def list_groups(shop_db, shop_id) -> list[dict]:
    """Группы магазина по алфавиту: ``[{"id": str, "name": str}]``."""
    if shop_db is None or not shop_id:
        return []
    out = [
        {"id": str(d["_id"]), "name": d.get("name") or ""}
        for d in shop_db.customer_groups.find({"shop_id": shop_id}, {"name": 1})
    ]
    out.sort(key=lambda g: (g["name"].casefold(), g["id"]))
    return out


def find_group(shop_db, shop_id, group_id):
    gid = group_id if isinstance(group_id, ObjectId) else oid(group_id)
    if shop_db is None or not shop_id or not gid:
        return None
    return shop_db.customer_groups.find_one({"_id": gid, "shop_id": shop_id})


def _find_by_key(shop_db, shop_id, key: str, exclude_id=None):
    query = {"shop_id": shop_id, "name_key": key}
    if exclude_id:
        query["_id"] = {"$ne": exclude_id}
    return shop_db.customer_groups.find_one(query)


def group_customer_counts(shop_db, shop_id) -> dict[str, int]:
    """Сколько клиентов (активных и нет) в каждой группе: ``{group_id: n}``."""
    if shop_db is None or not shop_id:
        return {}
    rows = shop_db.customers.aggregate([
        {"$match": {"shop_id": shop_id, "group_id": {"$ne": None}}},
        {"$group": {"_id": "$group_id", "n": {"$sum": 1}}},
    ])
    return {str(r["_id"]): int(r.get("n") or 0) for r in rows if r.get("_id")}


def get_or_create_group(shop_db, shop: dict, name, user_id=None):
    """
    Группа с таким именем (без учёта регистра) или новая. Возвращает
    ``(doc, created)``; ``(None, False)`` — имя пустое.

    Создание идёт под заявкой (``creation_claim``): два одновременных запроса
    с одним новым именем (двойной клик по Save) дают одну группу, второй
    получает уже созданную.
    """
    name = clean_group_name(name)
    if shop_db is None or not shop or not name:
        return None, False
    shop_id = shop["_id"]
    key = group_key(name)

    with creation_claim(shop_db, shop_id, "customer_group", key) as owned:
        existing = _find_by_key(shop_db, shop_id, key)
        if existing:
            return existing, False
        if not owned:
            # То же имя прямо сейчас создаёт соседний запрос — ждём его группу.
            for _ in range(15):
                time.sleep(0.1)
                existing = _find_by_key(shop_db, shop_id, key)
                if existing:
                    return existing, False

        now = _now()
        doc = {
            "shop_id": shop_id,
            "tenant_id": shop.get("tenant_id"),
            "name": name,
            "name_key": key,
            "created_at": now,
            "updated_at": now,
            "created_by": user_id,
            "updated_by": user_id,
        }
        try:
            shop_db.customer_groups.insert_one(doc)
        except DuplicateKeyError:
            existing = _find_by_key(shop_db, shop_id, key)
            if existing:
                return existing, False
            raise
        return doc, True


def rename_group(shop_db, shop_id, group_id, name, user_id=None):
    """Переименовать группу. Возвращает ``(doc, None)`` или ``(None, ошибка)``."""
    name = clean_group_name(name)
    if not name:
        return None, "Group name is required."
    group = find_group(shop_db, shop_id, group_id)
    if not group:
        return None, "Group not found."

    key = group_key(name)
    # Близнеца ищем только когда ключ меняется: правка регистра («fleet» →
    # «Fleet») — та же группа.
    if key != group.get("name_key"):
        twin = _find_by_key(shop_db, shop_id, key, exclude_id=group["_id"])
        if twin:
            return None, f'Group "{twin.get("name")}" already exists.'

    update = {"name": name, "name_key": key, "updated_at": _now(), "updated_by": user_id}
    try:
        shop_db.customer_groups.update_one({"_id": group["_id"], "shop_id": shop_id}, {"$set": update})
    except DuplicateKeyError:
        return None, f'Group "{name}" already exists.'
    group.update(update)
    return group, None


def delete_group(shop_db, shop_id, group_id):
    """
    Удалить группу: её клиенты остаются, но без группы. Возвращает
    ``(doc, сколько клиентов освобождено)``; ``(None, 0)`` — группы нет.

    Сначала снимаем группу с клиентов, потом удаляем саму группу: оборвись
    запрос посередине — останется группа с частью клиентов, а не клиенты со
    ссылкой в никуда.
    """
    group = find_group(shop_db, shop_id, group_id)
    if not group:
        return None, 0
    res = shop_db.customers.update_many(
        {"shop_id": shop_id, "group_id": group["_id"]},
        {"$set": {"group_id": None, "updated_at": _now()}},
    )
    shop_db.customer_groups.delete_one({"_id": group["_id"], "shop_id": shop_id})
    return group, int(res.modified_count or 0)


def resolve_group_from_form(shop_db, shop: dict, form, user_id=None):
    """
    Группа из формы клиента: ``group_id`` — id существующей, пусто — без
    группы, ``__new__`` — создать по ``new_group_name``.
    Возвращает ``(group_id | None, ошибка | None)``.
    """
    raw = str(form.get("group_id") or "").strip()
    if not raw:
        return None, None
    if raw == NEW_GROUP_VALUE:
        name = clean_group_name(form.get("new_group_name"))
        if not name:
            return None, "Enter a name for the new customer group."
        group, _created = get_or_create_group(shop_db, shop, name, user_id=user_id)
        return (group["_id"] if group else None), None
    group = find_group(shop_db, shop["_id"], raw)
    if not group:
        return None, "The selected customer group no longer exists. Pick another one."
    return group["_id"], None


def group_name(shop_db, shop_id, group_id) -> str:
    group = find_group(shop_db, shop_id, group_id) if group_id else None
    return (group or {}).get("name") or ""


# ── фильтр списков ────────────────────────────────────────────────────


@dataclass
class GroupFilter:
    """Разобранный фильтр ``groups`` / ``groups_mode`` (только существующие группы)."""

    mode: str = MODE_ONLY
    group_ids: list[str] = field(default_factory=list)
    include_none: bool = False

    @property
    def active(self) -> bool:
        return bool(self.group_ids or self.include_none)

    @property
    def param(self) -> str:
        """Значение GET-параметра ``groups`` — для ссылок пагинации."""
        tokens = list(self.group_ids)
        if self.include_none:
            tokens.append(NO_GROUP_VALUE)
        return ",".join(tokens)

    @property
    def mode_param(self) -> str:
        return self.mode if self.active else ""


def parse_group_filter(args, groups: list[dict]) -> GroupFilter:
    """Фильтр из query-параметров. Нет групп в магазине — фильтра нет вовсе;
    id несуществующих (удалённых) групп отбрасываются."""
    if not groups:
        return GroupFilter()
    tokens = {t.strip() for t in str(args.get("groups") or "").split(",") if t.strip()}
    mode = MODE_EXCLUDE if str(args.get("groups_mode") or "").strip().lower() == MODE_EXCLUDE else MODE_ONLY
    return GroupFilter(
        mode=mode,
        group_ids=[g["id"] for g in groups if g["id"] in tokens],
        include_none=NO_GROUP_VALUE in tokens,
    )


def _label(filt: GroupFilter, groups: list[dict]) -> str:
    """Подпись кнопки фильтра: что сейчас показано."""
    if not filt.active:
        return "Groups"
    names = [g["name"] for g in groups if g["id"] in set(filt.group_ids)]
    if filt.include_none:
        names.append("No group")
    shown = ", ".join(names[:2]) + (f" +{len(names) - 2}" if len(names) > 2 else "")
    return f"Groups: all but {shown}" if filt.mode == MODE_EXCLUDE else f"Groups: {shown}"


def filter_context(filt: GroupFilter, groups: list[dict]):
    """Контекст макроса ``group_filter_control``; ``None`` — групп нет и
    фильтр на странице не показывается."""
    if not groups:
        return None
    return {
        "groups": groups,
        "selected": set(filt.group_ids),
        "include_none": filt.include_none,
        "mode": filt.mode,
        "active": filt.active,
        "param": filt.param,
        "mode_param": filt.mode_param,
        "label": _label(filt, groups),
    }


def _group_id_condition(filt: GroupFilter, groups: list[dict]):
    """``("$in" | "$nin", [ObjectId групп])`` для ``customers.group_id``;
    ``None`` — фильтр не задан."""
    if not filt.active:
        return None
    chosen = [ObjectId(i) for i in filt.group_ids]
    rest = [ObjectId(g["id"]) for g in groups if g["id"] not in set(filt.group_ids)]
    if filt.mode == MODE_EXCLUDE:
        # Скрыть выбранные; вместе с «без группы» остаются только клиенты
        # остальных групп.
        return ("$in", rest) if filt.include_none else ("$nin", chosen)
    # Показать выбранные; вместе с «без группы» — все, кроме остальных групп.
    return ("$nin", rest) if filt.include_none else ("$in", chosen)


def customers_condition(filt: GroupFilter, groups: list[dict]):
    """Условие для коллекции ``customers`` или ``None``."""
    cond = _group_id_condition(filt, groups)
    if cond is None:
        return None
    op, ids = cond
    return {"group_id": {op: ids}}


def _customer_ids_condition(shop_db, shop_id, filt: GroupFilter, groups: list[dict]):
    """``("$in" | "$nin", [ObjectId клиентов])`` — тот же фильтр через id
    клиентов (для коллекций, где клиент — ссылка)."""
    cond = _group_id_condition(filt, groups)
    if cond is None:
        return None
    op, group_ids = cond
    customer_ids = []
    if group_ids:
        customer_ids = [
            c["_id"]
            for c in shop_db.customers.find(
                {"shop_id": shop_id, "group_id": {"$in": group_ids}}, {"_id": 1}
            )
        ]
    return op, customer_ids


def work_orders_condition(shop_db, shop_id, filt: GroupFilter, groups: list[dict]):
    """Условие для ``work_orders`` (по ``customer_id``) или ``None``."""
    cond = _customer_ids_condition(shop_db, shop_id, filt, groups)
    if cond is None:
        return None
    op, customer_ids = cond
    if op == "$nin" and not customer_ids:
        return None
    return {"customer_id": {op: customer_ids}}


def payments_condition(shop_db, shop_id, filt: GroupFilter, groups: list[dict]):
    """Условие для ``work_order_payments`` (по ``work_order_id``) или ``None``."""
    cond = _customer_ids_condition(shop_db, shop_id, filt, groups)
    if cond is None:
        return None
    op, customer_ids = cond
    if op == "$nin" and not customer_ids:
        return None
    work_order_ids = []
    if customer_ids:
        work_order_ids = [
            w["_id"]
            for w in shop_db.work_orders.find(
                {"shop_id": shop_id, "customer_id": {"$in": customer_ids}}, {"_id": 1}
            )
        ]
    if op == "$nin" and not work_order_ids:
        return None
    return {"work_order_id": {op: work_order_ids}}


def load_group_filter(shop_db, shop_id, args):
    """Всё, что нужно списковой странице: ``(filt, groups, контекст макроса)``."""
    groups = list_groups(shop_db, shop_id)
    filt = parse_group_filter(args, groups)
    return filt, groups, filter_context(filt, groups)
