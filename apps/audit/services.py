"""Record audit events.

Call ``record_event`` after a change succeeds, inside the same database
transaction as the change, so a rolled-back change leaves no audit entry.
Failed attempts that must be kept (such as failed sign-ins) are recorded
outside any transaction.
"""

import contextvars
import ipaddress
from collections.abc import Iterable, Mapping
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

from django.conf import settings
from django.db import models
from django.db.models.fields.files import FieldFile
from django.utils import timezone
from rest_framework.settings import api_settings

from .models import AuditLog, AuditOutcome, category_for

REDACTED = "[redacted]"
MAX_TEXT_LENGTH = 500
SENSITIVE_SUBSTRINGS = (
    "password",
    "token",
    "secret",
    "signature",
    "authorization",
    "cookie",
    "api_key",
    "private_key",
)
SENSITIVE_WORDS = {"otp", "pin", "cvv"}
MASKED_SUBSTRINGS = ("account_number",)

_current_request = contextvars.ContextVar("audit_current_request", default=None)


def set_current_request(request):
    return _current_request.set(request)


def reset_current_request(token):
    _current_request.reset(token)


def get_current_request():
    return _current_request.get()


def record_event(
    action,
    *,
    target=None,
    target_type="",
    target_id="",
    target_label="",
    changes=None,
    metadata=None,
    outcome=AuditOutcome.SUCCESS,
    actor=None,
    actor_label=None,
    request=None,
):
    """Store one audit entry and return it.

    The actor, IP address and user agent default to the current request.
    Values under sensitive keys are redacted and long text is truncated.
    """
    request = request if request is not None else get_current_request()
    if actor is None and request is not None:
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            actor = user
    if target is not None:
        target_type = target_type or target._meta.model_name
        target_id = target_id or str(target.pk)
        target_label = target_label or str(target)
    if actor_label is None:
        actor_label = actor_display(actor, request)
    return AuditLog.objects.create(
        category=category_for(str(action)),
        action=action,
        outcome=outcome,
        actor=actor,
        actor_label=actor_label[:255],
        actor_role=actor_role(actor),
        target_type=target_type,
        target_id=str(target_id)[:64],
        target_label=str(target_label)[:255],
        changes=sanitize(changes or {}),
        metadata=sanitize(metadata or {}),
        ip_address=client_ip(request),
        user_agent=_meta(request, "HTTP_USER_AGENT")[:255],
    )


def record_created(action, instance, fields: Iterable[str], **details):
    """Record a creation with the initial value of each submitted field."""
    changes = diff({}, snapshot(instance, fields))
    return record_event(action, target=instance, changes=changes, **details)


def record_changes(action, instance, before: Mapping, **details):
    """Record an update if any field in ``before`` changed; else record nothing."""
    changes = diff(before, snapshot(instance, before))
    if not changes:
        return None
    return record_event(action, target=instance, changes=changes, **details)


def snapshot(instance, fields: Iterable[str]) -> dict:
    """Return the current values of ``fields`` in comparable, storable form."""
    return {field: normalize(getattr(instance, field, None)) for field in fields}


def diff(before: Mapping, after: Mapping) -> dict:
    """Return ``{field: {"from": old, "to": new}}`` for each changed field."""
    changes = {}
    for field in dict.fromkeys([*before, *after]):
        old, new = normalize(before.get(field)), normalize(after.get(field))
        if old != new:
            changes[field] = {"from": old, "to": new}
    return changes


def normalize(value):
    """Convert model values to JSON-friendly values that compare reliably."""
    if isinstance(value, models.Model):
        return str(value.pk)
    if isinstance(value, FieldFile):
        return value.name or None
    if isinstance(value, (UUID, Decimal)):
        return str(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): normalize(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        items = [normalize(item) for item in value]
        return sorted(items, key=str) if isinstance(value, (set, frozenset)) else items
    if hasattr(value, "all") and callable(value.all):  # related managers
        return sorted(str(item.pk) for item in value.all())
    return value


def sanitize(value, key=""):
    """Redact secrets, mask account numbers and truncate long text."""
    if key and _is_sensitive(key):
        return _redact(value)
    if key and any(part in key.lower() for part in MASKED_SUBSTRINGS):
        return _mask(value)
    if isinstance(value, Mapping):
        return {str(name): sanitize(item, str(name)) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize(item, key) for item in value]
    value = normalize(value)
    if isinstance(value, str) and len(value) > MAX_TEXT_LENGTH:
        return value[:MAX_TEXT_LENGTH] + "…"
    return value


def _is_sensitive(key: str) -> bool:
    lowered = key.lower()
    if any(part in lowered for part in SENSITIVE_SUBSTRINGS):
        return True
    return bool(SENSITIVE_WORDS & set(lowered.split("_")))


def _redact(value):
    # Keep the {"from", "to"} shape so the entry still shows that it changed.
    if isinstance(value, Mapping):
        return {name: _redact(item) for name, item in value.items()}
    return value if value in (None, "") else REDACTED


def _mask(value):
    if isinstance(value, Mapping):
        return {name: _mask(item) for name, item in value.items()}
    if value in (None, ""):
        return value
    text = str(value)
    return "•" * max(len(text) - 4, 0) + text[-4:]


def actor_display(actor, request) -> str:
    if actor is not None:
        return actor.email or actor.get_username()
    return "anonymous" if request is not None else "system"


def actor_role(actor) -> str:
    if actor is None:
        return ""
    if actor.is_admin:
        return "admin"
    if actor.is_instructor:
        return "instructor"
    return "student"


def client_ip(request):
    """Return the client IP, trusting X-Forwarded-For only for NUM_PROXIES hops."""
    if request is None:
        return None
    address = _meta(request, "REMOTE_ADDR")
    forwarded = _meta(request, "HTTP_X_FORWARDED_FOR")
    proxies = api_settings.NUM_PROXIES
    if proxies and forwarded:
        hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
        if hops:
            address = hops[-min(proxies, len(hops))]
    try:
        return str(ipaddress.ip_address(address))
    except ValueError:
        return None


def _meta(request, name) -> str:
    if request is None:
        return ""
    return str(getattr(request, "META", {}).get(name, "") or "")


def prune_expired(now=None) -> int:
    """Delete entries older than AUDIT_LOG_RETENTION_DAYS; 0 keeps everything."""
    days = int(getattr(settings, "AUDIT_LOG_RETENTION_DAYS", 365) or 0)
    if days <= 0:
        return 0
    cutoff = (now or timezone.now()) - timedelta(days=days)
    deleted, _ = AuditLog.objects.filter(created_at__lt=cutoff).delete()
    return deleted
