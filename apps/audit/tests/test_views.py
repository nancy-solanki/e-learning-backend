from datetime import timedelta

import pytest
from django.contrib.admin.sites import site
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from apps.audit.middleware import AuditContextMiddleware
from apps.audit.models import AuditAction, AuditLog, AuditOutcome
from apps.audit.services import get_current_request, record_event

LIST_URL = reverse("audit:audit_list")


def detail_url(entry):
    return reverse("audit:audit_detail", args=[entry.pk])


@pytest.fixture
def entries(admin_user, instructor):
    older = AuditLog.objects.create(
        category="content",
        action=AuditAction.COURSE_CREATED,
        actor=instructor,
        actor_label=instructor.email,
        actor_role="instructor",
        target_type="course",
        target_id="c1",
        target_label="Python Basics",
        created_at=timezone.now() - timedelta(days=3),
    )
    newer = record_event(
        AuditAction.LOGIN_FAILED,
        outcome=AuditOutcome.FAILURE,
        actor_label="intruder@example.com",
        metadata={"reason": "invalid_credentials"},
    )
    rejected = record_event(
        AuditAction.COURSE_REJECTED,
        actor=admin_user,
        target_type="course",
        target_id="c1",
        target_label="Python Basics",
        changes={"status": {"from": "in-review", "to": "rejected"}},
        metadata={"reject_reason": "Audio is missing"},
    )
    return older, newer, rejected


def ids(response):
    return [item["id"] for item in response.data["results"]]


def test_admin_lists_entries_newest_first(admin_client, entries):
    older, newer, rejected = entries
    response = admin_client.get(LIST_URL)
    assert response.status_code == 200
    assert response.data["count"] == 3
    assert ids(response) == [str(rejected.pk), str(newer.pk), str(older.pk)]
    item = response.data["results"][0]
    assert item["action"] == "course.rejected"
    assert item["action_label"] == "Course rejected"
    assert item["category"] == "moderation"
    assert item["actor_id"] == str(rejected.actor_id)
    assert item["changes"] == {"status": {"from": "in-review", "to": "rejected"}}
    assert item["metadata"] == {"reject_reason": "Audio is missing"}


@pytest.mark.parametrize(
    "params, expected",
    [
        ({"category": "auth"}, [1]),
        ({"action": "course.created"}, [0]),
        ({"outcome": "failure"}, [1]),
        ({"target_type": "course", "target_id": "c1"}, [2, 0]),
        ({"search": "intruder"}, [1]),
        ({"search": "Python"}, [2, 0]),
        ({"ordering": "created_at"}, [0, 1, 2]),
    ],
)
def test_admin_filters_entries(admin_client, entries, params, expected):
    response = admin_client.get(LIST_URL, params)
    assert response.status_code == 200
    assert ids(response) == [str(entries[index].pk) for index in expected]


def test_admin_filters_by_actor_and_date(admin_client, entries, instructor):
    older = entries[0]
    response = admin_client.get(LIST_URL, {"actor": str(instructor.pk)})
    assert ids(response) == [str(older.pk)]
    today = timezone.localdate()
    response = admin_client.get(
        LIST_URL, {"created_at_before": str(today - timedelta(days=1))}
    )
    assert ids(response) == [str(older.pk)]
    response = admin_client.get(LIST_URL, {"created_at_after": str(today)})
    assert len(ids(response)) == 2


def test_admin_rejects_unknown_choices(admin_client, entries):
    response = admin_client.get(LIST_URL, {"category": "nope"})
    assert response.status_code == 400


def test_admin_reads_one_entry(admin_client, entries):
    entry = entries[1]
    response = admin_client.get(detail_url(entry))
    assert response.status_code == 200
    assert response.data["id"] == str(entry.pk)
    assert response.data["actor_label"] == "intruder@example.com"
    assert response.data["outcome"] == "failure"


def test_entries_cannot_be_changed_through_the_api(admin_client, entries):
    entry = entries[0]
    assert admin_client.post(LIST_URL, {}).status_code == 405
    assert admin_client.patch(detail_url(entry), {}).status_code == 405
    assert admin_client.delete(detail_url(entry)).status_code == 405
    assert AuditLog.objects.filter(pk=entry.pk).exists()


@pytest.mark.parametrize("role", ["instructor", "student"])
def test_non_admins_are_denied(api_client, entries, request, role):
    api_client.force_authenticate(user=request.getfixturevalue(role))
    assert api_client.get(LIST_URL).status_code == 403
    assert api_client.get(detail_url(entries[0])).status_code == 403


def test_anonymous_users_are_denied(api_client, entries):
    assert api_client.get(LIST_URL).status_code == 401


def test_admin_site_is_read_only(admin_user):
    model_admin = site._registry[AuditLog]
    request = RequestFactory().get("/")
    request.user = admin_user
    assert not model_admin.has_add_permission(request)
    assert not model_admin.has_change_permission(request)
    assert not model_admin.has_delete_permission(request)
    assert "action" in model_admin.get_readonly_fields(request)


def test_middleware_sets_and_clears_the_current_request():
    seen = []
    request = RequestFactory().get("/")
    middleware = AuditContextMiddleware(
        lambda current: seen.append(get_current_request()) or "response"
    )
    assert middleware(request) == "response"
    assert seen == [request]
    assert get_current_request() is None
