# Deployment

This guide describes the repository's production-oriented Docker Compose topology. It is intended as a deployment example for the Learnify demo, not a zero-configuration local stack. It expects private PostgreSQL and OpenSearch services plus configured S3/CloudFront and SMTP. For local development, follow the [README setup](../README.md#run-locally).

## Services and requirements

Compose runs the Django ASGI API, Nginx, a Celery worker, Celery beat, and Redis. The API image runs Daphne. PostgreSQL and OpenSearch should be supplied as private services (for example, RDS and a private OpenSearch domain); S3 and CloudFront handle uploaded media and lecture delivery.

Before starting, configure a production `.env` based on `.env.docker.example`. Set a unique `SECRET_KEY`, production `ALLOWED_HOSTS`, frontend CORS and CSRF origins, database credentials, OpenSearch endpoint and credentials, S3 bucket/region/CloudFront domain, and SMTP settings. Do not commit `.env`. Production settings require S3/CloudFront, email, Redis, OpenSearch, and explicit allowed hosts.

## Start with Docker Compose

For a first-time deployment, install Docker Engine and the Compose plugin on the host, then:

```bash
git clone <repository-url>
cd e-learning-backend
cp .env.docker.example .env
# Edit .env with strong secrets and real service endpoints.
docker compose up -d --build
docker compose run --rm api python manage.py reindex_courses
docker compose exec api python manage.py createsuperuser
docker compose ps
```

The API container waits for PostgreSQL, applies migrations, and collects static files before starting. Seed data is disabled in Compose; provision the initial administrator deliberately. The API is available through Nginx on port 80. The API container itself is not published directly.

For deployments using managed Redis, point `REDIS_URL` and `CELERY_BROKER_URL` at the managed service and remove or disable the local Redis service. Keep PostgreSQL, Redis, and OpenSearch private and use TLS/authentication where supported.

## EC2 network layout

For the documented EC2 arrangement, put an HTTPS load balancer in front of Nginx on port 80. Configure its health check path as `/healthz`. Restrict the EC2 security group so that only the load balancer can reach the instance; do not expose the API, Redis, or database ports publicly. Redis in Compose binds to loopback. Use a secrets manager or protected deployment environment for credentials where available.

## Course search

Production course catalog search uses OpenSearch. TLS certificate verification is enabled by default. Before serving traffic, run `python manage.py reindex_courses` with production settings and database access. This creates the configured index and indexes existing courses. Course and related category, tag, and instructor changes are synchronized after database commits. Development and test settings use database search instead.

## S3 media and CloudFront

Course/category thumbnails and profile images are uploaded by the API to S3 under `course/`, `category/`, and `avatars/`. Django media storage uses the same bucket. Configure `AWS_STORAGE_BUCKET_NAME`, `AWS_REGION`, and `CLOUDFRONT_DOMAIN`. Keep the bucket private and grant CloudFront read access with Origin Access Control (OAC).

Give the API role only the required S3 actions and bucket/prefix access. Lecture multipart uploads require object write access and multipart create, list-parts, complete, and abort operations; media storage and resource delivery also need the applicable object read/write operations. Configure bucket CORS for the intended frontend origin and `PUT`, and expose the `ETag` header for multipart uploads. Add an S3 lifecycle rule to abort incomplete multipart uploads.

## Lecture video and resource delivery

Lecture videos upload directly from the browser to a private S3 bucket using multipart uploads:

1. `POST /api/v1/lecture/uploads/multipart/` with `filename`, `content_type`, and `size`. The response includes `key`, `upload_id`, and `part_size` (16 MiB by default).
2. Split the file into parts of `part_size`. For each part, `PUT` `key`, `upload_id`, and `part_number` to the API to obtain a short-lived S3 URL. Upload the bytes to that URL and retain the returned ETag.
3. `PATCH` the API with `key`, `upload_id`, and `parts: [{"ETag", "PartNumber"}]` to complete the upload. `DELETE` with `key` and `upload_id` aborts an abandoned upload.
4. Create or update a lecture with the returned key as `source`. Lecture responses include `playback_url`, the expected HLS playlist on CloudFront.

Connect S3 object-created events for `source/` to AWS Elemental MediaConvert or an equivalent transcoder. Configure HLS output at `hls/<upload-token>/master.m3u8`, where `<upload-token>` is the third component of the source key, and serve `hls/` through CloudFront. Transcoding runs outside the API and database containers; the playlist may return 404 until processing finishes.

For PDFs, documents, ZIP archives, and other lecture resources, include `"kind": "resource"` in the multipart initiation request. Resource uploads accept any content type and use `MAX_LECTURE_RESOURCE_SIZE` (1 GiB by default). Store the returned key in lecture `resources` data with filename, content type, and size. Authenticated clients can request `GET /api/v1/lecture/resources/download-url/?key=<resource-key>` for a short-lived download URL.
