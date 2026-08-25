import uuid
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from app.config import settings
from app.db import session_scope, set_tenant
from app.models import (
    AuditLog,
    Batch,
    Document,
    DocumentField,
    ExportJob,
    FieldRevision,
    Issue,
    Job,
    Membership,
    StoredFile,
    User,
)
from app.security import signed_download_token, verify_download_token, verify_password
from app.services import csv_export, validate_upload
from app.storage import LocalStorage

app = FastAPI(title="Document Hub", version="0.1.0")
app.add_middleware(
    SessionMiddleware, secret_key=settings.session_secret, https_only=False, same_site="lax"
)
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
storage = LocalStorage(settings.storage_root)


def context(
    request: Request, session: Session = Depends(session_scope)
) -> tuple[Session, Membership]:
    membership_id = request.session.get("membership_id")
    if not membership_id:
        raise HTTPException(401, "Authentication required")
    membership = session.get(Membership, uuid.UUID(membership_id))
    if not membership or membership.status != "active":
        raise HTTPException(403, "Membership unavailable")
    set_tenant(session, str(membership.tenant_id))
    return session, membership


def require(*roles: str):
    def dependency(value: tuple[Session, Membership] = Depends(context)):
        if value[1].role not in roles:
            raise HTTPException(403, "Role not permitted")
        return value

    return dependency


@app.get("/health/live")
def live():
    return {"status": "ok"}


@app.get("/health/ready")
def ready(session: Session = Depends(session_scope)):
    session.execute(select(1))
    settings.storage_root.mkdir(parents=True, exist_ok=True)
    return {"status": "ready"}


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return templates.TemplateResponse(request, "login.html", {})


@app.post("/login")
def login(
    request: Request,
    email: str = Form(),
    password: str = Form(),
    session: Session = Depends(session_scope),
):
    user = session.scalar(select(User).where(User.email == email.lower(), User.status == "active"))
    if not user or not verify_password(password, user.password_hash):
        return templates.TemplateResponse(
            request, "login.html", {"error": "Invalid credentials"}, status_code=400
        )
    membership = session.scalar(
        select(Membership).where(Membership.user_id == user.id, Membership.status == "active")
    )
    request.session["membership_id"] = str(membership.id)
    session.add(
        AuditLog(
            tenant_id=membership.tenant_id,
            actor_membership_id=membership.id,
            action="auth.login",
            resource_type="user",
            resource_id=user.id,
        )
    )
    session.commit()
    return RedirectResponse("/portal", 303)


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", 303)


def dashboard_data(
    session: Session,
    membership: Membership,
    query: str = "",
    status: str = "",
    currency: str = "",
    date_from: date | None = None,
    date_to: date | None = None,
    amount_min: Decimal | None = None,
    amount_max: Decimal | None = None,
) -> dict:
    statement = select(Document).where(Document.tenant_id == membership.tenant_id)
    field_filters = []
    if query:
        field_filters.append(
            and_(
                DocumentField.field_key.in_(["invoice_number", "issuer", "recipient", "reference"]),
                DocumentField.normalized_text.ilike(f"%{query}%"),
            )
        )
    if currency:
        field_filters.append(
            and_(
                DocumentField.field_key == "currency",
                func.upper(DocumentField.normalized_text) == currency.upper(),
            )
        )
    if date_from:
        field_filters.append(
            and_(
                DocumentField.field_key == "invoice_date",
                DocumentField.normalized_date >= date_from,
            )
        )
    if date_to:
        field_filters.append(
            and_(
                DocumentField.field_key == "invoice_date",
                DocumentField.normalized_date <= date_to,
            )
        )
    if amount_min is not None:
        field_filters.append(
            and_(DocumentField.field_key == "total", DocumentField.normalized_decimal >= amount_min)
        )
    if amount_max is not None:
        field_filters.append(
            and_(DocumentField.field_key == "total", DocumentField.normalized_decimal <= amount_max)
        )
    for condition in field_filters:
        statement = statement.where(
            select(DocumentField.id)
            .where(
                DocumentField.tenant_id == membership.tenant_id,
                DocumentField.document_id == Document.id,
                condition,
            )
            .exists()
        )
    if status:
        statement = statement.where(Document.status == status)
    documents = session.scalars(statement.order_by(Document.created_at.desc()).limit(50)).all()
    return {
        "documents": documents,
        "count": session.scalar(
            select(func.count())
            .select_from(Document)
            .where(Document.tenant_id == membership.tenant_id)
        ),
        "review_count": session.scalar(
            select(func.count())
            .select_from(Issue)
            .where(Issue.tenant_id == membership.tenant_id, Issue.status == "open")
        ),
        "filters": {
            "query": query,
            "status": status,
            "currency": currency,
            "date_from": date_from,
            "date_to": date_to,
            "amount_min": amount_min,
            "amount_max": amount_max,
        },
    }


@app.get("/")
def root(request: Request):
    return RedirectResponse("/portal" if request.session.get("membership_id") else "/login")


@app.get("/portal", response_class=HTMLResponse)
def portal(
    request: Request,
    q: str = "",
    status: str = "",
    currency: str = "",
    date_from: date | None = None,
    date_to: date | None = None,
    amount_min: Decimal | None = None,
    amount_max: Decimal | None = None,
    value: tuple[Session, Membership] = Depends(context),
):
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {
            **dashboard_data(
                *value, q, status, currency, date_from, date_to, amount_min, amount_max
            ),
            "mode": "portal",
            "membership": value[1],
        },
    )


@app.get("/console", response_class=HTMLResponse)
def console(
    request: Request,
    value: tuple[Session, Membership] = Depends(require("operator", "reviewer", "system_admin")),
):
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {**dashboard_data(*value), "mode": "console", "membership": value[1]},
    )


@app.post("/batches")
async def upload_batch(
    name: str = Form(),
    files: list[UploadFile] = File(),
    value: tuple[Session, Membership] = Depends(
        require("submitter", "tenant_admin", "operator", "reviewer", "system_admin")
    ),
):
    session, membership = value
    if len(files) > 100:
        raise HTTPException(400, "Maximum 100 files per batch")
    batch = Batch(
        tenant_id=membership.tenant_id, name=name, total_files=len(files), created_by=membership.id
    )
    session.add(batch)
    session.flush()
    for upload in files:
        content = await upload.read()
        try:
            validate_upload(upload.content_type or "", content)
            stored = storage.put(str(membership.tenant_id), content)
            if session.scalar(
                select(StoredFile).where(
                    StoredFile.tenant_id == membership.tenant_id, StoredFile.sha256 == stored.sha256
                )
            ):
                raise ValueError("Duplicate file in this tenant")
            file = StoredFile(
                tenant_id=membership.tenant_id,
                storage_key=stored.key,
                original_filename=upload.filename or "document",
                content_type=upload.content_type or "application/octet-stream",
                byte_size=stored.size,
                sha256=stored.sha256,
            )
            session.add(file)
            session.flush()
            document = Document(
                tenant_id=membership.tenant_id,
                batch_id=batch.id,
                original_file_id=file.id,
                status="processing",
            )
            session.add(document)
            session.flush()
            session.add(Job(tenant_id=membership.tenant_id, document_id=document.id))
        except ValueError as exc:
            session.rollback()
            raise HTTPException(400, str(exc)) from exc
    session.add(
        AuditLog(
            tenant_id=membership.tenant_id,
            actor_membership_id=membership.id,
            action="batch.uploaded",
            resource_type="batch",
            resource_id=batch.id,
            metadata_json={"file_count": len(files)},
        )
    )
    session.commit()
    return RedirectResponse("/portal", 303)


@app.get("/documents/{document_id}", response_class=HTMLResponse)
def document_detail(
    request: Request, document_id: uuid.UUID, value: tuple[Session, Membership] = Depends(context)
):
    session, membership = value
    document = session.scalar(
        select(Document).where(
            Document.id == document_id, Document.tenant_id == membership.tenant_id
        )
    )
    if not document:
        raise HTTPException(404)
    fields = session.scalars(
        select(DocumentField).where(DocumentField.document_id == document.id)
    ).all()
    issues = session.scalars(select(Issue).where(Issue.document_id == document.id)).all()
    field_ids = [field.id for field in fields]
    revisions = (
        session.scalars(
            select(FieldRevision)
            .where(
                FieldRevision.tenant_id == membership.tenant_id,
                FieldRevision.field_id.in_(field_ids),
            )
            .order_by(FieldRevision.created_at.desc())
        ).all()
        if field_ids
        else []
    )
    source_token = signed_download_token(
        str(document.original_file_id), str(membership.tenant_id), settings.session_secret
    )
    return templates.TemplateResponse(
        request,
        "detail.html",
        {
            "document": document,
            "fields": fields,
            "issues": issues,
            "revisions": revisions,
            "source_token": source_token,
            "membership": membership,
        },
    )


def field_value(field: DocumentField) -> dict[str, str | None]:
    return {
        "text": field.normalized_text,
        "decimal": str(field.normalized_decimal) if field.normalized_decimal is not None else None,
        "date": field.normalized_date.isoformat() if field.normalized_date else None,
        "review_status": field.review_status,
    }


@app.post("/documents/{document_id}/fields/{field_id}")
def revise_field(
    document_id: uuid.UUID,
    field_id: uuid.UUID,
    normalized_value: str = Form(),
    reason: str = Form(min_length=3),
    value: tuple[Session, Membership] = Depends(require("operator", "reviewer", "system_admin")),
):
    session, membership = value
    field = session.scalar(
        select(DocumentField)
        .join(Document, Document.id == DocumentField.document_id)
        .where(
            DocumentField.id == field_id,
            DocumentField.document_id == document_id,
            DocumentField.tenant_id == membership.tenant_id,
            Document.tenant_id == membership.tenant_id,
        )
    )
    if not field:
        raise HTTPException(404)
    previous = field_value(field)
    field.normalized_text = None
    field.normalized_decimal = None
    field.normalized_date = None
    try:
        decimal_fields = {
            "subtotal",
            "discount",
            "tax",
            "surcharge",
            "total",
            "quantity",
            "unit_price",
            "line_total",
        }
        if field.field_key in decimal_fields:
            field.normalized_decimal = Decimal(normalized_value) if normalized_value else None
        elif field.field_key in {"invoice_date", "due_date"}:
            field.normalized_date = (
                date.fromisoformat(normalized_value) if normalized_value else None
            )
        else:
            field.normalized_text = normalized_value or None
    except (InvalidOperation, ValueError) as exc:
        raise HTTPException(400, "Value does not match the field type") from exc
    field.review_status = "corrected"
    revision = FieldRevision(
        tenant_id=membership.tenant_id,
        field_id=field.id,
        previous_value=previous,
        final_value=field_value(field),
        reason=reason,
        actor_membership_id=membership.id,
    )
    session.add(revision)
    session.add(
        AuditLog(
            tenant_id=membership.tenant_id,
            actor_membership_id=membership.id,
            action="field.corrected",
            resource_type="document_field",
            resource_id=field.id,
            metadata_json={"reason": reason},
        )
    )
    session.commit()
    return RedirectResponse(f"/documents/{document_id}", 303)


@app.post("/documents/{document_id}/issues/{issue_id}/resolve")
def resolve_issue(
    document_id: uuid.UUID,
    issue_id: uuid.UUID,
    resolution_note: str = Form(min_length=3),
    value: tuple[Session, Membership] = Depends(
        require("tenant_admin", "reviewer", "system_admin")
    ),
):
    session, membership = value
    issue = session.scalar(
        select(Issue).where(
            Issue.id == issue_id,
            Issue.document_id == document_id,
            Issue.tenant_id == membership.tenant_id,
        )
    )
    if not issue:
        raise HTTPException(404)
    issue.status = "resolved"
    issue.resolution_note = resolution_note
    session.add(
        AuditLog(
            tenant_id=membership.tenant_id,
            actor_membership_id=membership.id,
            action="issue.resolved",
            resource_type="validation_issue",
            resource_id=issue.id,
            metadata_json={"resolution_note": resolution_note},
        )
    )
    session.commit()
    return RedirectResponse(f"/documents/{document_id}", 303)


@app.get("/files/{file_id}/download")
def download_source(
    file_id: uuid.UUID,
    token: str,
    value: tuple[Session, Membership] = Depends(context),
):
    session, membership = value
    payload = verify_download_token(
        token, settings.session_secret, settings.download_token_ttl_seconds
    )
    tenant_mismatch = payload and payload["tenant_id"] != str(membership.tenant_id)
    if not payload or payload["file_id"] != str(file_id) or tenant_mismatch:
        raise HTTPException(403, "Download link is invalid or expired")
    file = session.scalar(
        select(StoredFile).where(
            StoredFile.id == file_id, StoredFile.tenant_id == membership.tenant_id
        )
    )
    if not file:
        raise HTTPException(404)
    return Response(
        storage.read(file.storage_key),
        media_type=file.content_type,
        headers={"Content-Disposition": f'inline; filename="{file.original_filename}"'},
    )


@app.post("/documents/{document_id}/confirm")
def confirm_document(
    document_id: uuid.UUID,
    value: tuple[Session, Membership] = Depends(
        require("tenant_admin", "reviewer", "system_admin")
    ),
):
    session, membership = value
    document = session.scalar(
        select(Document).where(
            Document.id == document_id, Document.tenant_id == membership.tenant_id
        )
    )
    if not document:
        raise HTTPException(404)
    blockers = session.scalar(
        select(func.count())
        .select_from(Issue)
        .where(
            Issue.document_id == document_id, Issue.severity == "blocking", Issue.status == "open"
        )
    )
    if blockers:
        raise HTTPException(409, "Resolve blocking issues first")
    document.status = "confirmed"
    session.add(
        AuditLog(
            tenant_id=membership.tenant_id,
            actor_membership_id=membership.id,
            action="document.confirmed",
            resource_type="document",
            resource_id=document.id,
        )
    )
    session.commit()
    return RedirectResponse(f"/documents/{document_id}", 303)


@app.post("/exports")
def create_export(
    value: tuple[Session, Membership] = Depends(require("tenant_admin", "system_admin")),
):
    session, membership = value
    content = csv_export(session, membership.tenant_id)
    stored = storage.put(str(membership.tenant_id), content)
    file = StoredFile(
        tenant_id=membership.tenant_id,
        storage_key=stored.key,
        original_filename="invoice-export.csv",
        content_type="text/csv",
        byte_size=stored.size,
        sha256=stored.sha256,
    )
    session.add(file)
    session.flush()
    export = ExportJob(
        tenant_id=membership.tenant_id,
        status="completed",
        filters={"status": "confirmed"},
        record_count=max(content.count(b"\n") - 1, 0),
        output_file_id=file.id,
        created_by=membership.id,
    )
    session.add(export)
    session.add(
        AuditLog(
            tenant_id=membership.tenant_id,
            actor_membership_id=membership.id,
            action="export.created",
            resource_type="export",
            resource_id=export.id,
        )
    )
    session.commit()
    return RedirectResponse(f"/exports/{export.id}/download", 303)


@app.get("/exports/{export_id}/download")
def download_export(
    export_id: uuid.UUID,
    value: tuple[Session, Membership] = Depends(require("tenant_admin", "system_admin")),
):
    session, membership = value
    export = session.scalar(
        select(ExportJob).where(
            ExportJob.id == export_id, ExportJob.tenant_id == membership.tenant_id
        )
    )
    if not export or not export.output_file_id:
        raise HTTPException(404)
    file = session.get(StoredFile, export.output_file_id)
    return Response(
        storage.read(file.storage_key),
        media_type=file.content_type,
        headers={"Content-Disposition": f'attachment; filename="{file.original_filename}"'},
    )
