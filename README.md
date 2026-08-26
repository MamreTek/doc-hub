# Document Hub

Multi-tenant document recognition, review, search, and export MVP. Invoice recognition is the core workflow; logistics document matching is an optional extension and is disabled by default.

## Stack

- Python 3.12, FastAPI, SQLAlchemy 2, Alembic
- PostgreSQL 16 with row-level security
- Server-rendered customer portal and operations Console
- PostgreSQL-backed background jobs
- Docker Compose single-server deployment

## Local deployment

```bash
cp .env.example .env
# Set secure POSTGRES_PASSWORD, SESSION_SECRET, and bootstrap credentials.
docker compose config
docker compose build
docker compose up -d
docker compose ps
```

Open `http://localhost:8000/login` and sign in with the configured bootstrap account.

## Development

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e '.[dev]'
./scripts/lint.sh
./scripts/test.sh
```

## Tenant isolation

Each authenticated request derives the membership and tenant on the server and executes `SET LOCAL app.tenant_id` inside the database transaction. Tenant-owned tables use PostgreSQL RLS. Resource queries also include `tenant_id` so authorization does not rely on RLS alone.

Use a separate migration/maintenance database role for cross-tenant operations. Never accept `tenant_id` from a request body as authorization context.

## Files and extraction

Development stores immutable files in a Docker volume through `LocalStorage`. The storage boundary is intentionally small so an S3-compatible implementation can replace it later. The committed fake extraction provider is deterministic and uses synthetic fixtures only; no customer files or provider credentials belong in the repository.

Authenticated source-file links use tenant-bound, time-limited signatures. The default lifetime is five minutes and can be changed with `DOWNLOAD_TOKEN_TTL_SECONDS`.

### PaddleOCR

Set `EXTRACTION_PROVIDER=paddleocr` to enable the local CPU OCR worker. Native PDFs are parsed with `pypdf` first; PaddleOCR runs only for images and PDFs without enough embedded text. Configure the recognition model language with `OCR_LANGUAGE` (for example `en`, `fr`, `de`, `es`, `japan`, or `ch`). The first OCR job downloads model files into the persistent `paddle-models` volume, so it is slower than subsequent jobs and requires network access.

The dedicated worker image contains PaddlePaddle and PaddleOCR; the Web image remains small. OCR text is mapped with deterministic invoice rules, and unrecognized required fields create blocking review issues instead of invented values. Keep `EXTRACTION_PROVIDER=fake` for deterministic offline tests.

## Review and search

The portal filters documents by invoice/party/reference text, status, currency, invoice date, and total range. Operators and reviewers can correct typed fields with a required reason; every correction preserves the previous and final normalized values, actor, and timestamp in append-only field revision records. Authorized reviewers resolve blocking issues before confirmation.

## Application menus

The customer portal provides dedicated Home, Upload, My Documents, Confirmations, and role-gated Export History pages. The operations Console provides All Documents, Classification Queue, Recognition Review, Document Relationships, Exports, Document Types, and Settings & Audit pages. Navigation items are rendered only for roles that can access their endpoints; optional logistics-specific menus remain hidden.

## Operations

- Migrations: `docker compose run --rm web alembic upgrade head`
- Backup: `./scripts/backup.sh`
- Restore drill: create a fresh database, run `pg_restore`, start Web/worker, and verify health plus synthetic records.
- Worker retries are recorded in `processing_jobs`; failed jobs retain a sanitized exception type.
- Tenant file retention is configured in `tenants.data_retention_days`; production deletion jobs must audit outcomes.
- Upgrade: back up, pull the reviewed release, build images, run migrations, then restart services and check `/health/ready`.

## Requirement

Implementation tracks [GitHub issue #1](https://github.com/MamreTek/doc-hub/issues/1) and `/home/anolis/project/MamreTek/requirements/doc-hub/REQ-001-doc-hub-mvp/plan.md`.
