import hashlib
import json

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from rest_framework.exceptions import APIException
from rest_framework.response import Response

from apps.core.models import RequestIdempotency


class IdempotencyConflict(APIException):
    status_code = 409
    default_detail = "Idempotency-Key was already used with a different request."
    default_code = "idempotency_key_conflict"


def _normalize(value):
    if hasattr(value, "read") and hasattr(value, "name"):
        stream = value
        try:
            position = stream.tell()
        except (AttributeError, OSError):
            position = None
        digest = hashlib.sha256()
        try:
            stream.seek(0)
        except (AttributeError, OSError):
            pass
        for chunk in (
            stream.chunks()
            if hasattr(stream, "chunks")
            else iter(lambda: stream.read(1024 * 1024), b"")
        ):
            digest.update(chunk)
        if position is not None:
            stream.seek(position)
        return {"file": value.name, "size": value.size, "sha256": digest.hexdigest()}
    if hasattr(value, "lists"):
        return {
            key: [_normalize(item) for item in values]
            for key, values in sorted(value.lists())
        }
    if isinstance(value, dict):
        return {str(key): _normalize(item) for key, item in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [_normalize(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def request_fingerprint(data):
    encoded = json.dumps(_normalize(data), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _replay(request, *, scope, key, fingerprint, resource_model):
    record = RequestIdempotency.objects.filter(
        user=request.user, scope=scope, key=key
    ).first()
    if record is None:
        return None
    if record.request_hash != fingerprint:
        raise IdempotencyConflict()
    if record.resource_type != resource_model._meta.label_lower:
        raise IdempotencyConflict()
    instance = resource_model.objects.filter(pk=record.resource_id).first()
    if instance is None:
        raise IdempotencyConflict(
            "The resource for this idempotency key no longer exists."
        )
    if (
        hasattr(instance, "instructor_id")
        and not request.user.is_admin
        and instance.instructor_id != request.user.pk
    ):
        raise IdempotencyConflict("You no longer have access to this resource.")
    response = Response(record.response_body, status=record.response_status)
    response["Idempotency-Replayed"] = "true"
    return response


def idempotent_mutation(request, *, scope, resource_model, create_response):
    key = request.headers.get("Idempotency-Key")
    if not key:
        return create_response()
    if len(key) > 255:
        raise IdempotencyConflict("Idempotency-Key must be 255 characters or fewer.")
    fingerprint = request_fingerprint(
        {"method": request.method, "path": request.path, "data": request.data}
    )
    try:
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=request.user.pk)
            replay = _replay(
                request,
                scope=scope,
                key=key,
                fingerprint=fingerprint,
                resource_model=resource_model,
            )
            if replay:
                return replay
            response = create_response()
            RequestIdempotency.objects.create(
                user=request.user,
                scope=scope,
                key=key,
                request_hash=fingerprint,
                resource_type=resource_model._meta.label_lower,
                resource_id=response.data["id"],
                response_status=response.status_code,
                response_body=response.data,
            )
            response["Idempotency-Replayed"] = "false"
            return response
    except IntegrityError:
        replay = _replay(
            request,
            scope=scope,
            key=key,
            fingerprint=fingerprint,
            resource_model=resource_model,
        )
        if replay:
            return replay
        raise
