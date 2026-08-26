import csv
import io
import uuid
from decimal import Decimal
from functools import lru_cache

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.extraction import FakeInvoiceExtractor, PaddleInvoiceExtractor
from app.models import AuditLog, Document, DocumentField, DocumentType, Issue, Job, StoredFile
from app.storage import LocalStorage

ALLOWED_TYPES = {"application/pdf", "image/jpeg", "image/png"}
MAX_FILE_SIZE = 20 * 1024 * 1024


def validate_upload(content_type: str, content: bytes) -> None:
    if content_type not in ALLOWED_TYPES:
        raise ValueError("Only PDF, JPG, and PNG files are supported")
    if not content or len(content) > MAX_FILE_SIZE:
        raise ValueError("File must be between 1 byte and 20 MB")


@lru_cache(maxsize=4)
def _extractor(provider: str, language: str, min_native_text_chars: int):
    if provider == "paddleocr":
        return PaddleInvoiceExtractor(language, min_native_text_chars)
    if provider == "fake":
        return FakeInvoiceExtractor()
    raise RuntimeError("Unsupported extraction provider")


def process_document(session: Session, document: Document, storage: LocalStorage) -> None:
    file = session.get(StoredFile, document.original_file_id)
    invoice_type = session.scalar(
        select(DocumentType).where(
            DocumentType.tenant_id == document.tenant_id, DocumentType.code == "invoice"
        )
    )
    extractor = _extractor(
        settings.extraction_provider,
        settings.ocr_language,
        settings.ocr_min_native_text_chars,
    )
    values = extractor.extract(storage.read(file.storage_key), file.content_type)
    document.document_type_id = invoice_type.id
    document.predicted_type_code = "invoice"
    document.type_confidence = Decimal("0.95")
    document.parser_version = extractor.version
    has_blocker = False
    for value in values:
        field = DocumentField(
            tenant_id=document.tenant_id,
            document_id=document.id,
            field_key=value.key,
            original_label=value.label,
            raw_text=value.raw,
            confidence=value.confidence,
            page_number=value.page,
            bounding_box={
                "x": value.box[0],
                "y": value.box[1],
                "w": value.box[2],
                "h": value.box[3],
            },
        )
        if isinstance(value.normalized, Decimal):
            field.normalized_decimal = value.normalized
        elif hasattr(value.normalized, "isoformat"):
            field.normalized_date = value.normalized
        else:
            field.normalized_text = str(value.normalized)
        session.add(field)
        if value.key == "currency" and not value.normalized:
            has_blocker = True
            session.add(
                Issue(
                    tenant_id=document.tenant_id,
                    document_id=document.id,
                    rule_code="ambiguous_currency",
                    severity="blocking",
                    message="Currency symbol is ambiguous",
                )
            )
    extracted_keys = {value.key for value in values}
    for required_key in {"invoice_number", "total"} - extracted_keys:
        has_blocker = True
        session.add(
            Issue(
                tenant_id=document.tenant_id,
                document_id=document.id,
                rule_code=f"missing_{required_key}",
                severity="blocking",
                message=f"Required field {required_key} was not recognized",
            )
        )
    document.status = "needs_review" if has_blocker else "ready"
    session.add(
        AuditLog(
            tenant_id=document.tenant_id,
            action="document.processed",
            resource_type="document",
            resource_id=document.id,
            metadata_json={"provider": extractor.version, "field_count": len(values)},
        )
    )


def csv_export(session: Session, tenant_id: uuid.UUID) -> bytes:
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["document_id", "invoice_number", "issuer", "currency", "total"])
    documents = session.scalars(
        select(Document).where(
            Document.tenant_id == tenant_id, Document.status.in_(["confirmed", "exported"])
        )
    ).all()
    for document in documents:
        fields = session.scalars(
            select(DocumentField).where(DocumentField.document_id == document.id)
        ).all()
        values = {
            field.field_key: field.normalized_text
            or field.normalized_decimal
            or field.normalized_date
            for field in fields
        }
        writer.writerow(
            [
                document.id,
                values.get("invoice_number"),
                values.get("issuer"),
                values.get("currency"),
                values.get("total"),
            ]
        )
    return output.getvalue().encode()


def claim_job(session: Session) -> Job | None:
    job = session.scalar(
        select(Job).where(Job.status == "queued").with_for_update(skip_locked=True).limit(1)
    )
    if job:
        job.status = "running"
        job.attempt += 1
    return job
