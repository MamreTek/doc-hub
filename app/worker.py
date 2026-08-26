import time

from app.config import settings
from app.db import SessionLocal, set_tenant
from app.models import Document
from app.services import claim_job, process_document
from app.storage import LocalStorage


def run() -> None:
    storage = LocalStorage(settings.storage_root)
    while True:
        with SessionLocal.begin() as session:
            job = claim_job(session)
            if job:
                set_tenant(session, str(job.tenant_id))
                try:
                    process_document(session, session.get(Document, job.document_id), storage)
                    job.status = "succeeded"
                except Exception as exc:  # worker boundary records sanitized type only
                    job.status = "failed"
                    job.error_message = type(exc).__name__
        if not job:
            time.sleep(2)


if __name__ == "__main__":
    run()
