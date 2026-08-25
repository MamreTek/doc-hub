from pathlib import Path


def test_every_sidebar_menu_has_a_real_route():
    sidebar = Path("app/templates/_sidebar.html").read_text()
    application = Path("app/main.py").read_text()
    assert 'href="#"' not in sidebar
    expected_routes = {
        "/portal/upload",
        "/portal/documents",
        "/portal/confirmations",
        "/portal/exports",
        "/console/documents",
        "/console/classification",
        "/console/review",
        "/console/relationships",
        "/console/exports",
        "/console/types",
        "/console/settings",
    }
    for route in expected_routes:
        assert f'@app.get("{route}"' in application
        assert f'href="{route}"' in sidebar


def test_admin_mutations_are_tenant_scoped_and_audited():
    application = Path("app/main.py").read_text()
    assert "DocumentType.tenant_id == membership.tenant_id" in application
    assert "DocumentRelation.tenant_id == membership.tenant_id" in application
    assert "AuditLog.tenant_id == membership.tenant_id" in application
    assert 'action="document.relationship_created"' in application
    assert 'action="document_type.toggled"' in application
    assert 'action="tenant.retention_updated"' in application
    assert 'action="document.classified"' in application
