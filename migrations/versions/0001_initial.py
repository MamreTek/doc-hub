"""Initial multi-tenant document schema."""

from alembic import op

from app import models  # noqa: F401
from app.db import Base

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

TENANT_TABLES = [
    "tenant_memberships",
    "files",
    "import_batches",
    "document_types",
    "documents",
    "document_fields",
    "validation_issues",
    "processing_jobs",
    "export_jobs",
    "audit_logs",
]


def upgrade():
    bind = op.get_bind()
    Base.metadata.create_all(bind)
    op.execute(
        "CREATE OR REPLACE FUNCTION current_tenant_id() RETURNS uuid "
        "LANGUAGE sql STABLE AS $$ SELECT NULLIF("
        "current_setting('app.tenant_id', true), '')::uuid $$"
    )
    for table in TENANT_TABLES:
        op.execute(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY')
        op.execute(
            f'CREATE POLICY tenant_isolation ON "{table}" '
            "USING (tenant_id = current_tenant_id()) "
            "WITH CHECK (tenant_id = current_tenant_id())"
        )
    op.create_index(
        "idx_documents_tenant_status", "documents", ["tenant_id", "status", "created_at"]
    )
    op.create_index(
        "idx_fields_tenant_text", "document_fields", ["tenant_id", "field_key", "normalized_text"]
    )
    op.create_index("idx_jobs_queue", "processing_jobs", ["status", "created_at"])


def downgrade():
    bind = op.get_bind()
    Base.metadata.drop_all(bind)
    op.execute("DROP FUNCTION IF EXISTS current_tenant_id()")
