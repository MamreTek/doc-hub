from decimal import Decimal

import pytest

from app.extraction import FakeInvoiceExtractor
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
