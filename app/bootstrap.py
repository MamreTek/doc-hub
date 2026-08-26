from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.models import DocumentType, Membership, Tenant, User
from app.security import hash_password


def bootstrap() -> None:
    with SessionLocal.begin() as session:
        if session.scalar(select(User).where(User.email == settings.bootstrap_email.lower())):
            return
        tenant = Tenant(slug="demo", name=settings.bootstrap_tenant)
        user = User(
            email=settings.bootstrap_email.lower(),
            display_name="System Administrator",
            password_hash=hash_password(settings.bootstrap_password),
        )
        session.add_all([tenant, user])
        session.flush()
        session.add(Membership(tenant_id=tenant.id, user_id=user.id, role="system_admin"))
        session.add_all(
            [
                DocumentType(
                    tenant_id=tenant.id,
                    code="invoice",
                    display_name="Invoice",
                    extension_package="core",
                    enabled=True,
                ),
                DocumentType(
                    tenant_id=tenant.id,
                    code="other",
                    display_name="Other",
                    extension_package="core",
                    enabled=True,
                ),
                DocumentType(
                    tenant_id=tenant.id,
                    code="waybill",
                    display_name="Waybill",
                    extension_package="logistics",
                    enabled=False,
                ),
                DocumentType(
                    tenant_id=tenant.id,
                    code="packing_list",
                    display_name="Packing List",
                    extension_package="logistics",
                    enabled=False,
                ),
            ]
        )


if __name__ == "__main__":
    bootstrap()
