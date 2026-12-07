# Architecture

The backend is a modular Django application. Each domain app owns its models, serializers, views, and service/repository logic. The HTTP API is mounted under `/api/v1/`; WebSocket notifications are served by the ASGI application.

## Shared-schema multi-tenant model

This demo uses one PostgreSQL database and one shared schema for all instructors and students. An instructor is the tenant-like owner of courses and related instructor-managed resources. Ownership is represented through ordinary relational foreign keys and enforced by application permissions and queryset scoping. A student is an independent platform user who can enroll in courses belonging to different instructors; students are not isolated tenants.

This is logical, application-level separation, not database-enforced tenant isolation. There are no per-instructor databases or schemas, and the application does not attach a tenant identifier to every row. Any production adaptation should review every read/write path and background job for correct ownership scope before relying on stronger tenant isolation guarantees.

## Component and deployment view

```mermaid
flowchart LR
    Client[Web or mobile client]
    LB[HTTPS load balancer]
    Nginx[Nginx reverse proxy]
    API[Django REST API\nDaphne / ASGI]
    DB[(PostgreSQL)]
    Redis[(Redis)]
    Worker[Celery worker]
    Beat[Celery beat]
    Search[(OpenSearch)]
    S3[(Private S3 bucket)]
    CDN[CloudFront]
    Razorpay[Razorpay]
    Transcode[MediaConvert or equivalent]

    Client -->|HTTPS / WSS| LB --> Nginx
    Nginx -->|HTTP / WebSocket| API
    API --> DB
    API --> Redis
    API --> Search
    API -->|Create and verify payment| Razorpay
    API -->|Presigned multipart operations| S3
    Client -->|Video parts to presigned URLs| S3
    S3 -->|source object event| Transcode
    Transcode -->|HLS output| S3
    CDN --> S3
    Client -->|Media and HLS| CDN
    API -->|Queue background jobs| Redis
    Redis --> Worker
    Beat --> Redis
    Worker --> DB
    Worker -->|Email and scheduled jobs| External[Email and other providers]
    API -->|Notifications| Redis
    Redis -->|Channels layer| API
```

In the provided Compose deployment, the API, Nginx, Celery worker, Celery beat, and Redis run as separate containers. PostgreSQL and OpenSearch are expected to be private managed services in production. S3 events trigger video transcoding outside the application containers.

## Application domains

- **Identity:** authentication, profiles, invitations, and notifications.
- **Learning catalog:** categories, localized courses, sections, lectures, and ratings.
- **Access and commerce:** enrollments, coupons, orders, Razorpay verification, wallets, and transaction ledger.
- **Operations:** dashboards, bank details, localization, search indexing, and background tasks.

Views expose the REST contract, serializers validate and shape input/output, services coordinate business rules, and repositories encapsulate common data access. Payment completion coordinates order creation, enrollment, and wallet ledger entries in a database transaction.

## Main flows

### Course discovery and learning

Clients query the catalog through the course API. Development/test search uses database filters; production uses OpenSearch, which is populated by `python manage.py reindex_courses` and synchronized after course-related commits. Course sections and lectures are stored in PostgreSQL. Lecture media is delivered through CloudFront.

### Payments and enrollment

An authenticated learner requests a Razorpay order. After checkout, the client submits the gateway order ID, payment ID, and signature. The API verifies the signature with Razorpay, then atomically creates the successful order, enrollment, and ledger entries. Notifications are queued after the database transaction commits. A unique gateway payment ID protects against duplicate confirmation side effects.

### Lecture uploads

The API authorizes an instructor and creates an S3 multipart upload, returning a key and upload ID. The browser obtains short-lived presigned URLs and uploads bytes directly to S3. The API completes or aborts the upload. Source videos are transcoded to HLS by an external worker and served through CloudFront; resource files use short-lived download URLs.

### Notifications and background work

The API publishes asynchronous email/background jobs through Celery and Redis. Django Channels uses Redis for WebSocket notification delivery. Celery beat schedules recurring work.
