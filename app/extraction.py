import io
import re
import tempfile
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from pypdf import PdfReader


@dataclass(frozen=True)
class ExtractedValue:
    key: str
    label: str
    raw: str
    normalized: str | Decimal | date
    confidence: Decimal
    page: int = 1
    box: tuple[int, int, int, int] = (0, 0, 100, 20)


@dataclass(frozen=True)
class OCRLine:
    text: str
    confidence: Decimal
    page: int
    box: tuple[int, int, int, int]


class FakeInvoiceExtractor:
    version = "fake-invoice-v1"

    def extract(
        self, content: bytes, content_type: str = "application/pdf"
    ) -> list[ExtractedValue]:
        marker = content.decode("utf-8", errors="ignore")
        ambiguous = "AMBIGUOUS_CURRENCY" in marker
        return [
            ExtractedValue(
                "issuer",
                "Supplier",
                "NorthStar Logistics LLC",
                "NorthStar Logistics LLC",
                Decimal("0.98"),
            ),
            ExtractedValue(
                "invoice_number", "Invoice No.", "NS-88241", "NS-88241", Decimal("0.97")
            ),
            ExtractedValue(
                "invoice_date", "Invoice Date", "21 Aug 2026", date(2026, 8, 21), Decimal("0.96")
            ),
            ExtractedValue(
                "currency",
                "Currency",
                "$" if ambiguous else "USD",
                "" if ambiguous else "USD",
                Decimal("0.55") if ambiguous else Decimal("0.99"),
            ),
            ExtractedValue("total", "Total", "$3,601.30", Decimal("3601.30"), Decimal("0.99")),
        ]


def native_pdf_lines(content: bytes) -> list[OCRLine]:
    try:
        reader = PdfReader(io.BytesIO(content))
    except Exception:
        return []
    lines = []
    for page_number, page in enumerate(reader.pages, 1):
        try:
            text = page.extract_text() or ""
        except Exception:
            continue
        for index, value in enumerate(text.splitlines()):
            if value.strip():
                lines.append(
                    OCRLine(
                        value.strip(),
                        Decimal("1.0"),
                        page_number,
                        (0, index * 20, 1000, 20),
                    )
                )
    return lines


def _result_payload(result: Any) -> dict:
    payload = getattr(result, "json", None)
    if callable(payload):
        payload = payload()
    if isinstance(payload, dict):
        return payload.get("res", payload)
    raw = getattr(result, "res", None)
    return raw if isinstance(raw, dict) else {}


def _box_tuple(box: Any) -> tuple[int, int, int, int]:
    try:
        values = box.tolist() if hasattr(box, "tolist") else box
        if len(values) == 4 and not isinstance(values[0], (list, tuple)):
            x1, y1, x2, y2 = values
        else:
            xs = [point[0] for point in values]
            ys = [point[1] for point in values]
            x1, y1, x2, y2 = min(xs), min(ys), max(xs), max(ys)
        return int(x1), int(y1), int(x2 - x1), int(y2 - y1)
    except (TypeError, ValueError, IndexError):
        return (0, 0, 0, 0)


class PaddleTextExtractor:
    def __init__(self, language: str = "en"):
        self.language = language
        self._pipeline = None

    def _load(self):
        if self._pipeline is None:
            try:
                from paddleocr import PaddleOCR
            except ImportError as exc:
                raise RuntimeError("PaddleOCR is not installed in the worker image") from exc
            self._pipeline = PaddleOCR(
                lang=self.language,
                use_doc_orientation_classify=True,
                use_doc_unwarping=True,
                use_textline_orientation=True,
            )
        return self._pipeline

    def extract(self, content: bytes, content_type: str) -> list[OCRLine]:
        suffix = {
            "application/pdf": ".pdf",
            "image/jpeg": ".jpg",
            "image/png": ".png",
        }.get(content_type, ".bin")
        with tempfile.NamedTemporaryFile(suffix=suffix) as source:
            source.write(content)
            source.flush()
            results = self._load().predict(str(Path(source.name)))
            lines = []
            for page_index, result in enumerate(results, 1):
                payload = _result_payload(result)
                texts = payload.get("rec_texts", [])
                scores = payload.get("rec_scores", [])
                boxes = payload.get("rec_boxes", payload.get("rec_polys", []))
                detected_page = payload.get("page_index")
                page_number = int(detected_page) + 1 if detected_page is not None else page_index
                for text, score, box in zip(texts, scores, boxes, strict=False):
                    if str(text).strip():
                        lines.append(
                            OCRLine(
                                str(text).strip(),
                                Decimal(str(score)),
                                page_number,
                                _box_tuple(box),
                            )
                        )
            return lines


FIELD_PATTERNS = {
    "issuer": re.compile(r"^(supplier|vendor|seller|from)\s*[:#-]?\s*(.+)$", re.I),
    "recipient": re.compile(r"^(bill\s*to|customer|buyer|recipient)\s*[:#-]?\s*(.+)$", re.I),
    "invoice_number": re.compile(
        r"^(invoice\s*(no\.?|number|#)|inv\.?\s*no\.?)\s*[:#-]?\s*(.+)$", re.I
    ),
    "invoice_date": re.compile(r"^(invoice\s*)?date\s*[:#-]?\s*(.+)$", re.I),
    "due_date": re.compile(r"^due\s*date\s*[:#-]?\s*(.+)$", re.I),
    "currency": re.compile(r"^currency\s*[:#-]?\s*(.+)$", re.I),
    "subtotal": re.compile(r"^(subtotal|net\s*amount)\s*[:#-]?\s*(.+)$", re.I),
    "tax": re.compile(r"^(tax|vat|gst)\s*[:#-]?\s*(.+)$", re.I),
    "total": re.compile(r"^(grand\s*total|amount\s*due|total)\s*[:#-]?\s*(.+)$", re.I),
    "reference": re.compile(r"^(po|purchase\s*order|reference|ref\.?)\s*[:#-]?\s*(.+)$", re.I),
}

DECIMAL_FIELDS = {"subtotal", "tax", "total"}
DATE_FIELDS = {"invoice_date", "due_date"}


def normalize_decimal(value: str) -> Decimal | None:
    cleaned = re.sub(r"[^0-9,().-]", "", value).replace(",", "")
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = f"-{cleaned[1:-1]}"
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def normalize_date(value: str) -> date | None:
    cleaned = value.strip()
    for pattern in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(cleaned, pattern).date()
        except ValueError:
            continue
    return None


def map_invoice_fields(lines: list[OCRLine]) -> list[ExtractedValue]:
    fields = []
    seen = set()
    for line in lines:
        for key, pattern in FIELD_PATTERNS.items():
            if key in seen or not (match := pattern.match(line.text)):
                continue
            raw_value = match.group(match.lastindex or 1).strip()
            if key in DECIMAL_FIELDS:
                normalized = normalize_decimal(raw_value)
            elif key in DATE_FIELDS:
                normalized = normalize_date(raw_value)
            elif key == "currency":
                candidate = raw_value.upper().strip()
                normalized = candidate if re.fullmatch(r"[A-Z]{3}", candidate) else ""
            else:
                normalized = raw_value
            if normalized is None:
                continue
            fields.append(
                ExtractedValue(
                    key,
                    match.group(1),
                    raw_value,
                    normalized,
                    line.confidence,
                    line.page,
                    line.box,
                )
            )
            seen.add(key)
            break
    return fields


class PaddleInvoiceExtractor:
    version = "paddleocr-local-v1"

    def __init__(self, language: str = "en", min_native_text_chars: int = 40):
        self.min_native_text_chars = min_native_text_chars
        self.ocr = PaddleTextExtractor(language)

    def extract(self, content: bytes, content_type: str) -> list[ExtractedValue]:
        lines = native_pdf_lines(content) if content_type == "application/pdf" else []
        native_characters = sum(len(line.text) for line in lines)
        if native_characters < self.min_native_text_chars:
            lines = self.ocr.extract(content, content_type)
        return map_invoice_fields(lines)
