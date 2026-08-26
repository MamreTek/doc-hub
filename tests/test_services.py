from decimal import Decimal

import pytest

from app.extraction import (
    FakeInvoiceExtractor,
    OCRLine,
    PaddleInvoiceExtractor,
    map_invoice_fields,
    normalize_date,
    normalize_decimal,
)
from app.services import MAX_FILE_SIZE, validate_upload


def test_upload_validation():
    validate_upload("application/pdf", b"synthetic")
    with pytest.raises(ValueError):
        validate_upload("text/plain", b"x")
    with pytest.raises(ValueError):
        validate_upload("application/pdf", b"")
    with pytest.raises(ValueError):
        validate_upload("application/pdf", b"x" * (MAX_FILE_SIZE + 1))


def test_fake_provider_is_deterministic_and_traceable():
    values = FakeInvoiceExtractor().extract(b"synthetic invoice")
    assert {value.key for value in values} == {
        "issuer",
        "invoice_number",
        "invoice_date",
        "currency",
        "total",
    }
    assert next(value for value in values if value.key == "total").normalized == Decimal("3601.30")
    assert all(value.page == 1 and value.box for value in values)


def test_ambiguous_currency_is_not_invented():
    values = FakeInvoiceExtractor().extract(b"AMBIGUOUS_CURRENCY")
    currency = next(value for value in values if value.key == "currency")
    assert currency.raw == "$"
    assert currency.normalized == ""
    assert currency.confidence < Decimal("0.60")


def test_ocr_lines_map_to_typed_invoice_fields_with_traceability():
    lines = [
        OCRLine("Supplier: Alpine Parts GmbH", Decimal("0.98"), 1, (10, 20, 300, 30)),
        OCRLine("Invoice No: DE-2026-91", Decimal("0.96"), 1, (10, 60, 250, 30)),
        OCRLine("Invoice Date: 25/08/2026", Decimal("0.95"), 1, (10, 100, 250, 30)),
        OCRLine("Currency: EUR", Decimal("0.99"), 1, (10, 140, 180, 30)),
        OCRLine("Total: €1,234.56", Decimal("0.97"), 2, (20, 40, 220, 30)),
    ]
    fields = {field.key: field for field in map_invoice_fields(lines)}
    assert fields["issuer"].normalized == "Alpine Parts GmbH"
    assert fields["invoice_number"].normalized == "DE-2026-91"
    assert fields["invoice_date"].normalized.isoformat() == "2026-08-25"
    assert fields["currency"].normalized == "EUR"
    assert fields["total"].normalized == Decimal("1234.56")
    assert fields["total"].page == 2
    assert fields["total"].box == (20, 40, 220, 30)


def test_normalizers_do_not_invent_invalid_values():
    assert normalize_decimal("USD 1,200.50") == Decimal("1200.50")
    assert normalize_decimal("unknown") is None
    assert normalize_date("25 Aug 2026").isoformat() == "2026-08-25"
    assert normalize_date("sometime soon") is None
    currency = map_invoice_fields([OCRLine("Currency: $", Decimal("0.80"), 1, (0, 0, 20, 20))])[0]
    assert currency.normalized == ""


def test_native_pdf_text_path_skips_paddle_runtime(monkeypatch):
    native_lines = [
        OCRLine("Invoice No: TEXT-1", Decimal("1"), 1, (0, 0, 100, 20)),
        OCRLine("Total: 10.00", Decimal("1"), 1, (0, 20, 100, 20)),
    ]
    monkeypatch.setattr("app.extraction.native_pdf_lines", lambda _content: native_lines)
    extractor = PaddleInvoiceExtractor(min_native_text_chars=10)
    monkeypatch.setattr(
        extractor.ocr,
        "extract",
        lambda *_args: (_ for _ in ()).throw(AssertionError("OCR should not run")),
    )
    fields = extractor.extract(b"native pdf", "application/pdf")
    assert {field.key for field in fields} == {"invoice_number", "total"}
