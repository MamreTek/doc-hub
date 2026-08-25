from dataclasses import dataclass
from datetime import date
from decimal import Decimal


@dataclass(frozen=True)
class ExtractedValue:
    key: str
    label: str
    raw: str
    normalized: str | Decimal | date
    confidence: Decimal
    page: int = 1
    box: tuple[int, int, int, int] = (0, 0, 100, 20)


class FakeInvoiceExtractor:
    version = "fake-invoice-v1"

    def extract(self, content: bytes) -> list[ExtractedValue]:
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
