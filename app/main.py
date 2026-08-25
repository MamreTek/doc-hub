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
    DocumentRelation,
    DocumentType,
    ExportJob,
    FieldRevision,
    Issue,
    Job,
    Membership,
    StoredFile,
    Tenant,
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


def workspace_response(
    request: Request,
    template_context: dict,
    page: str,
    title: str,
    description: str,
    mode: str,
    membership: Membership,
):
    return templates.TemplateResponse(
        request,
        "workspace.html",
        {
            **template_context,
            "page": page,
            "title": title,
            "description": description,
            "mode": mode,
            "membership": membership,
        },
    )


@app.get("/portal/upload", response_class=HTMLResponse)
def portal_upload(request: Request, value: tuple[Session, Membership] = Depends(context)):
    return workspace_response(
        request,
        {},
        "upload",
        "Upload documents",
        "Create a batch of PDF, JPG, or PNG invoices for asynchronous processing.",
        "portal",
        value[1],
    )


@app.get("/portal/documents", response_class=HTMLResponse)
def portal_documents(request: Request, value: tuple[Session, Membership] = Depends(context)):
    session, membership = value
    documents = session.scalars(
        select(Document)
        .where(Document.tenant_id == membership.tenant_id)
        .order_by(Document.created_at.desc())
        .limit(100)
    ).all()
    return workspace_response(
        request,
        {"documents": documents},
        "documents",
        "My documents",
        "Browse every document available to your organization.",
        "portal",
        membership,
    )


@app.get("/portal/confirmations", response_class=HTMLResponse)
def portal_confirmations(request: Request, value: tuple[Session, Membership] = Depends(context)):
    session, membership = value
    documents = session.scalars(
        select(Document)
        .where(
            Document.tenant_id == membership.tenant_id,
            Document.status.in_(["needs_review", "ready"]),
        )
        .order_by(Document.created_at.desc())
    ).all()
    return workspace_response(
        request,
        {"documents": documents},
        "confirmations",
        "Confirmations",
        "Review business decisions and confirm documents after blockers are resolved.",
        "portal",
        membership,
    )


def export_context(session: Session, membership: Membership) -> dict:
    exports = session.scalars(
        select(ExportJob)
        .where(ExportJob.tenant_id == membership.tenant_id)
        .order_by(ExportJob.created_at.desc())
    ).all()
    return {"exports": exports}


@app.get("/portal/exports", response_class=HTMLResponse)
def portal_exports(
    request: Request,
    value: tuple[Session, Membership] = Depends(require("tenant_admin", "system_admin")),
):
    return workspace_response(
        request,
        export_context(*value),
        "exports",
        "Export history",
        "Create and download immutable exports of confirmed invoices.",
        "portal",
        value[1],
    )


def console_documents_by_status(
    request: Request,
    value: tuple[Session, Membership],
    page: str,
    title: str,
    description: str,
    statuses: list[str] | None = None,
):
    session, membership = value
    statement = select(Document).where(Document.tenant_id == membership.tenant_id)
    if statuses:
        statement = statement.where(Document.status.in_(statuses))
    documents = session.scalars(statement.order_by(Document.created_at.desc()).limit(100)).all()
    template_context = {"documents": documents}
    if page == "classification":
        template_context["document_types"] = session.scalars(
            select(DocumentType)
            .where(
                DocumentType.tenant_id == membership.tenant_id,
                DocumentType.enabled.is_(True),
            )
            .order_by(DocumentType.code)
        ).all()
    return workspace_response(
        request,
        template_context,
        page,
        title,
        description,
        "console",
        membership,
    )


console_access = require("operator", "reviewer", "system_admin")


@app.get("/console/documents", response_class=HTMLResponse)
def console_documents(
    request: Request, value: tuple[Session, Membership] = Depends(console_access)
):
    return console_documents_by_status(
        request, value, "documents", "All documents", "Inspect all tenant processing records."
    )


@app.get("/console/classification", response_class=HTMLResponse)
def classification_queue(
    request: Request, value: tuple[Session, Membership] = Depends(console_access)
):
    return console_documents_by_status(
        request,
        value,
        "classification",
        "Classification queue",
        "Documents waiting for or requiring type classification.",
        ["processing", "classification_required"],
    )


@app.get("/console/review", response_class=HTMLResponse)
def recognition_review(
    request: Request, value: tuple[Session, Membership] = Depends(console_access)
):
    return console_documents_by_status(
        request,
        value,
        "review",
        "Recognition review",
        "Correct extracted fields and resolve validation findings.",
        ["needs_review", "ready"],
    )


@app.post("/console/documents/{document_id}/classify")
def classify_document(
    document_id: uuid.UUID,
    type_code: str = Form(),
    value: tuple[Session, Membership] = Depends(console_access),
):
    session, membership = value
    document = session.scalar(
        select(Document).where(
            Document.id == document_id, Document.tenant_id == membership.tenant_id
        )
    )
    document_type = session.scalar(
        select(DocumentType).where(
            DocumentType.tenant_id == membership.tenant_id,
            DocumentType.code == type_code,
            DocumentType.enabled.is_(True),
        )
    )
    if not document or not document_type:
        raise HTTPException(404)
    document.document_type_id = document_type.id
    document.predicted_type_code = document_type.code
    document.type_confidence = Decimal("1.0")
    if document.status == "classification_required":
        document.status = "needs_review"
    session.add(
        AuditLog(
            tenant_id=membership.tenant_id,
            actor_membership_id=membership.id,
            action="document.classified",
            resource_type="document",
            resource_id=document.id,
            metadata_json={"type_code": document_type.code},
        )
    )
    session.commit()
    return RedirectResponse("/console/classification", 303)


@app.get("/console/relationships", response_class=HTMLResponse)
def relationships_page(
    request: Request, value: tuple[Session, Membership] = Depends(console_access)
):
    session, membership = value
    relations = session.scalars(
        select(DocumentRelation)
        .where(DocumentRelation.tenant_id == membership.tenant_id)
        .order_by(DocumentRelation.created_at.desc())
    ).all()
    documents = session.scalars(
        select(Document)
        .where(Document.tenant_id == membership.tenant_id)
        .order_by(Document.created_at.desc())
        .limit(100)
    ).all()
    return workspace_response(
        request,
        {"relations": relations, "documents": documents},
        "relationships",
        "Document relationships",
        "Create generic links between documents without enabling logistics-specific behavior.",
        "console",
        membership,
    )


@app.post("/console/relationships")
def create_relationship(
    source_document_id: uuid.UUID = Form(),
    target_document_id: uuid.UUID = Form(),
    relation_type: str = Form(min_length=3, max_length=60),
    value: tuple[Session, Membership] = Depends(console_access),
):
    session, membership = value
    if source_document_id == target_document_id:
        raise HTTPException(400, "A document cannot relate to itself")
    document_count = session.scalar(
        select(func.count())
        .select_from(Document)
        .where(
            Document.tenant_id == membership.tenant_id,
            Document.id.in_([source_document_id, target_document_id]),
        )
    )
    if document_count != 2:
        raise HTTPException(404, "One or more documents are unavailable")
    relation = DocumentRelation(
        tenant_id=membership.tenant_id,
        source_document_id=source_document_id,
        target_document_id=target_document_id,
        relation_type=relation_type,
    )
    session.add(relation)
    session.flush()
    session.add(
        AuditLog(
            tenant_id=membership.tenant_id,
            actor_membership_id=membership.id,
            action="document.relationship_created",
            resource_type="document_relation",
            resource_id=relation.id,
        )
    )
    session.commit()
    return RedirectResponse("/console/relationships", 303)


@app.get("/console/exports", response_class=HTMLResponse)
def console_exports(
    request: Request,
    value: tuple[Session, Membership] = Depends(require("system_admin")),
):
    return workspace_response(
        request,
        export_context(*value),
        "exports",
        "Exports",
        "Review immutable export jobs and their result files.",
        "console",
        value[1],
    )


@app.get("/console/types", response_class=HTMLResponse)
def types_page(
    request: Request,
    value: tuple[Session, Membership] = Depends(require("system_admin")),
):
    session, membership = value
    document_types = session.scalars(
        select(DocumentType)
        .where(DocumentType.tenant_id == membership.tenant_id)
        .order_by(DocumentType.code)
    ).all()
    return workspace_response(
        request,
        {"document_types": document_types},
        "types",
        "Document types",
        "Control which document definitions are available to this tenant.",
        "console",
        membership,
    )


@app.post("/console/types/{type_id}/toggle")
def toggle_type(
    type_id: uuid.UUID,
    value: tuple[Session, Membership] = Depends(require("system_admin")),
):
    session, membership = value
    document_type = session.scalar(
        select(DocumentType).where(
            DocumentType.id == type_id, DocumentType.tenant_id == membership.tenant_id
        )
    )
    if not document_type:
        raise HTTPException(404)
    if document_type.code == "invoice" and document_type.enabled:
        raise HTTPException(409, "The core invoice type cannot be disabled")
    document_type.enabled = not document_type.enabled
    session.add(
        AuditLog(
            tenant_id=membership.tenant_id,
            actor_membership_id=membership.id,
            action="document_type.toggled",
            resource_type="document_type",
            resource_id=document_type.id,
            metadata_json={"enabled": document_type.enabled},
        )
    )
    session.commit()
    return RedirectResponse("/console/types", 303)


@app.get("/console/settings", response_class=HTMLResponse)
def settings_page(
    request: Request,
    value: tuple[Session, Membership] = Depends(require("system_admin")),
):
    session, membership = value
    tenant = session.get(Tenant, membership.tenant_id)
    audit_logs = session.scalars(
        select(AuditLog)
        .where(AuditLog.tenant_id == membership.tenant_id)
        .order_by(AuditLog.created_at.desc())
        .limit(100)
    ).all()
    return workspace_response(
        request,
        {"tenant": tenant, "audit_logs": audit_logs},
        "settings",
        "Settings & audit",
        "Manage retention and inspect append-only tenant activity.",
        "console",
        membership,
    )


@app.post("/console/settings/retention")
def update_retention(
    data_retention_days: int = Form(ge=30, le=3650),
    value: tuple[Session, Membership] = Depends(require("system_admin")),
):
    session, membership = value
    tenant = session.get(Tenant, membership.tenant_id)
    previous = tenant.data_retention_days
    tenant.data_retention_days = data_retention_days
    session.add(
        AuditLog(
            tenant_id=membership.tenant_id,
            actor_membership_id=membership.id,
            action="tenant.retention_updated",
            resource_type="tenant",
            resource_id=tenant.id,
            metadata_json={"previous": previous, "current": data_retention_days},
        )
    )
    session.commit()
    return RedirectResponse("/console/settings", 303)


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
    detail_mode = (
        "console" if membership.role in {"operator", "reviewer", "system_admin"} else "portal"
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
            "mode": detail_mode,
            "page": "review" if detail_mode == "console" else "documents",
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
