"""
Поиск клиентского портала: одна строка поиска на все вкладки.

Правило одно для всех вкладок: запрос делится на слова, и строка подходит,
когда КАЖДОЕ слово встречается хотя бы в одном её поле — без учёта регистра
и, для номеров, без учёта знаков («t1» находит «T-1», «1fuj» — VIN).
Ищем только по тому, что клиент и так видит в портале.

- Юниты, платежи, авторизации — списки одного клиента небольшие, фильтруются
  в Python по уже собранным строкам (``text_matches``).
- Work orders — запросом в Mongo (``work_orders_filter``): у флита их тысячи,
  а страница показывает 30. Слово ищется в номере WO, статусе, дате
  (мм/дд/гггг), описаниях работ, номерах и названиях запчастей, сумме и в
  юнитах клиента (unit #, VIN, год, марка, модель, тип).
"""
from __future__ import annotations

import re

from app.utils.parts_search import compact_search_text

MAX_QUERY_LEN = 80
MAX_TOKENS = 6

UNIT_SEARCH_FIELDS = ("unit_number", "vin", "year", "make", "model", "type")

_AMOUNT_RE = re.compile(r"^\$?\d{1,3}(?:,?\d{3})*(?:\.\d{1,2})?$")
_DATE_RE = re.compile(r"^(\d{1,2})/(\d{1,2})(?:/(\d{2}|\d{4}))?$")


def clean_query(raw) -> str:
    """Запрос как его вернут в шаблон: без лишних пробелов, не длиннее лимита."""
    return re.sub(r"\s+", " ", str(raw or "").strip())[:MAX_QUERY_LEN].strip()


def query_tokens(raw) -> list[str]:
    """Слова запроса в нижнем регистре, без повторов (не больше MAX_TOKENS)."""
    seen: list[str] = []
    for token in clean_query(raw).casefold().split(" "):
        if token and token not in seen:
            seen.append(token)
    return seen[:MAX_TOKENS]


def text_matches(tokens: list[str], *values, loose=()) -> bool:
    """Каждое слово есть хотя бы в одном из значений.

    ``values`` сравниваются как текст. ``loose`` — номера и коды (unit #,
    VIN): для них слово подходит и без знаков — «t1» находит «T-1». Суммы и
    даты в loose не кладём: «40.00» без точки совпало бы с «$400.00».

    Сравнение по отдельным значениям, а не по склейке: иначе «T-1» и «2020»
    рядом давали бы ложное совпадение на «12020».
    """
    if not tokens:
        return True
    loose_plain = [str(v).casefold() for v in loose if v not in (None, "")]
    plain = [str(v).casefold() for v in values if v not in (None, "")] + loose_plain
    compact = [compact_search_text(v) for v in loose_plain]
    for token in tokens:
        if any(token in value for value in plain):
            continue
        squeezed = compact_search_text(token)
        if squeezed and any(squeezed in value for value in compact):
            continue
        return False
    return True


def unit_matches(unit: dict, tokens: list[str]) -> bool:
    """Юнит (документ или строка портала) подходит под запрос."""
    return text_matches(
        tokens,
        unit.get("year"), unit.get("make"), unit.get("model"), unit.get("type"),
        loose=(unit.get("unit_number"), unit.get("vin")),
    )


def filter_units(units: list[dict], tokens: list[str]) -> list[dict]:
    if not tokens:
        return units
    return [u for u in units if unit_matches(u, tokens)]


def _amount(token: str):
    """Сумма из слова вида «528.35», «$528.35», «1,200.50»; иначе None.

    Целые числа без «$» суммой не считаем — это номер WO или юнита.
    """
    if not _AMOUNT_RE.match(token) or not ("." in token or token.startswith("$")):
        return None
    try:
        return float(token.lstrip("$").replace(",", ""))
    except ValueError:
        return None


def _date_fragment(token: str):
    """«1/5», «01/05/26», «1/5/2026» → кусок даты в виде портала (мм/дд/гггг)."""
    match = _DATE_RE.match(token)
    if not match:
        return None
    month, day, year = match.groups()
    out = f"{int(month):02d}/{int(day):02d}"
    if year:
        out += "/" + (year if len(year) == 4 else "20" + year)
    return out


# Дата WO так, как её показывает портал (_format_date: work_order_date, иначе
# created_at). Проверка типа обязательна: $dateToString на не-дате роняет
# весь запрос.
_WO_DATE_LABEL = {
    "$let": {
        "vars": {"d": {"$ifNull": ["$work_order_date", "$created_at"]}},
        "in": {
            "$cond": [
                {"$eq": [{"$type": "$$d"}, "date"]},
                {"$dateToString": {"format": "%m/%d/%Y", "date": "$$d"}},
                "",
            ]
        },
    }
}


def _token_clauses(token: str, unit_docs: list[dict]) -> list[dict]:
    # re.escape обязателен: слово приходит от посетителя портала.
    pattern = re.escape(token)
    regex = {"$regex": pattern, "$options": "i"}
    clauses: list[dict] = [
        {"labors.labor.description": regex},
        {"labors.parts.part_number": regex},
        {"labors.parts.description": regex},
        {"status": regex},
    ]

    digits = token.lstrip("#")
    if digits.isdigit():
        clauses.append({"$expr": {"$regexMatch": {
            "input": {"$toString": {"$ifNull": ["$wo_number", ""]}},
            "regex": re.escape(digits),
        }}})

    unit_ids = [u["_id"] for u in unit_docs if unit_matches(u, [token])]
    if unit_ids:
        clauses.append({"unit_id": {"$in": unit_ids}})

    amount = _amount(token)
    if amount is not None:
        clauses.append({"totals.grand_total": {"$gte": amount - 0.005, "$lte": amount + 0.005}})

    date_fragment = _date_fragment(token)
    if date_fragment:
        clauses.append({"$expr": {"$regexMatch": {
            "input": _WO_DATE_LABEL, "regex": re.escape(date_fragment),
        }}})
    return clauses


def work_orders_filter(tokens: list[str], unit_docs: list[dict]) -> dict:
    """Условие Mongo для work orders клиента; ``{}`` — запрос пустой.

    ``unit_docs`` — юниты ЭТОГО клиента (включая неактивные: история по ним
    в портале остаётся), по ним слово превращается в ``unit_id $in``.
    """
    if not tokens:
        return {}
    return {"$and": [{"$or": _token_clauses(token, unit_docs)} for token in tokens]}
