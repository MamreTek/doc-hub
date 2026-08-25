import uuid
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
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
    Issue,
    Job,
    Membership,
    StoredFile,
    User,
)
from app.security import verify_password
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


def dashboard_data(session: Session, membership: Membership) -> dict:
    documents = session.scalars(
        select(Document)
        .where(Document.tenant_id == membership.tenant_id)
        .order_by(Document.created_at.desc())
        .limit(20)
    ).all()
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
    }


@app.get("/")
def root(request: Request):
    return RedirectResponse("/portal" if request.session.get("membership_id") else "/login")


@app.get("/portal", response_class=HTMLResponse)
def portal(request: Request, value: tuple[Session, Membership] = Depends(context)):
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {**dashboard_data(*value), "mode": "portal", "membership": value[1]},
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
    return templates.TemplateResponse(
        request,
        "detail.html",
        {"document": document, "fields": fields, "issues": issues, "membership": membership},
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
