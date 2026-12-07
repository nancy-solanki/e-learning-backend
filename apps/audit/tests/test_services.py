from datetime import timedelta
from decimal import Decimal

import pytest
from django.test import RequestFactory, override_settings
from django.utils import timezone

from apps.audit.models import (
    AuditAction,
    AuditCategory,
    AuditLog,
    AuditOutcome,
    category_for,
)
from apps.audit.services import (
    REDACTED,
    client_ip,
    diff,
    get_current_request,
    prune_expired,
    record_event,
    reset_current_request,
    sanitize,
    set_current_request,
    snapshot,
)


@pytest.mark.parametrize(
    "action, category",
    [
        (AuditAction.LOGIN_FAILED, AuditCategory.AUTH),
        (AuditAction.USER_ROLE_CHANGED, AuditCategory.USER),
        (AuditAction.COURSE_REJECTED, AuditCategory.MODERATION),
        (AuditAction.LECTURE_MODERATED, AuditCategory.MODERATION),
        (AuditAction.COURSE_CREATED, AuditCategory.CONTENT),
        (AuditAction.LOCALIZATION_RESTORED, AuditCategory.CONTENT),
        (AuditAction.COUPON_UPDATED, AuditCategory.MONEY),
        (AuditAction.BANK_ACCOUNT_CREATED, AuditCategory.MONEY),
        (AuditAction.PAYMENT_FAILED, AuditCategory.MONEY),
    ],
)
def test_actions_map_to_categories(action, category):
    assert category_for(action) == category


def test_every_action_has_a_category():
    assert {category_for(action) for action in AuditAction.values} == set(
        AuditCategory.values
    )


def test_record_event_uses_the_current_request(admin_user):
    request = RequestFactory().post(
        "/", REMOTE_ADDR="203.0.113.9", HTTP_USER_AGENT="Browser/1.0"
    )
    request.user = admin_user
    token = set_current_request(request)
    try:
        entry = record_event(
            AuditAction.USER_STATUS_CHANGED,
            target=admin_user,
            changes={"status": {"from": "AC", "to": "SA"}},
        )
    finally:
        reset_current_request(token)

    entry.refresh_from_db()
    assert entry.category == AuditCategory.USER
    assert entry.actor == admin_user
    assert entry.actor_label == admin_user.email
    assert entry.actor_role == "admin"
    assert entry.target_type == "user"
    assert entry.target_id == str(admin_user.pk)
    assert entry.target_label == admin_user.email
    assert entry.ip_address == "203.0.113.9"
    assert entry.user_agent == "Browser/1.0"
    assert entry.outcome == AuditOutcome.SUCCESS
    assert get_current_request() is None


def test_record_event_without_request_is_attributed_to_system(db):
    entry = record_event(AuditAction.PAYMENT_SUCCEEDED, target_type="order")
    assert entry.actor is None
    assert entry.actor_label == "system"
    assert entry.actor_role == ""
    assert entry.ip_address is None


def test_record_event_for_anonymous_request(db):
    request = RequestFactory().post("/", REMOTE_ADDR="198.51.100.7")
    entry = record_event(
        AuditAction.LOGIN_FAILED,
        request=request,
        outcome=AuditOutcome.FAILURE,
        metadata={"password": "hunter2"},
    )
    assert entry.actor is None
    assert entry.actor_label == "anonymous"
    assert entry.metadata == {"password": REDACTED}


def test_actor_roles(instructor, student):
    assert record_event(AuditAction.COURSE_CREATED, actor=instructor).actor_role == (
        "instructor"
    )
    assert record_event(AuditAction.LOGOUT, actor=student).actor_role == "student"


def test_entries_are_append_only(admin_user):
    entry = record_event(AuditAction.LOGOUT, actor=admin_user)
    entry.actor_label = "someone else"
    with pytest.raises(TypeError):
        entry.save()
    with pytest.raises(TypeError):
        entry.delete()
    with pytest.raises(TypeError):
        AuditLog.objects.update(actor_label="someone else")
    entry.refresh_from_db()
    assert entry.actor_label == admin_user.email


def test_deleting_an_actor_keeps_their_history(student):
    entry = record_event(AuditAction.LOGOUT, actor=student)
    actor_id = student.pk
    student.delete()
    entry = AuditLog.objects.get(pk=entry.pk)
    assert entry.actor_id == actor_id
    assert entry.actor_label == student.email


def test_snapshot_and_diff_report_only_changed_fields(student):
    before = snapshot(student, ["first_name", "status", "date_joined"])
    student.first_name = "Changed"
    after = snapshot(student, ["first_name", "status", "date_joined"])
    assert diff(before, after) == {
        "first_name": {"from": before["first_name"], "to": "Changed"}
    }
    assert diff({"price": Decimal("10.00")}, {"price": "10.00"}) == {}
    assert diff({}, {"title": "New"}) == {"title": {"from": None, "to": "New"}}


def test_sanitize_redacts_masks_and_truncates():
    data = sanitize(
        {
            "new_password1": "secret",
            "razorpay_signature": "abc",
            "api_key": "xyz",
            "keywords": "python",
            "object_key": "lectures/1/video.mp4",
            "refresh": {"token": "abc"},
            "account_number": {"from": "123456789", "to": None},
            "description": "x" * 600,
            "tags": ["a", "b"],
            "cleared_secret": "",
        }
    )
    assert data["new_password1"] == REDACTED
    assert data["razorpay_signature"] == REDACTED
    assert data["api_key"] == REDACTED
    assert data["keywords"] == "python"
    assert data["object_key"] == "lectures/1/video.mp4"
    assert data["refresh"] == {"token": REDACTED}
    assert data["account_number"] == {"from": "•••••6789", "to": None}
    assert data["description"] == "x" * 500 + "…"
    assert data["tags"] == ["a", "b"]
    assert data["cleared_secret"] == ""


def test_password_changes_keep_their_shape():
    assert sanitize({"password": {"from": "a", "to": "b"}}) == {
        "password": {"from": REDACTED, "to": REDACTED}
    }


@pytest.mark.parametrize(
    "proxies, forwarded, remote, expected",
    [
        (None, "1.1.1.1", "10.0.0.1", "10.0.0.1"),
        (0, "1.1.1.1", "10.0.0.1", "10.0.0.1"),
        (1, "6.6.6.6, 1.1.1.1", "10.0.0.1", "1.1.1.1"),
        (2, "6.6.6.6, 1.1.1.1, 10.0.0.2", "10.0.0.1", "1.1.1.1"),
        (3, "1.1.1.1", "10.0.0.1", "1.1.1.1"),
        (1, "not-an-ip", "10.0.0.1", None),
        (None, "", "unix-socket", None),
    ],
)
def test_client_ip_trusts_only_configured_proxies(proxies, forwarded, remote, expected):
    request = RequestFactory().get(
        "/", REMOTE_ADDR=remote, HTTP_X_FORWARDED_FOR=forwarded
    )
    with override_settings(REST_FRAMEWORK={"NUM_PROXIES": proxies}):
        assert client_ip(request) == expected


def test_client_ip_without_request():
    assert client_ip(None) is None


@override_settings(AUDIT_LOG_RETENTION_DAYS=30)
def test_prune_expired_deletes_only_old_entries(db):
    now = timezone.now()
    old = AuditLog.objects.create(
        category=AuditCategory.AUTH,
        action=AuditAction.LOGOUT,
        created_at=now - timedelta(days=31),
    )
    recent = AuditLog.objects.create(
        category=AuditCategory.AUTH,
        action=AuditAction.LOGOUT,
        created_at=now - timedelta(days=29),
    )
    assert prune_expired(now) == 1
    assert list(AuditLog.objects.values_list("pk", flat=True)) == [recent.pk]
    assert not AuditLog.objects.filter(pk=old.pk).exists()


@override_settings(AUDIT_LOG_RETENTION_DAYS=0)
def test_prune_expired_can_be_disabled(db):
    AuditLog.objects.create(
        category=AuditCategory.AUTH,
        action=AuditAction.LOGOUT,
        created_at=timezone.now() - timedelta(days=5000),
    )
    assert prune_expired() == 0
    assert AuditLog.objects.count() == 1


@override_settings(AUDIT_LOG_RETENTION_DAYS=1)
def test_prune_task(db):
    from apps.audit.tasks import prune_audit_logs

    AuditLog.objects.create(
        category=AuditCategory.AUTH,
        action=AuditAction.LOGOUT,
        created_at=timezone.now() - timedelta(days=2),
    )
    assert prune_audit_logs() == 1
