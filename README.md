# Learnify — Multi-Tenant E-learning SaaS Demo

Demo Django REST API for a multi-tenant-style e-learning SaaS platform. Instructors act as independent course owners in a shared application, while students can discover and enroll in courses across instructors. The project demonstrates how those roles and ownership boundaries can be implemented with one shared database and schema.

This is a shared-schema, shared-database demo: it does not provision a separate database or schema per instructor. Instructor-owned courses and related operations are scoped in application logic. Students are platform users, not tenants; they may interact with courses from multiple instructors.

## Documentation

- [Architecture](docs/architecture.md): application components, data flow, and deployment diagram.
- [Security](docs/security.md): authentication, authorization, payment, upload, and production security practices.
- [API reference](docs/api.md): route groups, common conventions, payment flow, and links to generated OpenAPI docs.
- [Deployment](docs/deployment.md): Docker Compose, EC2, OpenSearch, S3 media, and lecture video delivery.

## Technology

- Python 3.12 and Django REST Framework
- PostgreSQL for application data
- Redis for cache, Celery tasks, and Django Channels
- OpenSearch for production course catalog search
- S3 and CloudFront for media and lecture content
- Razorpay for course payments
- Daphne/ASGI for HTTP and WebSocket traffic; Celery worker and beat for background work

## Run locally

```bash
git clone <repository-url>
cd e-learning-backend
```

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and Python 3.12, then create the project environment and install the locked development dependencies:

```bash
uv python install 3.12
uv venv --python 3.12
uv sync --frozen --dev
```

The virtual environment is created at `.venv/` and is intentionally excluded from Git. `uv sync` installs the exact versions in `uv.lock`.

Copy `.env.example` to `.env` and configure the local database and external-service credentials as needed. Run Django commands and tools through `uv run` so they use the project environment:

```bash
uv run python manage.py migrate
uv run python manage.py runserver
uv run pytest
uv run pre-commit run --all-files
```

The development settings use PostgreSQL, so start a local PostgreSQL instance and set `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, and `DB_PORT` in `.env` before migrating. Redis, S3, CloudFront, OpenSearch, and Razorpay are needed only for the features that use them; configure their values to try those integrations. Development settings use the console email backend unless SMTP is configured.

To populate a disposable local database with sample admin, instructor, and student accounts, run:

```bash
uv run python scripts/seed_data.py
```

The script is idempotent and creates demo accounts with predictable credentials (the admin password can be overridden with `SEED_ADMIN_PASSWORD`). It is for local/demo use only. Never enable it in a public or production deployment, and never reuse its credentials. See [Security](docs/security.md#demo-data-and-public-repositories).

For the production-style Docker Compose topology and its required external services, see [Deployment](docs/deployment.md). The included Compose file is not a cloud-service-free local stack.

## API docs and schema

With the application running, browse the generated OpenAPI documentation at `/api/docs/` (Swagger UI) or `/api/redoc/` (ReDoc). The schema is available at `/api/schema/`. In production, schema endpoints are restricted to superusers and members of the `admin` group. See [API documentation](docs/api.md) for route groups and examples.

## In-app notifications

Notification records are available at `GET /api/v1/users/me/notifications/`. Mark one as read with `POST /api/v1/users/me/notifications/<id>/read/`. Authenticated clients can receive new notifications over `ws(s)://<host>/ws/notifications/`; the websocket uses the `access_token` cookie and sends messages shaped as `{"type":"notification","data":{...}}`. Run the ASGI application (`config.asgi:application`) and configure Redis for the Channels layer in deployed environments.

## CI

GitHub Actions uses Python 3.12, creates the same `.venv`, and installs dependencies with `uv sync --frozen --dev`. Keep `uv.lock` committed and regenerate it after dependency changes with `uv lock`.
