"""
AI-парсер инвойсов: номера партов берутся из текста самого PDF.

Раньше PDF уходил модели только картинкой страницы, и она переставляла цифры
в длинных номерах (8076265 → 3076625). Теперь:
- у «цифрового» PDF читается родной текстовый слой и кладётся в запрос;
- после ответа каждый номер сверяется с этим текстом, ненапечатанный
  заменяется напечатанным в той же строке;
- у скана и фото текста нет — им в запрос добавляются увеличенные полосы
  страницы;
- модель выбирается настройкой, недоступная ключу заменяется запасной.

Без сети и без базы: OpenAI подменён, PDF собираются здесь же через PyMuPDF.
"""
from __future__ import annotations

import base64
import json
import re
from types import SimpleNamespace

import pytest

fitz = pytest.importorskip("fitz")

from app.utils import invoice_parser as parser  # noqa: E402
from app.utils.pdf_text_layer import read_text_layer  # noqa: E402

# qty, part number, description, list, net, amount
LINES = [
    ("1", "21338451", "SENSOR", "250.11", "151.20", "151.20"),
    ("1", "8076265", "HOSE", "48.33", "29.21", "29.21"),
    ("2", "20721859", "BRACKET", "20.10", "12.15", "24.30"),
    ("1", "24286262", "CABLE", "150.00", "90.68", "90.68"),
    ("1", "RFPLTRSM7580P5R", "TF 75W-80 PAIL", "390.00", "235.74", "235.74"),
]
# Те же строки так, как их читала модель с картинки.
MISREAD = {
    "8076265": "3076625",
    "20721859": "20728159",
    "24286262": "24282662",
    "RFPLTRSM7580P5R": "RPFILTERSM7580P5R",
}
SIDE_NOTE = [
    "All returned goods", "subject to 20%", "handling, restock-", "ing charge, must be",
    "in original package.", "Electrical items &", "special order parts", "are non-returnable.",
    "Credit will not be", "issued without in-", "spection of items", "after 30 days or",
    "without this invoice.", "No returns on", "special orders.",
]


def _draw_invoice(page, lines=LINES, side_note=True):
    page.insert_text((40, 60), "NORTHSIDE TRUCK PARTS", fontsize=14)
    page.insert_text((40, 80), "INVOICE NUMBER 5550001CM    INVOICE DATE 17 DEC 26", fontsize=10)
    for x, text in ((40, "QTY"), (90, "PART NO."), (230, "DESCRIPTION"), (380, "LIST"), (440, "NET"), (500, "AMOUNT")):
        page.insert_text((x, 180), text, fontsize=9)
    y = 200
    for qty, number, description, list_price, net, amount in lines:
        # Каждая ячейка — отдельным вызовом, как у программ дилеров: в файле
        # это отдельные куски текста, а не готовая строка.
        for x, text in ((40, qty), (90, number), (230, description), (380, list_price), (440, net), (500, amount)):
            page.insert_text((x, y), text, fontsize=10)
        y += 20
    if side_note:
        # Колонка мелкого текста сбоку с другим шагом строк.
        for index, text in enumerate(SIDE_NOTE):
            page.insert_text((548, 196 + index * 7), text, fontsize=5)


def _digital_pdf(pages=(LINES,), side_note=True, logo=True) -> bytes:
    doc = fitz.open()
    for lines in pages:
        page = doc.new_page()
        _draw_invoice(page, lines, side_note)
        if logo:
            mark = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 120, 40))
            mark.clear_with(180)
            page.insert_image(fitz.Rect(460, 30, 580, 70), pixmap=mark)
    return doc.tobytes()


def _page_picture(dpi=100):
    source = fitz.open(stream=_digital_pdf(logo=False), filetype="pdf")
    return source[0].get_pixmap(dpi=dpi)


def _scanned_page(doc):
    """Лист-скан: картинка на всю страницу и невидимый текст поверх — так
    сканер кладёт свой OCR, причём с ошибками."""
    page = doc.new_page()
    page.insert_image(page.rect, pixmap=_page_picture())
    y = 200
    for number in MISREAD.values():
        page.insert_text((90, y), f"1 {number} PART 10.00 10.00 10.00", fontsize=10, render_mode=3)
        y += 20
    return page


def _scanned_pdf() -> bytes:
    doc = fitz.open()
    _scanned_page(doc)
    return doc.tobytes()


def _photo(width=1200, height=1600) -> bytes:
    page = fitz.open(stream=_digital_pdf(logo=False), filetype="pdf")[0]
    pix = page.get_pixmap(matrix=fitz.Matrix(width / page.rect.width, height / page.rect.height))
    return pix.tobytes("jpeg", jpg_quality=80)


def _row_with(layer, token):
    rows = [row for row in layer.rows if token in row]
    assert len(rows) == 1, f"{token} should be printed in exactly one row, got {rows}"
    return rows[0]


# ── текстовый слой ────────────────────────────────────────────────────────

def test_text_layer_gives_every_table_line_as_its_own_row():
    layer = read_text_layer(_digital_pdf())

    assert layer.usable
    assert (layer.pages_read, layer.text_pages) == (1, [1])
    numbers = {line[1] for line in LINES}
    for qty, number, description, list_price, net, amount in LINES:
        row = _row_with(layer, number)
        # Ячейки строки собраны вместе и по порядку колонок…
        cells = [qty, number, *description.split(), list_price, net, amount]
        positions = [row.index(cell) for cell in cells[1:]]
        assert positions == sorted(positions)
        assert row[0] == qty
        # …и колонка мелкого текста сбоку не сцепила строку с соседними.
        assert numbers & set(row) == {number}


def test_text_layer_text_keeps_the_columns_of_a_line():
    text = read_text_layer(_digital_pdf()).text

    assert text.startswith("--- page 1 ---\n")
    assert re.search(r"^2\s+20721859\s+BRACKET\s+20\.10\s+12\.15\s+24\.30", text, re.M)
    assert "INVOICE NUMBER 5550001CM" in text


def test_small_logo_does_not_turn_a_digital_page_into_a_scan():
    assert read_text_layer(_digital_pdf(logo=True)).text_pages == [1]


def test_scanned_page_is_not_trusted_even_with_ocr_text_on_it():
    layer = read_text_layer(_scanned_pdf())

    assert not layer.usable
    assert (layer.pages_read, layer.text_pages, layer.rows, layer.text) == (1, [], [], "")


def test_invisible_text_alone_is_not_a_text_layer():
    doc = fitz.open()
    page = doc.new_page()
    for index in range(6):
        page.insert_text((60, 100 + index * 20), f"1 3076625 PART {index} 10.00 10.00", fontsize=10, render_mode=3)

    assert not read_text_layer(doc.tobytes()).usable


def test_page_with_next_to_no_text_is_not_a_text_layer():
    blank = fitz.open()
    blank.new_page()
    stamp = fitz.open()
    stamp.new_page().insert_text((500, 760), "Page 1 of 1", fontsize=8)

    assert not read_text_layer(blank.tobytes()).usable
    assert not read_text_layer(stamp.tobytes()).usable


def test_text_layer_reads_only_the_first_max_pages():
    second = [("4", "99887766", "FILTER", "30.00", "18.00", "72.00")]
    pdf = _digital_pdf(pages=(LINES, second))

    whole = read_text_layer(pdf)
    first = read_text_layer(pdf, max_pages=1)

    assert whole.text_pages == [1, 2] and "--- page 2 ---" in whole.text
    assert any("99887766" in row for row in whole.rows)
    assert (first.pages_read, first.text_pages) == (1, [1])
    assert "99887766" not in first.text and not any("99887766" in row for row in first.rows)


def test_mixed_document_names_the_pages_that_have_text():
    doc = fitz.open()
    _draw_invoice(doc.new_page())
    _scanned_page(doc)

    layer = read_text_layer(doc.tobytes())

    assert (layer.pages_read, layer.text_pages) == (2, [1])
    assert not any("3076625" in row for row in layer.rows)  # OCR скана в слой не попал


# ── сверка номеров с текстом PDF ──────────────────────────────────────────

def _rows():
    return [[qty, number, *description.split(), list_price, net, amount]
            for qty, number, description, list_price, net, amount in LINES]


def _item(number, amount, qty=1):
    return {"part_number": number, "description": "X", "quantity": qty, "price": round(amount / qty, 2),
            "line_total": amount, "price_note": ""}


@pytest.mark.parametrize("a, b, expected", [
    ("20721859", "20721859", 0),
    ("20728159", "20721859", 1),      # две соседние цифры переставлены — одна правка
    ("3076625", "8076265", 2),
    ("RPFILTERSM7580P5R", "RFPLTRSM7580P5R", 3),
    ("", "ABC", 3),
])
def test_edit_distance_counts_a_swap_of_neighbours_as_one_edit(a, b, expected):
    assert parser._edit_distance(a, b) == expected
    assert parser._edit_distance(b, a) == expected


@pytest.mark.parametrize("token, expected", [
    ("29.21", 29.21), ("$53.86", 53.86), ("1,133.25", 1133.25), ("-12.50", -12.5), ("0.3400", 0.34),
    ("20", None), ("8076265", None), ("75W-80", None), ("", None),
])
def test_money_token_is_an_amount_only_with_cents(token, expected):
    assert parser._money_token(token) == expected


def test_misread_part_numbers_are_replaced_by_the_printed_ones():
    amounts = {line[1]: float(line[5]) for line in LINES}
    quantities = {line[1]: int(line[0]) for line in LINES}
    items = [_item("21338451", 151.20)] + [
        _item(wrong, amounts[right], quantities[right]) for right, wrong in MISREAD.items()
    ]

    result = parser.reconcile_part_numbers(items, _rows())

    assert [item["part_number"] for item in result] == ["21338451", *MISREAD]
    assert "part_number_note" not in result[0]
    assert all(item["part_number_note"] == "text_layer" for item in result[1:])


def test_number_printed_in_the_pdf_is_left_alone_whatever_its_spelling():
    rows = [["1", "DR", "8600310", "PUMP", "88.00", "88.00"], ["2", "F81Z-6B209-AB", "SEAL", "5.00", "10.00"]]
    items = [_item("DR 8600310", 88.00), _item("8600310", 88.00), _item("F81Z6B209AB", 10.00, 2)]

    result = parser.reconcile_part_numbers([dict(item) for item in items], rows)

    assert result == items


def test_misread_number_with_a_line_prefix_gets_the_prefix_back():
    rows = [["1", "DR", "8600310", "PUMP", "88.00", "88.00"]]

    result = parser.reconcile_part_numbers([_item("DR 8600301", 88.00)], rows)

    assert result[0]["part_number"] == "DR 8600310"
    assert result[0]["part_number_note"] == "text_layer"


def test_number_is_not_replaced_when_the_repair_is_not_certain():
    rows = [
        ["1", "20721859", "BRACKET", "24.30", "24.30"],
        ["1", "20721851", "BRACKET", "24.30", "24.30"],   # две строки с той же суммой и похожим номером
        ["1", "55512345", "CLAMP", "7.00", "7.00"],
        ["1", "8076265", "HOSE", "29.21", "29.21"],
    ]
    items = [
        _item("20721850", 24.30),   # одинаково близок к двум напечатанным
        _item("77700001", 7.00),    # в строке с этой суммой ничего похожего
        _item("3076625", 31.00),    # похожий номер есть, но сумма у строки другая
        _item("", 29.21),           # пустой номер не трогаем
    ]

    result = parser.reconcile_part_numbers([dict(item) for item in items], rows)

    assert result == items


def test_printed_number_already_used_by_another_line_is_not_given_twice():
    rows = [["1", "20721859", "BRACKET", "24.30", "24.30"]]
    items = [_item("20721859", 24.30), _item("20728159", 24.30)]

    result = parser.reconcile_part_numbers([dict(item) for item in items], rows)

    assert result == items


def test_number_wrapped_onto_a_second_printed_line_is_not_cut_back():
    # Номер напечатан в две строки: «ABC12345-» и ниже «XY». Модель склеила его
    # верно; первая половина — не «правильный номер».
    rows = [["2", "ABC12345-", "GASKET", "KIT", "6.00", "12.00"], ["XY", "WITH", "SEALS"]]
    items = [_item("ABC12345-XY", 12.00, 2)]

    result = parser.reconcile_part_numbers([dict(item) for item in items], rows)

    assert result == items


def test_without_a_text_layer_nothing_is_checked():
    items = [_item("3076625", 29.21)]

    assert parser.reconcile_part_numbers([dict(item) for item in items], []) == items
    assert parser.reconcile_part_numbers([], _rows()) == []


# ── parse_invoice: что уходит модели и что возвращается ──────────────────

class FakeOpenAI:
    """Вместо клиента OpenAI: запоминает запросы и отвечает заготовкой."""

    def __init__(self, answer, errors=()):
        self.answer = answer
        self.errors = list(errors)
        self.calls: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        if self.errors:
            raise self.errors.pop(0)
        message = SimpleNamespace(content=json.dumps(self.answer))
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    def content(self, call=-1):
        return self.calls[call]["messages"][1]["content"]

    def texts(self, call=-1):
        return [part["text"] for part in self.content(call) if part["type"] == "text"]

    def images(self, call=-1):
        out = []
        for part in self.content(call):
            if part["type"] == "image_url":
                header, b64 = part["image_url"]["url"].split(",", 1)
                assert part["image_url"]["detail"] == "high"
                out.append((header[len("data:"):-len(";base64")], base64.standard_b64decode(b64)))
        return out


def _answer(numbers=None):
    numbers = numbers or {}
    return {
        "vendor_name": "Northside Truck Parts", "invoice_number": "5550001CM", "invoice_date": "12/17/2026",
        "document_kind": "invoice", "total": 531.13,
        "items": [
            {"part_number": numbers.get(number, number), "description": description, "quantity": int(qty),
             "price": float(net), "line_total": float(amount)}
            for qty, number, description, _list, net, amount in LINES
        ],
    }


@pytest.fixture
def fake_ai(monkeypatch):
    monkeypatch.delenv("INVOICE_PARSER_MODEL", raising=False)
    monkeypatch.delenv("INVOICE_PARSER_REASONING_EFFORT", raising=False)

    def install(answer=None, errors=()):
        fake = FakeOpenAI(_answer() if answer is None else answer, errors)
        monkeypatch.setattr(parser, "_get_openai_client", lambda: fake)
        return fake

    return install


def test_digital_pdf_goes_to_the_model_with_its_own_text(fake_ai):
    fake = fake_ai()

    result = parser.parse_invoice(_digital_pdf(), "application/pdf")

    texts = fake.texts()
    assert len(texts) == 1 and texts[0].startswith(parser.TEXT_LAYER_INTRO + "--- page 1 ---\n")
    for line in LINES:
        assert line[1] in texts[0]
    # Страница — одной картинкой, без увеличенных полос: текст и так точный.
    images = fake.images()
    assert [mime for mime, _ in images] == ["image/png"]
    assert parser.ZOOM_NOTE not in texts[0]
    assert [item["part_number"] for item in result["items"]] == [line[1] for line in LINES]
    assert (result["invoice_number"], result["document_kind"], result["total"]) == ("5550001CM", "invoice", 531.13)


def test_digital_pdf_part_numbers_misread_by_the_model_come_back_as_printed(fake_ai):
    fake_ai(_answer(MISREAD))

    result = parser.parse_invoice(_digital_pdf(), "application/pdf")

    items = result["items"]
    assert [item["part_number"] for item in items] == [line[1] for line in LINES]
    assert "part_number_note" not in items[0]
    assert [item.get("part_number_note") for item in items[1:]] == ["text_layer"] * 4
    # Цены и количества сверка номеров не трогает.
    assert [(item["quantity"], item["price"], item["line_total"]) for item in items] == [
        (int(qty), float(net), float(amount)) for qty, _n, _d, _l, net, amount in LINES
    ]


def test_scanned_pdf_goes_as_the_page_and_zoomed_strips_without_a_text_layer(fake_ai):
    fake = fake_ai(_answer(MISREAD))

    result = parser.parse_invoice(_scanned_pdf(), "application/pdf")

    texts = fake.texts()
    assert texts[0] == "Extract all data from this vendor invoice.\n\n" + parser.ZOOM_NOTE
    assert texts[1:] == ["Page 1 — the whole page:", "Page 1 — zoomed strip 1 of 2:", "Page 1 — zoomed strip 2 of 2:"]
    kinds = [part["type"] for part in fake.content()]
    assert kinds == ["text", "text", "image_url", "text", "image_url", "text", "image_url"]
    whole, top, bottom = fake.images()
    assert whole[0] == "image/png"
    sizes = []
    for mime, raw in (top, bottom):
        assert mime == "image/jpeg"
        pix = fitz.Pixmap(raw)
        sizes.append((pix.width, pix.height))
    # Полосы — крупнее целой страницы и в пределах того, что принимает API.
    whole_width = fitz.Pixmap(whole[1]).width
    assert sizes[0][0] == sizes[1][0] and abs(sizes[0][1] - sizes[1][1]) <= 2
    assert whole_width < sizes[0][0] <= parser.ZOOM_LONG_SIDE and sizes[0][1] < sizes[0][0]
    assert top[1] != bottom[1]
    # Сверять не с чем: что прочитала модель, то и вернулось.
    assert [item["part_number"] for item in result["items"]] == [MISREAD.get(line[1], line[1]) for line in LINES]
    assert not any("part_number_note" in item for item in result["items"])


def test_mixed_pdf_zooms_only_the_scanned_page(fake_ai):
    doc = fitz.open()
    _draw_invoice(doc.new_page())
    _scanned_page(doc)
    fake = fake_ai()

    parser.parse_invoice(doc.tobytes(), "application/pdf")

    texts = fake.texts()
    assert texts[0].startswith(parser.TEXT_LAYER_INTRO) and texts[0].endswith("\n\n" + parser.ZOOM_NOTE)
    assert "--- page 2 ---" not in texts[0]
    assert texts[1:] == [
        "Page 1 — the whole page:",
        "Page 2 — the whole page:", "Page 2 — zoomed strip 1 of 2:", "Page 2 — zoomed strip 2 of 2:",
    ]
    assert len(fake.images()) == 4


def test_pdf_pages_past_max_pages_are_not_sent(fake_ai):
    second = [("4", "99887766", "FILTER", "30.00", "18.00", "72.00")]
    fake = fake_ai()

    parser.parse_invoice(_digital_pdf(pages=(LINES, second)), "application/pdf", max_pages=1)

    assert len(fake.images()) == 1
    assert "99887766" not in fake.texts()[0]


def test_photo_goes_whole_and_as_zoomed_strips(fake_ai):
    photo = _photo(1200, 1600)
    fake = fake_ai()

    parser.parse_invoice(photo, "image/jpeg")

    assert fake.texts() == [
        "Extract all data from this vendor invoice.\n\n" + parser.ZOOM_NOTE,
        "Page 1 — the whole page:", "Page 1 — zoomed strip 1 of 2:", "Page 1 — zoomed strip 2 of 2:",
    ]
    whole, top, bottom = fake.images()
    assert whole == ("image/jpeg", photo)   # сам файл — как пришёл
    for _mime, raw in (top, bottom):
        pix = fitz.Pixmap(raw)
        # Полоса — кусок фото в его собственном размере, не растянутый.
        assert abs(pix.width - 1200) <= 2 and abs(pix.height - 1600 * (0.5 + parser.ZOOM_OVERLAP)) <= 3


@pytest.mark.parametrize("make, content_type", [
    (lambda: _photo(600, 800), "image/jpeg"),        # и так доходит до модели целиком
    (lambda: b"RIFF....WEBPVP8 ", "image/webp"),     # формат, который здесь не режется
    (lambda: b"not a picture at all", "image/jpeg"),  # битый файл: полосы не получились
])
def test_image_that_cannot_or_need_not_be_zoomed_goes_as_before(fake_ai, make, content_type):
    raw = make()
    fake = fake_ai()

    parser.parse_invoice(raw, content_type)

    assert fake.texts() == ["Extract all data from this vendor invoice:"]
    assert fake.images() == [(content_type, raw)]


# ── модель ────────────────────────────────────────────────────────────────

def _model_missing(model):
    import httpx
    from openai import NotFoundError

    request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    return NotFoundError(f"The model `{model}` does not exist", response=httpx.Response(404, request=request), body=None)


def test_default_model_is_asked_the_way_a_reasoning_model_takes(fake_ai):
    fake = fake_ai()

    parser.parse_invoice(_photo(600, 800), "image/jpeg")

    call = fake.calls[0]
    assert call["model"] == parser.DEFAULT_MODEL == "gpt-6-luna"
    assert call["max_completion_tokens"] == parser.REASONING_MAX_TOKENS
    assert call["reasoning_effort"] == "none"
    assert "temperature" not in call and "max_tokens" not in call
    assert call["response_format"] == {"type": "json_object"}
    assert call["messages"][0] == {"role": "system", "content": parser.SYSTEM_PROMPT}


def test_model_and_effort_are_switched_by_env(fake_ai, monkeypatch):
    fake = fake_ai()

    monkeypatch.setenv("INVOICE_PARSER_MODEL", "gpt-4o")
    parser.parse_invoice(_photo(600, 800), "image/jpeg")
    monkeypatch.setenv("INVOICE_PARSER_MODEL", "gpt-6.1-terra")
    monkeypatch.setenv("INVOICE_PARSER_REASONING_EFFORT", "")
    parser.parse_invoice(_photo(600, 800), "image/jpeg")
    monkeypatch.setenv("INVOICE_PARSER_REASONING_EFFORT", "low")
    parser.parse_invoice(_photo(600, 800), "image/jpeg")

    legacy, bare, low = fake.calls
    assert (legacy["model"], legacy["max_tokens"], legacy["temperature"]) == ("gpt-4o", parser.LEGACY_MAX_TOKENS, 0)
    assert "max_completion_tokens" not in legacy and "reasoning_effort" not in legacy
    assert bare["model"] == "gpt-6.1-terra" and "reasoning_effort" not in bare and "temperature" not in bare
    assert low["reasoning_effort"] == "low"


def test_model_the_key_cannot_use_is_replaced_by_the_fallback(fake_ai):
    fake = fake_ai(errors=[_model_missing("gpt-6-luna")])

    result = parser.parse_invoice(_digital_pdf(), "application/pdf")

    assert [call["model"] for call in fake.calls] == [parser.DEFAULT_MODEL, parser.FALLBACK_MODEL]
    assert fake.calls[1]["max_tokens"] == parser.LEGACY_MAX_TOKENS
    assert fake.calls[1]["messages"] == fake.calls[0]["messages"]
    assert len(result["items"]) == len(LINES)


def test_missing_fallback_model_is_an_error_not_a_loop(fake_ai, monkeypatch):
    from openai import NotFoundError

    monkeypatch.setenv("INVOICE_PARSER_MODEL", parser.FALLBACK_MODEL)
    fake = fake_ai(errors=[_model_missing(parser.FALLBACK_MODEL)])

    with pytest.raises(NotFoundError):
        parser.parse_invoice(_photo(600, 800), "image/jpeg")
    assert len(fake.calls) == 1


# ── письмо → заказ: след сверки остаётся на строке ───────────────────────

def test_email_extraction_keeps_the_part_number_note():
    from app.blueprints.parts.services import email_orders_ai

    extraction = email_orders_ai._normalize_extraction({
        "document_kind": "invoice",
        "items": [
            {"part_number": "8076265", "description": "HOSE", "quantity": 1, "price": 29.21, "line_total": 29.21,
             "part_number_note": "text_layer"},
            {"part_number": "21338451", "description": "SENSOR", "quantity": 1, "price": 151.2, "line_total": 151.2},
        ],
    })

    assert extraction["items"][0]["part_number_note"] == "text_layer"
    assert "part_number_note" not in extraction["items"][1]
