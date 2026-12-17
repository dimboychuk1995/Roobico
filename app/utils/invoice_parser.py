"""
AI-powered vendor invoice parser (OpenAI vision model — ``DEFAULT_MODEL``).

Accepts PDF or image files, extracts vendor info and line items.

A PDF is sent to the model as page images AND as its own text layer
(``pdf_text_layer.read_text_layer``): on an image the model swaps digits in
long part numbers, while a digital PDF stores them as exact text. After the
answer every part number is checked against that text and a number that is
not printed anywhere is replaced by the one printed in the same line
(``reconcile_part_numbers``). Scans and photos have no text layer: they are
read from the image, sent as the whole page plus zoomed strips of it
(``_zoomed_strips``) — a whole page is too small for the model to tell the
digits of a long number apart.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
from typing import Any

from app.utils.pdf_text_layer import read_text_layer
from app.utils.urls import normalize_website

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are an expert at reading parts documents (invoices, order confirmations, packing slips)
for a heavy-duty truck and fleet repair shop. The shop is the BUYER. Extract the data below as JSON.

Return ONLY valid JSON (no markdown, no explanation) with this exact structure:
{
  "vendor_name": "string — the SELLER's trade name as printed in the header/logo (e.g. 'Hawk Ford of St. Charles', 'FleetPride')",
  "vendor_address": "string — the seller's own street address (city, state, zip)",
  "vendor_phone": "string — the seller's phone",
  "vendor_email": "string — the seller's email",
  "vendor_website": "string — the seller's website if printed",
  "vendor_contact_first_name": "string — seller-side contact person first name (Salesperson / Invoiced By / Counterman / Rep)",
  "vendor_contact_last_name": "string — seller-side contact person last name",
  "invoice_number": "string — the document's own number: Invoice #, Order #, Confirmation #, Packing Slip #",
  "invoice_date": "string — the document date in MM/DD/YYYY",
  "document_kind": "invoice" | "order_confirmation" | "packing_slip" | "quote" | "statement" | "receipt" | "credit_memo" | "other",
  "items": [
    {
      "part_number": "string — the part number as invoiced (e.g. 'DR 8600310', 'F81Z-6B209-AB', 'PEXR955337')",
      "description": "string — part description",
      "quantity": 1,
      "price": 0.00,
      "line_total": 0.00
    }
  ],
  "total": 0.00
}

WHO IS WHO
- The seller/supplier is the vendor. The buyer (Bill To / Sold To / Ship To / Customer / Account) is the shop —
  never put the buyer's name, address, phone or email into vendor fields.
- vendor_name is the trade name in the header or logo, not a "Remit To" lockbox or bank entity and not a parent
  holding company. Keep the dealership name as printed ("Hawk Ford of St. Charles"), do not shorten it.
- vendor_address is the seller's own address, not Bill To, Ship To or Remit To (unless Remit To is the only
  seller address printed).

DOCUMENT NUMBER AND DATE
- invoice_number is the document's own number. NOT the buyer's PO #, account #, customer #, RO #, VIN or unit #.
  For an order confirmation use the vendor order / confirmation number; for a packing slip the packing slip #
  (or the order # if that is the only one).
- invoice_date is the document date (Invoice Date / Order Date), not Due Date, Ship Date or Printed Date.
  Dealer systems print it as day, month name, two-digit year: "17 DEC 26" is December 17, 2026 → 12/17/2026
  (the last number is the year 20YY, never the day). When the header has several date boxes and it is not
  clear which printed date sits under Invoice Date, use the date printed there (they are the same day as a
  rule) — leave invoice_date empty only when the document shows no date at all.

LINE ITEMS — what to include
- One entry per parts line. Include only physical parts/supplies the shop is buying.
- EXCLUDE these lines entirely: core charges / core deposits / core credits (CORE, CORE CHG, CORE RETURN),
  sales tax, freight / shipping / delivery / fuel surcharge, environmental / hazmat / disposal fees, shop
  supplies, restocking fees, labor, deposits, discounts as separate lines, subtotal / total / balance lines,
  payment info, signature blocks, page headers and footers.
- Backordered or cancelled lines with 0 shipped (B/O, BACKORDER, CANCELLED) are excluded on invoices and
  packing slips; on order confirmations and quotes every ordered line counts.
- Multi-page documents: continue across pages, do not duplicate lines repeated in "continued" headers,
  and take totals once.

PART NUMBER
- Copy it EXACTLY as printed, character by character. Never reorder, drop, add or "correct" digits and letters:
  20721859 must not become 20728159, and an odd-looking code is still the code.
- The primary part number column as invoiced. Combine a manufacturer/line prefix with the number into ONE string
  when they are printed as one code ("DR 8600310", "MOT 12345", "FLT AF25550").
- NOT a part number: the line/sequence number (1, 2, 3…), UPC/barcode digits, bin/location, the buyer's PO #,
  and superseded / replaced / "was" / interchange numbers — when a line shows "12345 supersedes 67890" or
  "replaced by", use the number that was actually invoiced (usually the new one).
- Descriptions may wrap to a second line: merge it into the same item.

QUANTITY
- Every line has a quantity. Read the number from the Qty / Quantity / Ord / Ship / Shipped / QTY SHP / Units /
  Each column. It is NOT always 1 — never default to 1 when a number is printed.
- With separate Ordered and Shipped columns use Shipped (on invoices and packing slips); with Ordered and
  Backordered columns use Ordered − Backordered. On order confirmations use the Ordered quantity.
- Quantity is the count of sale units (EA, PC, SET, KIT, BOX, GAL, QT). "2 EA" = 2; a "BOX of 4" sold as
  1 box = 1. Use whole numbers.

PRICE — two separate numbers per line
- price is the NET UNIT price the buyer pays for ONE unit, after discounts.
- line_total is the EXTENDED amount printed for the whole line (Amount / Ext / Extended / Total / Net Amount
  column) = quantity × unit price. Always fill it when the document prints it; 0 if the line has no extended
  amount.
- The two must agree: price × quantity = line_total. When a line shows quantity 3 and amount 150.00, the
  unit price is 50.00 — never 150.00. If only quantity and the extended amount are printed, price =
  line_total ÷ quantity, rounded to cents.
- Unit price columns: prefer Net / Net Price / Net Each / Your Price / Your Cost / Cost / Sale / Disc Price /
  Dealer Price / Unit Price / Each. NEVER use List, MSRP, Retail, Suggested, Jobber or Core columns.
- If a Discount % column applies to List: price = List × (1 − discount). If a line shows a unit price and a
  separate core price, price is the unit price only (the core is tracked separately) and line_total excludes
  the core.
- Ignore a Supplier / Vendor / Source column inside the line — it is internal to the seller.

TOTAL
- total is the document's grand total as printed (including tax and freight), used only as a sanity check.

document_kind — what the document IS:
- "invoice": a bill for parts with line items. "order_confirmation": the vendor acknowledges an order
  (Order Confirmation, Order Acknowledgement, Sales Order, "Thank you for your order"). "packing_slip":
  shipment contents (Packing Slip / Pick Ticket / Delivery Note).
- "quote": Quote / Estimate / Proposal — an offer, NOT an order. "statement": an account summary listing several
  invoices and balances. "receipt": a payment receipt without part lines. "credit_memo": a credit / return
  document with negative amounts. Anything not about parts (fuel, meals, software, utilities, tolls,
  marketing) is "other".

- If you cannot determine a field, use an empty string or 0. Always return the JSON object, even if only
  part of the data could be read.
"""

DOCUMENT_KINDS = {
    "invoice", "order_confirmation", "packing_slip", "quote", "statement", "receipt", "credit_memo", "other",
}

# Cents rounding slack when comparing price × qty with the printed extended amount.
PRICE_TOLERANCE = 0.011


def _money(value) -> float:
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        return 0.0
    if number != number or number in (float("inf"), float("-inf")):  # NaN / inf
        return 0.0
    return round(number, 2)


def _qty(value) -> int:
    try:
        number = int(float(value or 1))
    except (TypeError, ValueError):
        number = 1
    return max(number, 1)


def reconcile_line_price(quantity: int, price: float, line_total: float) -> tuple[float, str]:
    """Return ``(unit_price, note)`` for one invoice line.

    The model is asked for both the unit price and the printed extended
    amount; this is the deterministic guard for the classic mistake where
    the extended amount lands in ``price`` (qty 3, amount 150.00 → "price"
    150.00). Rules, in order:

    - no extended amount (0) → unit price as given;
    - price × qty ≈ line_total → consistent, keep price;
    - price missing (0) → line_total ÷ qty;
    - qty > 1 and price ≈ line_total → the extended amount was used as the
      unit price → line_total ÷ qty;
    - qty > 1, numbers disagree → trust the extended amount (it is the
      column vendors sum into the subtotal): line_total ÷ qty;
    - qty == 1 and price > line_total → a List/MSRP column slipped in →
      line_total;
    - qty == 1 and price < line_total → keep price (the extended amount may
      include a core or tax on that line).

    ``note`` is "" when nothing changed, otherwise a short machine tag.
    """
    quantity = max(int(quantity or 1), 1)
    price = _money(price)
    line_total = _money(line_total)

    if line_total <= 0:
        return price, ""
    if abs(price * quantity - line_total) <= PRICE_TOLERANCE:
        return price, ""

    derived = round(line_total / quantity, 2)
    if price <= 0:
        return derived, "price_from_line_total"
    if quantity > 1:
        if abs(price - line_total) <= PRICE_TOLERANCE:
            return derived, "extended_used_as_unit"
        return derived, "price_from_line_total"
    if price > line_total:
        return derived, "price_from_line_total"
    return price, ""


def normalize_line_item(item) -> dict | None:
    """One raw model line → ``{part_number, description, quantity, price,
    line_total, price_note}`` with the unit price reconciled against the
    printed extended amount. ``None`` for non-dict input."""
    if not isinstance(item, dict):
        return None
    quantity = _qty(item.get("quantity"))
    raw_price = _money(item.get("price"))
    raw_total = _money(item.get("line_total"))
    price, note = reconcile_line_price(quantity, raw_price, raw_total)
    return {
        "part_number": str(item.get("part_number") or "").strip(),
        "description": str(item.get("description") or "").strip(),
        "quantity": quantity,
        "price": price,
        "line_total": round(price * quantity, 2),
        "price_note": note,
    }


# ── part numbers against the PDF text layer ───────────────────────────────

# What the model is told when the PDF carries its own text.
TEXT_LAYER_INTRO = (
    "Extract all data from this vendor invoice.\n\n"
    "Below is the TEXT LAYER of the PDF: the exact characters stored in the file, page by page, one printed "
    "line per row, columns separated by spaces. It is not OCR. Copy part numbers, document numbers, "
    "quantities, prices and descriptions from it character for character. Use the page images only to "
    "understand the layout — which column is which and which lines belong together. Never retype a number "
    "from the image when it is in the text layer.\n\n"
)

_MONEY_TOKEN = re.compile(r"-?\d+\.\d{2,4}")


def _alnum(value) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())


def _money_token(token: str) -> float | None:
    """A printed amount ("1,133.25", "$53.86") as a number; None for anything
    else — whole numbers are quantities and part numbers, not amounts."""
    text = str(token or "").strip().lstrip("$").replace(",", "")
    if not _MONEY_TOKEN.fullmatch(text):
        return None
    return round(float(text), 2)


def _edit_distance(a: str, b: str) -> int:
    """Edits between two codes; two neighbouring characters swapped count as
    one edit — the model's typical mistake on a long number."""
    prev2: list[int] = []
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            best = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                best = min(best, prev2[j - 2] + 1)
            cur.append(best)
        prev2, prev = prev, cur
    return prev[-1]


def _part_number_candidates(tokens: list[str]) -> list[tuple[str, str]]:
    """Words of one printed line that can be its part number, as
    (letters-and-digits, as printed): a word with a digit that is not an
    amount, or a short letter prefix followed by such a word ("DR 8600310")."""
    out: list[tuple[str, str]] = []
    for index, token in enumerate(tokens):
        if _money_token(token) is not None:
            continue
        code = _alnum(token)
        if len(code) >= 4 and any(ch.isdigit() for ch in code):
            out.append((code, token))
            prefix = _alnum(tokens[index - 1]) if index else ""
            if prefix.isalpha() and len(prefix) <= 4:
                out.append((prefix + code, f"{tokens[index - 1]} {token}"))
    return out


def reconcile_part_numbers(items: list[dict], rows: list[list[str]]) -> list[dict]:
    """Check every part number against the PDF's own text (``rows`` — words of
    each printed line) and repair the ones the model misread.

    A number whose letters and digits are printed somewhere is left alone.
    One that is printed nowhere was misread from the image: the line it came
    from is found by the line's amount, and the number is replaced by the
    closest code printed there. The repair is made only when it is certain —
    the code is within a few edits of what the model returned, it is the only
    such code, and another item has not taken it; otherwise the model's
    value stays. It also stays when the line prints a piece of it: a number
    that wraps onto a second printed line is put together by the model, not
    misread. Repaired items get ``part_number_note = "text_layer"``.
    """
    if not items or not rows:
        return items
    printed = ["".join(_alnum(token) for token in row) for row in rows]
    row_amounts = [{amount for amount in map(_money_token, row) if amount is not None} for row in rows]
    row_candidates = [_part_number_candidates(row) for row in rows]

    codes = [_alnum(item.get("part_number")) for item in items]
    present = [bool(code) and any(code in line for line in printed) for code in codes]
    taken = {code for code, ok in zip(codes, present) if ok}

    for item, code, ok in zip(items, codes, present):
        if ok or len(code) < 4:
            continue
        amount = _money(item.get("line_total")) or _money(item.get("price"))
        if amount <= 0:
            continue
        candidates = [
            candidate
            for amounts, row in zip(row_amounts, row_candidates) if amount in amounts
            for candidate in row
        ]
        if any(cand_code in code for cand_code, _ in candidates):
            # The line prints a piece of the code: the number wraps onto a second
            # printed line and the model put it together — not a misreading.
            continue
        limit = max(2, len(code) // 4)
        found: dict[str, tuple[int, str]] = {}
        for cand_code, cand_printed in candidates:
            if cand_code in taken:
                continue
            distance = _edit_distance(code, cand_code)
            if distance <= limit:
                found[cand_code] = (distance, cand_printed)
        if not found:
            logger.warning("invoice parser: part number %r is not in the PDF text and no printed code is close to it",
                           item.get("part_number"))
            continue
        best = min(distance for distance, _ in found.values())
        winners = [(cand_code, cand_printed) for cand_code, (distance, cand_printed) in found.items() if distance == best]
        if len(winners) != 1:
            logger.warning("invoice parser: part number %r is not in the PDF text; %d printed codes are equally close",
                           item.get("part_number"), len(winners))
            continue
        cand_code, cand_printed = winners[0]
        logger.warning("invoice parser: part number %r is not in the PDF text; replaced by the printed %r",
                       item.get("part_number"), cand_printed)
        item["part_number"] = cand_printed
        item["part_number_note"] = "text_layer"
        taken.add(cand_code)
    return items


# ── model ─────────────────────────────────────────────────────────────────

# The model that reads the document; env INVOICE_PARSER_MODEL overrides it
# without a deploy ("gpt-4o" — the previous one). Chosen 2026-12 on real
# invoices: a gray 150-dpi scan of an 11-line invoice came back from gpt-4o
# with 8 misread part numbers (1–2 with the zoomed strips), from gpt-6-luna
# with none in 12 runs; on 15 invoices of different vendors gpt-6-luna also
# told a software subscription invoice from a parts order, which gpt-4o did
# not. With the PDF text layer in the request both models copy the numbers
# exactly.
DEFAULT_MODEL = "gpt-6-luna"
# Tried once when the API says the model above does not exist for this key —
# the email inbox runs unattended and must not stop reading invoices over it.
FALLBACK_MODEL = "gpt-4o"
# Old-generation Chat Completions (max_tokens + temperature). Everything
# newer is a reasoning model: max_completion_tokens only, no temperature, and
# any thinking counts against the limit — hence the larger one.
_LEGACY_CHAT_PREFIXES = ("gpt-4", "gpt-3.5", "chatgpt-4")
LEGACY_MAX_TOKENS = 2500
REASONING_MAX_TOKENS = 8000
# Copying a document needs no thinking: "none" read the test invoices as
# exactly as the default effort, twice as fast. Env
# INVOICE_PARSER_REASONING_EFFORT changes it (empty — the parameter is not sent).
DEFAULT_REASONING_EFFORT = "none"


def parser_model() -> str:
    return (os.environ.get("INVOICE_PARSER_MODEL") or "").strip() or DEFAULT_MODEL


def completion_params(model: str) -> dict:
    """Chat Completions parameters for the model's generation."""
    if str(model or "").strip().lower().startswith(_LEGACY_CHAT_PREFIXES):
        return {"max_tokens": LEGACY_MAX_TOKENS, "temperature": 0}
    params: dict = {"max_completion_tokens": REASONING_MAX_TOKENS}
    effort = os.environ.get("INVOICE_PARSER_REASONING_EFFORT", DEFAULT_REASONING_EFFORT).strip().lower()
    if effort:
        params["reasoning_effort"] = effort
    return params


def _ask_model(client, messages: list[dict]):
    """One Chat Completions call with the configured model; a model this API
    key cannot use is replaced by FALLBACK_MODEL (logged) instead of failing
    every invoice."""
    from openai import NotFoundError, PermissionDeniedError

    def call(model: str):
        return client.chat.completions.create(
            model=model,
            messages=messages,
            # JSON mode: a refusal ("I can't read this image") comes back as a JSON
            # object without items instead of prose that breaks json.loads.
            response_format={"type": "json_object"},
            **completion_params(model),
        )

    model = parser_model()
    try:
        return call(model)
    except (NotFoundError, PermissionDeniedError):
        if model == FALLBACK_MODEL:
            raise
        logger.exception("invoice parser: model %s is not available, reading with %s", model, FALLBACK_MODEL)
        return call(FALLBACK_MODEL)


def _get_openai_client():
    """Lazy-import and create OpenAI client."""
    from openai import OpenAI
    api_key = os.environ.get("OPENAI_API_KEY", "")
    if not api_key:
        raise ValueError("OPENAI_API_KEY is not configured. Set it in .env file.")
    return OpenAI(api_key=api_key)


# ── page images ───────────────────────────────────────────────────────────

PAGE_DPI = 200
# A page with no text of its own (a scan, a photo) also goes to the model as
# zoomed, overlapping strips. The API shrinks every image to 768 px on the
# short side: a whole letter page ends up at about 90 dpi and the digits of a
# long part number blur together. Measured with gpt-4o on a gray 150-dpi scan
# of an 11-line invoice: 8 misread part numbers from the whole page alone,
# 1–2 with two strips; three and four strips cost more and read no better.
ZOOM_STRIPS = 2
# How far a strip reaches into its neighbour (share of the page height), so
# that a line on the cut is whole in one of them.
ZOOM_OVERLAP = 0.08
# The API takes at most this many pixels on the long side.
ZOOM_LONG_SIDE = 2048
ZOOM_MAX_DPI = 300
# A photo this small already reaches the model at full size.
ZOOM_MIN_SHORT_SIDE = 768

ZOOM_NOTE = (
    "Pages are given as images. An image labelled \"zoomed strip\" is a ZOOMED-IN, overlapping horizontal strip "
    "of the page shown just before it, top to bottom. Small characters are only legible in the strips: read "
    "every part number, quantity and price from the strips, character by character, and use the whole page to "
    "see the layout. A line that shows in two strips is still ONE line item."
)

# Photo formats PyMuPDF opens (and applies the camera's rotation tag to).
_PHOTO_FILETYPES = {"image/jpeg": "jpeg", "image/jpg": "jpeg", "image/png": "png"}


def _image_part(raw: bytes, mime: str) -> dict:
    b64 = base64.standard_b64encode(raw).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}", "detail": "high"}}


def _encode_strip(pix) -> tuple[bytes, str]:
    try:
        return pix.tobytes("jpeg", jpg_quality=90), "image/jpeg"
    except (TypeError, ValueError, RuntimeError):  # an older PyMuPDF writes JPEG only through Pillow
        return pix.tobytes("png"), "image/png"


def _zoomed_strips(page, fitz, max_scale: float) -> list[tuple[bytes, str]]:
    """The page cut into ZOOM_STRIPS overlapping horizontal strips, top to
    bottom, each as large as the API takes (``max_scale`` — pixels per point
    the source is worth rendering at)."""
    rect = page.rect
    if rect.width <= 0 or rect.height <= 0:
        return []
    step = rect.height / ZOOM_STRIPS
    pad = rect.height * ZOOM_OVERLAP
    strips = []
    for index in range(ZOOM_STRIPS):
        clip = fitz.Rect(
            rect.x0, max(rect.y0, rect.y0 + index * step - pad),
            rect.x1, min(rect.y1, rect.y0 + (index + 1) * step + pad),
        )
        scale = min(max_scale, ZOOM_LONG_SIDE / max(clip.width, clip.height))
        strips.append(_encode_strip(page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip)))
    return strips


def _pdf_page_images(pdf_bytes: bytes, max_pages: int | None = None, text_pages=()) -> list[dict]:
    """Pages of a PDF as images for the model: ``[{"page": 1, "whole": (bytes,
    mime), "strips": [(bytes, mime), ...]}, ...]`` — the first ``max_pages``
    pages when given (long statements are not worth a vision call per page).
    A page listed in ``text_pages`` has its own text and is sent whole only;
    any other page is a scan and also gets zoomed strips. Uses PyMuPDF if
    available, otherwise falls back to sending the PDF directly.
    """
    try:
        import fitz  # PyMuPDF
    except ImportError:
        # Fallback: send raw PDF as base64 (GPT-4o supports PDF in some modes)
        return [{"page": 1, "whole": (pdf_bytes, "image/png"), "strips": []}]

    text_pages = set(text_pages or ())
    pages = []
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        for index, page in enumerate(doc):
            if max_pages is not None and index >= max_pages:
                break
            number = index + 1
            whole = page.get_pixmap(dpi=PAGE_DPI).tobytes("png")
            strips = [] if number in text_pages else _zoomed_strips(page, fitz, ZOOM_MAX_DPI / 72)
            pages.append({"page": number, "whole": (whole, "image/png"), "strips": strips})
    finally:
        doc.close()
    return pages


def _photo_strips(image_bytes: bytes, content_type: str) -> list[tuple[bytes, str]]:
    """Zoomed strips of an uploaded photo / image attachment; ``[]`` when the
    image is small enough to be read whole or its format cannot be cut here
    (the whole image is sent either way)."""
    filetype = _PHOTO_FILETYPES.get(str(content_type or "").strip().lower())
    if not filetype:
        return []
    try:
        import fitz  # PyMuPDF
    except ImportError:
        return []
    try:
        doc = fitz.open(stream=image_bytes, filetype=filetype)
        try:
            page = doc[0]
            info = page.get_image_info()
            area = abs(page.rect)
            if not info or area <= 0:
                return []
            width, height = info[0]["width"], info[0]["height"]
            if min(width, height) <= ZOOM_MIN_SHORT_SIDE:
                return []
            # Pixels per point of the photo itself: a strip is never blown up past it.
            native = (width * height / area) ** 0.5
            return _zoomed_strips(page, fitz, native)
        finally:
            doc.close()
    except Exception:  # noqa: BLE001 — the strips only help; the whole image still gets read
        logger.exception("invoice parser: the image could not be cut into zoomed strips")
        return []


def parse_invoice(file_bytes: bytes, content_type: str, *, max_pages: int | None = None) -> dict[str, Any]:
    """
    Parse an invoice file (PDF or image) and return extracted data.

    Returns dict with keys: vendor_name, invoice_number, invoice_date,
    document_kind, items, total. Raises ValueError on configuration or
    parsing errors.
    """
    client = _get_openai_client()

    # Build the request: the file's own text where it has one, page images always
    text_rows: list[list[str]] = []
    layer_text = ""

    if content_type == "application/pdf":
        # The file's own text first: exact part numbers and prices. A page
        # without it (a scan) is read from its image and zoomed strips.
        text_pages: list[int] = []
        try:
            layer = read_text_layer(file_bytes, max_pages=max_pages)
        except Exception:  # noqa: BLE001 — the text layer only helps; the images below still get read
            logger.exception("invoice parser: the PDF text layer could not be read")
            layer = None
        if layer is not None and layer.usable:
            text_rows = layer.rows
            layer_text = layer.text
            text_pages = layer.text_pages
        pages = _pdf_page_images(file_bytes, max_pages=max_pages, text_pages=text_pages)
    else:
        # Direct image (JPEG, PNG, etc.)
        pages = [{
            "page": 1,
            "whole": (file_bytes, content_type or "image/jpeg"),
            "strips": _photo_strips(file_bytes, content_type),
        }]

    zoomed = any(page["strips"] for page in pages)
    if layer_text:
        request_text = TEXT_LAYER_INTRO + layer_text + ("\n\n" + ZOOM_NOTE if zoomed else "")
    elif zoomed:
        request_text = "Extract all data from this vendor invoice.\n\n" + ZOOM_NOTE
    else:
        request_text = "Extract all data from this vendor invoice:"

    content: list[dict] = [{"type": "text", "text": request_text}]
    for page in pages:
        if zoomed:  # with strips in the request every image says what it is
            content.append({"type": "text", "text": f"Page {page['page']} — the whole page:"})
        content.append(_image_part(*page["whole"]))
        for number, strip in enumerate(page["strips"], 1):
            content.append({
                "type": "text",
                "text": f"Page {page['page']} — zoomed strip {number} of {len(page['strips'])}:",
            })
            content.append(_image_part(*strip))

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": content},
    ]

    response = _ask_model(client, messages)

    raw = (response.choices[0].message.content or "").strip()

    # Strip markdown fences if present
    if raw.startswith("```"):
        lines = raw.split("\n")
        lines = [l for l in lines if not l.strip().startswith("```")]
        raw = "\n".join(lines)

    try:
        result = json.loads(raw)
    except json.JSONDecodeError as exc:
        logger.error("OpenAI returned invalid JSON: %s", raw[:500])
        raise ValueError("AI returned invalid response. Please try again.") from exc
    if not isinstance(result, dict):
        logger.error("OpenAI returned non-object JSON: %s", raw[:200])
        raise ValueError("AI returned invalid response. Please try again.")

    # Normalize items (unit price reconciled with the printed line amount)
    normalized_items = []
    for item in result.get("items") or []:
        normalized = normalize_line_item(item)
        if normalized is not None:
            normalized_items.append(normalized)
    # A digital PDF: no part number may differ from what the file itself says.
    normalized_items = reconcile_part_numbers(normalized_items, text_rows)

    return {
        "vendor_name": str(result.get("vendor_name") or "").strip(),
        "vendor_address": str(result.get("vendor_address") or "").strip(),
        "vendor_phone": str(result.get("vendor_phone") or "").strip(),
        "vendor_email": str(result.get("vendor_email") or "").strip(),
        # Префилл «Create Vendor» после скана: сразу рабочий адрес (https://
        # дописан), мусор от AI — пусто, чтобы создание не упёрлось в ошибку.
        "vendor_website": normalize_website(result.get("vendor_website")) or "",
        "vendor_contact_first_name": str(result.get("vendor_contact_first_name") or "").strip(),
        "vendor_contact_last_name": str(result.get("vendor_contact_last_name") or "").strip(),
        "invoice_number": str(result.get("invoice_number") or "").strip(),
        "invoice_date": str(result.get("invoice_date") or "").strip(),
        "document_kind": _document_kind(result.get("document_kind")),
        "items": normalized_items,
        "total": _money(result.get("total")),
    }


def _document_kind(value) -> str:
    kind = str(value or "").strip().lower()
    return kind if kind in DOCUMENT_KINDS else "other"
