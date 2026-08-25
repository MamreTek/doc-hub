from pathlib import Path


def test_migration_enables_rls_and_scopes_policy():
    migration = Path("migrations/versions/0001_initial.py").read_text()
    assert "ENABLE ROW LEVEL SECURITY" in migration
    assert "tenant_id = current_tenant_id()" in migration
    for table in ("documents", "document_fields", "files", "export_jobs", "audit_logs"):
        assert f'"{table}"' in migration


def test_application_sets_transaction_local_tenant():
    source = Path("app/db.py").read_text()
    assert "set_config('app.tenant_id', :tenant_id, true)" in source
