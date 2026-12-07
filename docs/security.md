# Security

This document describes protections implemented by the application and the deployment controls required around it. Security settings and third-party services depend on environment configuration; review them for each deployment.

## Authentication and sessions

- REST Framework requires authentication by default, but the development settings override this to `AllowAny` for easier local exploration. Production settings retain the authenticated default. JWT access and refresh tokens are configured with a 15-minute and 7-day lifetime by default; refresh tokens rotate and are blacklisted after rotation.
- Browser sign-in uses `access_token` and `refresh_token` cookies. They are HTTP-only, `SameSite=Lax`, and secure by default. Cookie-authenticated unsafe requests require CSRF protection.
- Social login is available through Google and Apple routes. Account activation and password recovery use tokenized flows.
- Use HTTPS for all deployed traffic. The production settings redirect HTTP to HTTPS and enable HSTS (one year by default, with subdomains and preload).

## Authorization and privacy

- Endpoints define role and ownership rules. Private records such as orders, transactions, wallets, enrollments, and profile data are scoped to the caller or to authorized administrative/instructor roles.
- Query filters and search parameters do not grant access outside the caller's authorized queryset.
- Instructor course ownership is the tenant-like boundary in this demo. The database and schema are shared across instructors, so separation relies on application permissions and queryset scoping rather than database row-level security or per-tenant databases. Students are independent platform users and can access courses from multiple instructors according to enrollment and resource permissions.
- Administrative operations should be available only to designated admin or superuser accounts. Provision the initial administrator through a controlled process.
- Account suspension/status middleware is applied to requests.

## Payment integrity

- Never accept a client success message as proof of payment. `/api/v1/order/success-payment/` verifies Razorpay's signature using the server-side key secret before completing a paid order.
- Keep `RAZOR_KEY_SECRET` and all provider credentials in deployment secrets; never expose them to clients, logs, or source control.
- A globally unique gateway payment ID and database transaction make repeated successful confirmations safe against duplicate financial side effects.
- Payment creation and verification endpoints have separate request throttles. Reconcile provider settlements and application ledger records operationally.

## File and media access

- Keep the S3 bucket private. Restrict the API role to the required bucket and object prefixes, and allow CloudFront access through Origin Access Control.
- Browser uploads use short-lived presigned URLs for specific multipart operations. Configure narrow S3 CORS origins and methods, expose ETags for multipart completion, and expire abandoned multipart uploads with a lifecycle policy.
- Lecture resource download URLs are short-lived and require an authenticated account. Ensure application-level ownership/enrollment rules match the intended access policy.
- Set upload size limits (`MAX_LECTURE_VIDEO_SIZE`, `MAX_LECTURE_RESOURCE_SIZE`) appropriate to the service capacity.

## Network and production configuration

- Set a unique, high-entropy `SECRET_KEY`, production-only credentials, explicit `ALLOWED_HOSTS`, and exact frontend `CORS_ALLOWED_ORIGINS`. Keep `CORS_ALLOW_ALL_ORIGINS=False` when credentials are enabled.
- Keep PostgreSQL, Redis, and OpenSearch on private networks and require authentication/TLS where supported. Do not expose internal service ports to the public internet.
- In the documented EC2 setup, expose only the load balancer publicly and restrict EC2 ingress to that load balancer. The API container is internal to Compose; Redis binds to loopback.
- Keep `.env` files out of version control. Use a secrets manager or protected deployment environment for production secrets and rotate credentials if they are exposed.
- Production requires `DEBUG=False`, configured hosts, S3/CloudFront, email, Redis, and OpenSearch. TLS verification for OpenSearch is enabled by default.

## Browser and response protections

Django security middleware is enabled. The application configures content-type sniffing protection, frame denial, and a same-origin referrer policy. Cookies use `HttpOnly`, `Secure` in production, and `SameSite` settings. CORS should allow only trusted frontend origins; CSRF trusted origins should be configured separately for deployed browser clients.

## Operational guidance

- Keep dependencies patched and review dependency updates before deployment.
- Restrict access to API documentation and Django admin in production according to operational policy.
- Avoid logging passwords, access/refresh tokens, payment signatures, presigned URLs, or sensitive personal and banking data.
- Back up PostgreSQL and validate restore procedures. Monitor authentication failures, payment verification failures, permission denials, upload activity, and provider errors.

## Audit log

`apps.audit` records security- and business-relevant actions in an append-only table, readable only by administrators through `/api/v1/audit/` and a read-only Django admin page:

- **Authentication:** successful and failed sign-ins (password, staff, Google, Apple), sign-outs, password changes (including failed attempts), password reset requests and completions, and account activation (email link or invitation).
- **User administration:** invitations and resends, admin profile edits, admin and instructor role changes (including self-service "become instructor"), suspensions and reactivations with their reason, and deletions.
- **Content moderation:** admin status changes on courses, sections, and lectures (approved, rejected, or other), with the rejection reason when set.
- **Content:** course, section, and lecture creation, edits, submissions for review, deletions, and completed lecture media uploads; category and localization changes.
- **Money:** coupon and payout bank-account changes, payment confirmations and failures, and order status changes made in Django admin.

Entries are written right after the change succeeds and inside its database transaction when it has one (payment confirmation, invitations, uploads), so a rolled-back change leaves no entry. Failed sign-ins and failed payments are recorded after the failure. Values under password, token, secret, signature, and similar keys are stored as `[redacted]`, bank account numbers keep only their last four digits, and long text is truncated to 500 characters.

- **Client IP:** set `NUM_PROXIES` to the number of trusted proxies in front of the app (for example `2` for ALB → nginx). When it is unset, the audit log records the direct peer address and ignores `X-Forwarded-For`, which clients can forge.
- **Retention:** Celery beat deletes entries older than `AUDIT_LOG_RETENTION_DAYS` (default 365) daily at 03:00; set it to `0` to keep entries indefinitely.
- **Not covered:** throttled or CSRF-rejected requests never reach the views, token refreshes are not recorded, and changes made directly in Django admin other than order status changes appear only in Django's own admin history.

## Demo data and public repositories

`scripts/seed_data.py` inserts sample admin, instructor, and student accounts for local demonstrations. The Docker entrypoint runs it only when `RUN_SEED_DATA=true`; the Compose configuration explicitly sets this to `false`. The sample instructor/student passwords are fixed in the script, and the admin password has a predictable default. These credentials are public because the repository is public. Treat every seeded account as compromised: use them only in a disposable local database, never expose a seeded environment to the internet, and do not reuse any of these passwords. For a demo deployment, create a unique administrator password and remove or disable the sample accounts before opening access.

The default development settings also disable API authentication checks for ease of local development. Do not deploy with `config.settings.development`; use production settings and review the deployment secrets and network controls in this document.
