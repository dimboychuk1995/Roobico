"""
Текстовый слой PDF — точные символы, которые программа продавца записала в
файл (номера партов, цены, номер документа), построчно.

Зачем: AI-парсер инвойсов читал PDF только как картинку страницы, а модель
на картинке переставляет цифры в длинных номерах (8076265 → 3076625). В
«цифровом» PDF те же номера лежат текстом — их и надо брать, а картинка
остаётся для понимания вёрстки (где какая колонка).

Слой берётся только там, где он родной:
- страница-скан (одна картинка почти на весь лист) пропускается, даже если
  сканер добавил свой OCR-текст — он сам с ошибками;
- невидимый текст (так OCR кладёт слой поверх скана) тоже не считается.
У таких страниц строк нет, и парсер работает по картинке, как раньше.
"""
from __future__ import annotations

import logging
import statistics
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

# Меньше символов на странице — это не текст документа (штамп, номер страницы).
MIN_PAGE_CHARS = 40
# Картинка, закрывающая такую долю листа, — скан.
SCAN_IMAGE_COVERAGE = 0.85
# Доля невидимых символов, после которой слой считается OCR-слоем сканера.
INVISIBLE_TEXT_SHARE = 0.5
# Строки PDF с общей базовой линией (ячейки одной строки таблицы) склеиваются
# в одну, когда пересекаются по высоте хотя бы на столько от меньшей из них.
ROW_OVERLAP = 0.6
# Сколько текста уходит в запрос модели.
MAX_PROMPT_CHARS = 24_000


@dataclass
class PdfTextLayer:
    """rows — слова каждой печатной строки слева направо (все прочитанные
    страницы подряд); text — те же строки для запроса модели, с отступами
    колонок; pages_read — сколько страниц просмотрено; text_pages — номера
    страниц (с 1), у которых слой родной: остальные парсер читает по
    картинке."""

    rows: list[list[str]] = field(default_factory=list)
    text: str = ""
    pages_read: int = 0
    text_pages: list[int] = field(default_factory=list)

    @property
    def usable(self) -> bool:
        return bool(self.rows)


def _page_text_is_native(page, fitz) -> bool:
    """Текст страницы записан программой, а не распознан со скана."""
    page_area = abs(page.rect) or 1.0
    for info in page.get_image_info():
        box = fitz.Rect(info["bbox"]) & page.rect
        if abs(box) / page_area >= SCAN_IMAGE_COVERAGE:
            return False
    total = invisible = 0
    for span in page.get_texttrace():
        chars = len(span.get("chars") or ())
        total += chars
        if span.get("type") == 3:  # ни заливки, ни обводки — невидимый текст
            invisible += chars
    return not total or invisible / total <= INVISIBLE_TEXT_SHARE


def _page_rows(page) -> list[list[tuple[float, float, str]]]:
    """Печатные строки страницы сверху вниз: [(x0, x1, слово), ...] слева
    направо. Строки PDF, стоящие на одной базовой линии (ячейки таблицы,
    записанные отдельными блоками), объединяются. Сравнение идёт с первой
    строкой ряда, а не с растущим рядом — иначе колонка мелкого текста сбоку
    (с другим шагом строк) сцепила бы соседние строки таблицы в одну."""
    lines: dict[tuple[int, int], dict] = {}
    for x0, y0, x1, y1, text, block, line, _word in page.get_text("words"):
        text = str(text or "").strip()
        if not text:
            continue
        entry = lines.setdefault((block, line), {"y0": y0, "y1": y1, "words": []})
        entry["y0"] = min(entry["y0"], y0)
        entry["y1"] = max(entry["y1"], y1)
        entry["words"].append((x0, x1, text))

    ordered = sorted(lines.values(), key=lambda ln: (ln["y0"], min(w[0] for w in ln["words"])))
    rows: list[dict] = []
    for line in ordered:
        height = line["y1"] - line["y0"]
        target = None
        for row in reversed(rows[-8:]):  # общую базовую линию делят только соседние
            overlap = min(row["y1"], line["y1"]) - max(row["y0"], line["y0"])
            smaller = min(row["y1"] - row["y0"], height)
            if smaller > 0 and overlap / smaller >= ROW_OVERLAP:
                target = row
                break
        if target is None:
            rows.append({"y0": line["y0"], "y1": line["y1"], "words": list(line["words"])})
        else:
            target["words"].extend(line["words"])
    return [sorted(row["words"]) for row in rows]


def _row_text(words: list[tuple[float, float, str]]) -> str:
    """Строка для модели: промежутки между словами — пробелами по ширине
    символа, чтобы колонки таблицы остались колонками."""
    widths = [(x1 - x0) / len(text) for x0, x1, text in words if text and x1 > x0]
    char_width = statistics.median(widths) if widths else 0.0
    out = words[0][2]
    for (_, prev_x1, _), (x0, _, text) in zip(words, words[1:]):
        spaces = int(round((x0 - prev_x1) / char_width)) if char_width > 0 else 1
        out += " " * max(1, min(spaces, 12)) + text
    return out


def read_text_layer(pdf_bytes: bytes, max_pages: int | None = None) -> PdfTextLayer:
    """Родной текстовый слой первых max_pages страниц PDF. Пустой результат
    (usable == False) — у файла нет своего текста: скан, фото, PyMuPDF не
    установлен. Нечитаемый PDF — исключение, как у рендера страниц."""
    try:
        import fitz  # PyMuPDF
    except ImportError:
        return PdfTextLayer()

    layer = PdfTextLayer()
    chunks: list[str] = []
    used = 0
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        for index, page in enumerate(doc):
            if max_pages is not None and index >= max_pages:
                break
            layer.pages_read += 1
            if not _page_text_is_native(page, fitz):
                continue
            rows = _page_rows(page)
            if sum(len(text) for row in rows for _, _, text in row) < MIN_PAGE_CHARS:
                continue
            layer.text_pages.append(index + 1)
            layer.rows.extend([text for _, _, text in row] for row in rows)
            page_text = "\n".join(_row_text(row) for row in rows)
            if used < MAX_PROMPT_CHARS:
                piece = f"--- page {index + 1} ---\n{page_text}"[: MAX_PROMPT_CHARS - used]
                chunks.append(piece)
                used += len(piece)
    finally:
        doc.close()
    layer.text = "\n".join(chunks)
    return layer
