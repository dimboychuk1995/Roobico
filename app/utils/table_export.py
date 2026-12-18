"""
Экспорт списка в CSV / Excel прямо со страницы, где этот список смотрят.

Файл отдаёт ТОТ ЖЕ роут, что рисует таблицу: с ``?export=csv|xlsx`` он
собирает строки как обычно — тот же поиск, фильтры, сортировка, — только без
пагинации, и вместо шаблона возвращает файл. Отдельного запроса у экспорта
нет, поэтому в файле всегда ровно то, что выдал поиск на экране, со всех
страниц.

Как подключить список:

    fmt = table_export.requested()            # None | "csv" | "xlsx"
    page, per_page = table_export.list_pagination(request.args, ...)
    ...                                       # обычная сборка строк списка
    if fmt:
        return table_export.send(fmt, "customers", COLUMNS, rows)

В шаблоне — кнопка ``export_menu`` из components/ui.html; скачивание без
ухода со страницы — public.js (``js-table-export``).

Право: ``import_export.export`` («Run data exports») поверх права самого
списка — кто может выгрузить всю базу в Import / Export, тот может выгрузить
и отфильтрованный список. Денежные колонки роут убирает сам, если страница
их этому пользователю не показывает.

Тяжёлые списки (work orders с labors) собирать порциями — ``collect_pages``.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime
from typing import Any, Callable, Iterable, NamedTuple

from flask import abort, jsonify, request, send_file

from app.utils.display_datetime import get_active_shop_today_iso, to_active_shop_datetime
from app.utils.pagination import get_pagination_params
from app.utils.permissions import has_permission

EXPORT_ARG = "export"
FORMATS = ("csv", "xlsx")
PERMISSION = "import_export.export"

# Потолок строк одного файла: Excel такое открывает мгновенно, а запрос не
# держит воркер долго. Больше — просим сузить поиск, а не режем молча.
MAX_ROWS = 20000
# Порция для списков с тяжёлыми документами (collect_pages).
CHUNK = 500

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

_DATE_FORMATS = ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y")
_DATE_LABEL = "%m/%d/%Y"
_DATETIME_LABEL = "%m/%d/%Y %I:%M %p"
# Управляющие символы, которые не может содержать XML листа Excel.
_ILLEGAL_XLSX_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
# Число или телефон: ведущие «+» / «-» у таких значений — не формула.
_NUMBER_LIKE = re.compile(r"^[+-]?[\d\s().,/-]+$")


class Column(NamedTuple):
    """Колонка файла: заголовок, откуда брать значение и его тип.

    value — ключ в строке-словаре или функция от строки. kind:
    text | int | number | money | date | datetime | bool.
    """

    header: str
    value: str | Callable[[dict], Any]
    kind: str = "text"


def col(header: str, value: str | Callable[[dict], Any], kind: str = "text") -> Column:
    return Column(header, value, kind)


# ── запрос экспорта ───────────────────────────────────────────────────


def _json_error(status: int, error: str, **extra):
    response = jsonify({"ok": False, "error": error, **extra})
    response.status_code = status
    return response


def requested(args=None) -> str | None:
    """
    Формат экспорта из ``?export=`` или None — обычный показ страницы.

    Неизвестный формат — 400, нет права на экспорт — 403 (оба JSON: кнопка
    скачивает файл fetch'ем и показывает текст ошибки сообщением).
    """
    args = request.args if args is None else args
    raw = (args.get(EXPORT_ARG) or "").strip().lower()
    if not raw:
        return None
    if raw not in FORMATS:
        abort(_json_error(400, "Export format must be csv or xlsx."))
    if not has_permission(PERMISSION):
        abort(_json_error(403, "forbidden", required=PERMISSION))
    return raw


def list_pagination(args, **kwargs) -> tuple[int, int]:
    """
    get_pagination_params списка; при экспорте — вся выборка одной
    «страницей» (на строку больше потолка, чтобы send заметил перебор).
    """
    if requested(args):
        return 1, MAX_ROWS + 1
    return get_pagination_params(args, **kwargs)


def collect_pages(fetch_page: Callable[[int, int], tuple[list, dict]], chunk: int = CHUNK) -> list:
    """
    Все строки списка порциями: fetch_page(page, per_page) -> (строки,
    пагинация). Для списков, где документы тяжёлые и превращаются в лёгкие
    строки, — в памяти одновременно только одна порция документов.
    Останавливается, как только строк стало больше потолка.
    """
    rows: list = []
    page = 1
    while True:
        items, pagination = fetch_page(page, chunk)
        rows.extend(items)
        if len(rows) > MAX_ROWS or not items or not (pagination or {}).get("has_next"):
            return rows
        page += 1


# ── значения ячеек ────────────────────────────────────────────────────


def _raw(row: dict, column: Column):
    if callable(column.value):
        return column.value(row)
    return row.get(column.value) if isinstance(row, dict) else None


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple, set)):
        return ", ".join(_text(v) for v in value if v not in (None, ""))
    return str(value)


def _to_date(value):
    """date из datetime (в таймзоне магазина), date или подписи списка."""
    if isinstance(value, datetime):
        local = to_active_shop_datetime(value)
        return (local or value).date()
    if isinstance(value, date):
        return value
    raw = str(value or "").strip()
    if not raw:
        return None
    if "T" in raw:
        # ISO-момент из API списка (UTC): дата — в таймзоне магазина, как на экране.
        moment = _to_datetime(raw)
        if moment:
            return moment.date()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(raw[:10] if fmt == "%Y-%m-%d" else raw, fmt).date()
        except ValueError:
            continue
    return None


def _to_datetime(value):
    """Наивный datetime в таймзоне магазина (Excel не хранит таймзоны)."""
    if isinstance(value, str) and value.strip():
        try:
            value = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    local = to_active_shop_datetime(value) or value
    return local.replace(tzinfo=None, microsecond=0)


def _cell(value, kind: str):
    """Значение ячейки нужного типа; пустое — ""; непонятное — текстом."""
    if value is None or value == "":
        return ""
    if kind == "bool":
        return "Yes" if value else "No"
    if kind == "int":
        try:
            return int(value)
        except (TypeError, ValueError):
            return _text(value)
    if kind in ("money", "number"):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return _text(value)
        return round(number, 2) if kind == "money" else number
    if kind == "date":
        return _to_date(value) or _text(value)
    if kind == "datetime":
        return _to_datetime(value) or _text(value)
    return _text(value)


def build_matrix(columns: Iterable[Column], rows: Iterable[dict]) -> list[list]:
    """Строки файла (без заголовка) с типизированными значениями."""
    columns = list(columns)
    return [[_cell(_raw(row, column), column.kind) for column in columns] for row in rows]


# ── CSV ───────────────────────────────────────────────────────────────


def _csv_text(text: str) -> str:
    """
    Текст, который Excel не примет за формулу: значение из базы (имя
    клиента, заметка, номер юнита из портала), начинающееся с = @ + -,
    при открытии CSV выполнилось бы как формула. Числа и телефоны не трогаем.
    """
    if not text:
        return text
    first = text[0]
    if first in "=@\t\r" or (first in "+-" and not _NUMBER_LIKE.match(text)):
        return "'" + text
    return text


def _csv_value(value, kind: str) -> str:
    if isinstance(value, datetime):
        return value.strftime(_DATETIME_LABEL)
    if isinstance(value, date):
        return value.strftime(_DATE_LABEL)
    if isinstance(value, float):
        if kind == "money":
            return f"{value:.2f}"
        return f"{value:.4f}".rstrip("0").rstrip(".")
    if isinstance(value, int):
        return str(value)
    return _csv_text(str(value))


def _csv_bytes(columns: list[Column], matrix: list[list]) -> io.BytesIO:
    text = io.StringIO()
    writer = csv.writer(text, lineterminator="\r\n")
    writer.writerow([c.header for c in columns])
    for line in matrix:
        writer.writerow([_csv_value(value, column.kind) for value, column in zip(line, columns)])
    # BOM — чтобы Excel открыл utf-8 без кракозябр.
    return io.BytesIO(("\ufeff" + text.getvalue()).encode("utf-8"))


# ── Excel ─────────────────────────────────────────────────────────────

_XLSX_NUMBER_FORMATS = {
    "money": "#,##0.00",
    "date": "mm/dd/yyyy",
    "datetime": "mm/dd/yyyy hh:mm AM/PM",
}


def _column_widths(columns: list[Column], matrix: list[list]) -> list[int]:
    widths = []
    for index, column in enumerate(columns):
        longest = len(column.header)
        for line in matrix[:300]:
            value = line[index]
            if isinstance(value, datetime):
                size = 19
            elif isinstance(value, date):
                size = 10
            elif isinstance(value, float):
                size = len(f"{value:,.2f}")
            else:
                size = len(str(value))
            longest = max(longest, size)
        widths.append(max(8, min(longest + 2, 60)))
    return widths


def _xlsx_bytes(columns: list[Column], matrix: list[list], sheet_title: str) -> io.BytesIO:
    import openpyxl
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    # write_only: строки уходят в файл по мере добавления, книга на 20 тыс.
    # строк не разворачивается в памяти целиком.
    workbook = openpyxl.Workbook(write_only=True)
    # В имени листа Excel запрещены [ ] : * ? / \ и оно не длиннее 31 символа.
    title = " ".join(re.sub(r"[\[\]:*?/\\]", " ", sheet_title or "").split())[:31] or "Export"
    sheet = workbook.create_sheet(title=title)
    # Ширины и закрепление шапки задаются до первой строки.
    for index, width in enumerate(_column_widths(columns, matrix), start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.freeze_panes = "A2"
    if columns:
        sheet.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{len(matrix) + 1}"

    bold = Font(bold=True)
    header = []
    for column in columns:
        cell = WriteOnlyCell(sheet, value=column.header)
        cell.font = bold
        header.append(cell)
    sheet.append(header)

    for line in matrix:
        cells = []
        for value, column in zip(line, columns):
            if value == "":
                cells.append(None)  # пустая ячейка, а не пустая строка
                continue
            if isinstance(value, str):
                cell = WriteOnlyCell(sheet, value=_ILLEGAL_XLSX_CHARS.sub("", value))
                # Текст из базы остаётся текстом: «=…» не становится формулой.
                cell.data_type = "s"
            else:
                cell = WriteOnlyCell(sheet, value=value)
                number_format = _XLSX_NUMBER_FORMATS.get(column.kind)
                if number_format:
                    cell.number_format = number_format
            cells.append(cell)
        sheet.append(cells)

    payload = io.BytesIO()
    workbook.save(payload)
    payload.seek(0)
    return payload


# ── ответ ─────────────────────────────────────────────────────────────


def send(fmt: str, name: str, columns: Iterable[Column], rows: Iterable[dict], sheet_title: str | None = None):
    """
    Файл списка: name — основа имени файла («work_orders» →
    work_orders_2026-12-18.xlsx, дата — сегодня в таймзоне магазина),
    sheet_title — имя листа Excel. Строк больше потолка — 400 с просьбой
    сузить поиск: обрезанный файл выглядел бы как полный.
    """
    columns = list(columns)
    rows = list(rows)
    if len(rows) > MAX_ROWS:
        return _json_error(
            400,
            f"This list has more than {MAX_ROWS:,} rows. Narrow the search or the dates and export again.",
        )

    matrix = build_matrix(columns, rows)
    filename = f"{name}_{get_active_shop_today_iso()}.{fmt}"
    if fmt == "csv":
        # charset Flask дописывает к text/* сам
        return send_file(_csv_bytes(columns, matrix), mimetype="text/csv",
                         as_attachment=True, download_name=filename)
    title = sheet_title or name.replace("_", " ").title()
    return send_file(_xlsx_bytes(columns, matrix, title), mimetype=XLSX_MIME,
                     as_attachment=True, download_name=filename)
