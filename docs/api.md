# API documentation

The REST API base path is `/api/v1/`. The authoritative machine-readable schema and interactive docs are generated from the running Django application:

- OpenAPI schema: `/api/schema/`
- Swagger UI: `/api/docs/`
- ReDoc: `/api/redoc/`

In production the schema views are restricted to superusers and members of the `admin` group. Local development may use them without production deployment restrictions depending on settings. Prefer the generated schema for exact request and response fields because serializers and permissions evolve with the code.

## Authentication

The API supports bearer JWT authentication (`Authorization: Bearer <access-token>`) and browser cookie authentication. Sign-in and refresh endpoints manage HTTP-only cookies. Cookie-authenticated state-changing requests must include a valid CSRF token. Obtain a CSRF token from `GET /api/v1/auth/csrf/` where required.

Common authentication routes:

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/api/v1/auth/sign-up/` | Register an account |
| POST | `/api/v1/auth/sign-in/` | Sign in |
| POST | `/api/v1/auth/staff/sign-in/` | Staff sign in |
| POST | `/api/v1/auth/refresh/` | Rotate/refresh browser session tokens |
| POST | `/api/v1/auth/sign-out/` | Sign out |
| GET | `/api/v1/auth/csrf/` | Obtain CSRF token |
| POST | `/api/v1/auth/google/`, `/api/v1/auth/apple/` | Social login |

Account activation, invitation acceptance, password change, and password reset routes are listed in OpenAPI.

## Route groups

Most endpoints require authentication. Public catalog reads and several lookup endpoints are available without a session; writes and management routes enforce role and ownership permissions. See each operation's OpenAPI security requirements and description.

The project demonstrates shared-schema, shared-database tenancy: instructor-owned courses and operations are scoped by application permissions and ownership. Students are platform-wide users and may enroll with multiple instructors. This is not per-tenant database/schema isolation.

| Prefix | Domain |
| --- | --- |
| `/api/v1/users/` | User profile, administration, invitations, and notifications |
| `/api/v1/category/`, `/api/v1/tag/` | Course categories and tags |
| `/api/v1/course/` | Catalog, course detail, instructor course management, localizations |
| `/api/v1/section/`, `/api/v1/lecture/` | Course structure, lecture metadata, uploads and resources |
| `/api/v1/enroll/` | Learner enrollments and management |
| `/api/v1/coupon/` | Coupon validation and management |
| `/api/v1/order/` | Orders and payment initiation/confirmation |
| `/api/v1/transaction/`, `/api/v1/wallet/` | User-visible transactions, wallet overview and ledger operations |
| `/api/v1/bank/` | User bank details |
| `/api/v1/rating/` | Course ratings and instructor replies |
| `/api/v1/localization/` | Languages and countries |
| `/api/v1/dashboard/` | Admin and instructor dashboards |

Router-backed resources generally expose list/create/detail/update/delete operations according to their permission classes. The OpenAPI schema is the source for exact methods and payloads.

## Lists, filters, and errors

Paginated list responses use the configured page size (20 by default). Many list routes accept domain-specific filters, search, and ordering; available fields are described in OpenAPI. A filter narrows an already-authorized queryset and does not grant visibility to another user's records.

Validation and business-rule errors use the endpoint's documented response shape. Clients should handle standard HTTP status codes, including `400` for invalid input, `401` for missing/invalid authentication, `403` for insufficient access, `404` for absent resources, and `429` for throttling.

## Payment flow

1. Authenticated client calls `POST /api/v1/order/make-payment/` with `{"total_paid": <amount>, "course": "<course-uuid>"}`. The server creates a Razorpay order and returns its gateway order data.
2. Client completes checkout with Razorpay, then submits `POST /api/v1/order/success-payment/` with `total_paid`, `course`, and `response` containing `razorpay_order_id`, `razorpay_payment_id`, and `razorpay_signature`. The endpoint verifies the signature server-side.
3. On verified success the backend creates the order and enrollment and records wallet ledger entries. Repeating the same verified payment for the same user, course, and amount returns success without repeating side effects.

The payment endpoints are throttled. Treat amounts returned by the server and verified by gateway records as authoritative; do not grant course access based only on client-side checkout status.

## Uploads and notifications

Lecture multipart upload and resource download URL steps are documented in the [README](../README.md#s3-media-and-lecture-video-delivery). Notification list/read routes are `GET /api/v1/users/me/notifications/` and `POST /api/v1/users/me/notifications/<id>/read/`. The notification WebSocket is `/ws/notifications/` and authenticates with the access token cookie.
