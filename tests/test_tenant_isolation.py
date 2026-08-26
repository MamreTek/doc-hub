from pathlib import Path


def test_migration_enables_rls_and_scopes_policy():
    migration = Path("migrations/versions/0001_initial.py").read_text()
    assert "ENABLE ROW LEVEL SECURITY" in migration
    assert "tenant_id = current_tenant_id()" in migration
    for table in ("documents", "document_fields", "files", "export_jobs", "audit_logs"):
        assert f'"{table}"' in migration


def test_review_history_and_relations_use_tenant_composite_keys_and_rls():
    models = Path("app/models.py").read_text()
    migration = Path("migrations/versions/0002_review_history_relations.py").read_text()
    assert '["tenant_id", "field_id"]' in models
    assert '["tenant_id", "source_document_id"]' in models
    assert '["tenant_id", "target_document_id"]' in models
    assert 'TABLES = ["field_revisions", "document_relations"]' in migration
    assert "ENABLE ROW LEVEL SECURITY" in migration


def test_known_id_routes_always_include_authenticated_tenant_scope():
    source = Path("app/main.py").read_text()
    assert "DocumentField.tenant_id == membership.tenant_id" in source
    assert "Issue.tenant_id == membership.tenant_id" in source
    assert "StoredFile.tenant_id == membership.tenant_id" in source
    assert "ExportJob.tenant_id == membership.tenant_id" in source


def test_application_sets_transaction_local_tenant():
    source = Path("app/db.py").read_text()
    assert "set_config('app.tenant_id', :tenant_id, true)" in source
