from collections.abc import Generator

from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings


class Base(DeclarativeBase):
    pass


engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


def session_scope() -> Generator[Session, None, None]:
    with SessionLocal() as session:
        yield session


def set_tenant(session: Session, tenant_id: str) -> None:
    session.execute(
        text("select set_config('app.tenant_id', :tenant_id, true)"), {"tenant_id": tenant_id}
    )
