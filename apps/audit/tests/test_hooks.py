"""Each audited write path records the expected entry through the real API."""

import pytest
from django.contrib.admin.sites import site
from django.test import RequestFactory
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from apps.audit.models import AuditAction, AuditLog
from apps.auth.services import account_activation_token, password_reset_token
from apps.bank.tests.factories import BankFactory
from apps.category.tests.factories import CategoryFactory
from apps.common.tests.factories import FileFactory
from apps.course.tests.factories import CourseFactory
from apps.lecture.models import MultipartUploadSession
from apps.lecture.tests.factories import LectureFactory
from apps.order.models import Order
from apps.order.tests.factories import OrderFactory
from apps.users.invitations import invitation_token
from apps.users.tests.factories import UserFactory

PASSWORD = "testpassword123!"


def only(action):
    entries = list(AuditLog.objects.filter(action=action))
    assert len(entries) == 1, [entry.action for entry in AuditLog.objects.all()]
    return entries[0]


def uid(user):
    return urlsafe_base64_encode(force_bytes(user.pk))


def as_user(user):
    client = APIClient()
    client.force_authenticate(user=user)
    return client


@pytest.fixture
def active_user(db):
    user = UserFactory()
    user.save()  # persist the hashed password set by the factory
    return user


# Authentication


def test_sign_in_success_and_failure(active_user):
    client = APIClient(REMOTE_ADDR="203.0.113.5")
    response = client.post(
        "/api/v1/auth/sign-in/", {"email": active_user.email, "password": PASSWORD}
    )
    assert response.status_code == 200
    entry = only(AuditAction.LOGIN_SUCCEEDED)
    assert entry.actor == active_user
    assert entry.target_id == str(active_user.pk)
    assert entry.metadata == {"method": "password"}
    assert entry.ip_address == "203.0.113.5"

    response = client.post(
        "/api/v1/auth/sign-in/", {"email": active_user.email, "password": "wrong"}
    )
    assert response.status_code == 401
    entry = only(AuditAction.LOGIN_FAILED)
    assert entry.outcome == "failure"
    assert entry.actor is None
    assert entry.actor_label == active_user.email
    assert entry.target_id == str(active_user.pk)
    assert entry.metadata["method"] == "password"
    assert entry.metadata["reason"]
    assert "wrong" not in str(entry.metadata)


def test_failed_sign_in_for_unknown_account(db):
    APIClient().post(
        "/api/v1/auth/sign-in/", {"email": "ghost@example.com", "password": "x"}
    )
    entry = only(AuditAction.LOGIN_FAILED)
    assert entry.actor_label == "ghost@example.com"
    assert entry.target_id == ""


def test_staff_sign_in_rejects_students(active_user):
    response = APIClient().post(
        "/api/v1/auth/staff/sign-in/",
        {"email": active_user.email, "password": PASSWORD},
    )
    assert response.status_code == 403
    entry = only(AuditAction.LOGIN_FAILED)
    assert entry.metadata == {"method": "staff_password", "reason": "permission_denied"}


def test_sign_out_is_recorded_only_for_a_session(active_user):
    client = APIClient()
    assert client.post("/api/v1/auth/sign-out/").status_code == 204
    assert not AuditLog.objects.exists()
    client.cookies["refresh_token"] = str(RefreshToken.for_user(active_user))
    assert client.post("/api/v1/auth/sign-out/").status_code == 204
    assert only(AuditAction.LOGOUT).actor == active_user


def test_password_change_success_and_failure(active_user):
    client = as_user(active_user)
    url = "/api/v1/auth/change-password/"
    payload = {"old_password": "wrong", "new_password": "NewStrongPass9!"}
    assert client.post(url, payload).status_code == 400
    failed = only(AuditAction.PASSWORD_CHANGED)
    assert failed.outcome == "failure"
    assert "NewStrongPass9!" not in str(failed.metadata)
    payload["old_password"] = PASSWORD
    assert client.post(url, payload).status_code == 200
    assert AuditLog.objects.filter(
        action=AuditAction.PASSWORD_CHANGED, outcome="success", actor=active_user
    ).exists()


def test_password_reset_request_and_completion(active_user):
    client = APIClient()
    response = client.post(
        "/api/v1/auth/send-reset-password-email/", {"email": active_user.email}
    )
    assert response.status_code == 200
    requested = only(AuditAction.PASSWORD_RESET_REQUESTED)
    assert requested.actor is None
    assert requested.actor_label == active_user.email
    assert requested.target_id == str(active_user.pk)

    token = password_reset_token.make_token(active_user)
    response = client.post(
        f"/api/v1/auth/reset-password/{uid(active_user)}/{token}/",
        {"password": "AnotherPass9!"},
    )
    assert response.status_code == 200
    assert only(AuditAction.PASSWORD_RESET_COMPLETED).actor == active_user


def test_account_activation(db):
    user = UserFactory(status="PD")
    token = account_activation_token.make_token(user)
    response = APIClient().post(f"/api/v1/auth/activate-account/{uid(user)}/{token}/")
    assert response.status_code == 200
    entry = only(AuditAction.ACCOUNT_ACTIVATED)
    assert entry.actor == user
    assert entry.metadata == {"method": "email"}


# User administration


def test_invite_resend_and_accept(admin_user):
    client = as_user(admin_user)
    response = client.post(
        "/api/v1/users/invite/",
        {
            "email": "new@example.com",
            "username": "newbie",
            "first_name": "New",
            "last_name": "User",
            "role": "instructor",
        },
        format="json",
    )
    assert response.status_code == 201, response.data
    invited = only(AuditAction.USER_INVITED)
    assert invited.actor == admin_user
    assert invited.target_label == "new@example.com"
    assert invited.metadata == {"role": "instructor"}

    user_id = response.data["id"]
    assert client.post(f"/api/v1/users/{user_id}/resend-invite/").status_code == 200
    assert only(AuditAction.USER_INVITATION_RESENT).target_id == user_id

    user = invited.actor.__class__.objects.get(pk=user_id)
    token = invitation_token.make_token(user)
    response = APIClient().post(
        f"/api/v1/auth/accept-invite/{uid(user)}/{token}/",
        {"password": "InvitedPass9!"},
    )
    assert response.status_code in (200, 201), response.data
    activated = only(AuditAction.ACCOUNT_ACTIVATED)
    assert activated.actor == user
    assert activated.metadata == {"method": "invitation"}


def test_role_status_update_and_delete(admin_user):
    client = as_user(admin_user)
    user = UserFactory(first_name="Before")

    assert (
        client.put(f"/api/v1/users/{user.pk}/modify_admin_privileges/").status_code
        == 200
    )
    role = only(AuditAction.USER_ROLE_CHANGED)
    assert role.changes == {"roles": {"from": [], "to": ["admin"]}}
    assert role.metadata == {"privilege": "admin"}

    response = client.put(
        f"/api/v1/users/{user.pk}/modify_user_status/", {"reason": "Spam"}
    )
    assert response.status_code == 200
    status_entry = only(AuditAction.USER_STATUS_CHANGED)
    assert status_entry.changes == {"status": {"from": "AC", "to": "SA"}}
    assert status_entry.metadata == {"reason": "Spam"}

    response = client.put(
        f"/api/v1/users/{user.pk}/",
        {
            "full_name": f"After {user.last_name}",
            "email": user.email,
            "username": user.username,
        },
        format="json",
    )
    assert response.status_code == 200, response.data
    assert only(AuditAction.USER_UPDATED).changes == {
        "first_name": {"from": "Before", "to": "After"}
    }

    assert client.delete(f"/api/v1/users/{user.pk}/").status_code == 204
    assert only(AuditAction.USER_DELETED).target_id == str(user.pk)


def test_become_instructor_is_self_service(active_user):
    response = as_user(active_user).post("/api/v1/users/become-instructor/")
    assert response.status_code == 200
    entry = only(AuditAction.USER_ROLE_CHANGED)
    assert entry.actor == active_user
    assert entry.changes == {"roles": {"from": [], "to": ["instructor"]}}


# Content moderation and writes


@pytest.mark.parametrize(
    "new_status, action",
    [
        ("rejected", AuditAction.COURSE_REJECTED),
        ("published", AuditAction.COURSE_APPROVED),
        ("approved", AuditAction.COURSE_APPROVED),
        ("draft", AuditAction.COURSE_MODERATED),
    ],
)
def test_admin_course_status_changes(admin_user, new_status, action):
    course = CourseFactory(status="in-review", reject_reason="Missing audio")
    response = as_user(admin_user).patch(
        f"/api/v1/course/instructor/all/{course.pk}/",
        {"status": new_status},
        format="json",
    )
    assert response.status_code == 200, response.data
    entry = only(action)
    assert entry.category == "moderation"
    assert entry.changes == {"status": {"from": "in-review", "to": new_status}}
    expected = {"reject_reason": "Missing audio"} if new_status == "rejected" else {}
    assert entry.metadata == expected


def test_admin_status_resubmission_without_change_is_not_recorded(admin_user):
    course = CourseFactory(status="draft")
    as_user(admin_user).patch(
        f"/api/v1/course/instructor/all/{course.pk}/",
        {"status": "draft"},
        format="json",
    )
    assert not AuditLog.objects.exists()


def test_section_create_update_submit_and_delete(instructor):
    client = as_user(instructor)
    course = CourseFactory(instructor=instructor)
    response = client.post(
        "/api/v1/section/instructor/all/",
        {"title": "Intro", "description": "Start here", "course": str(course.pk)},
        format="json",
    )
    assert response.status_code == 201, response.data
    created = only(AuditAction.SECTION_CREATED)
    assert created.actor == instructor
    assert created.changes["title"] == {"from": None, "to": "Intro"}
    section_id = created.target_id

    url = f"/api/v1/section/instructor/all/{section_id}/"
    assert client.patch(url, {"title": "Welcome"}, format="json").status_code == 200
    assert only(AuditAction.SECTION_UPDATED).changes == {
        "title": {"from": "Intro", "to": "Welcome"}
    }
    client.patch(url, {"title": "Welcome"}, format="json")
    assert AuditLog.objects.filter(action=AuditAction.SECTION_UPDATED).count() == 1

    LectureFactory(section_id=section_id, course=course, instructor=instructor)
    assert client.post(f"{url}submit/").status_code == 200
    assert only(AuditAction.SECTION_SUBMITTED).changes == {
        "status": {"from": "draft", "to": "in-review"}
    }

    assert client.delete(url).status_code < 300
    assert only(AuditAction.SECTION_DELETED).target_id == section_id


def test_instructor_course_delete(instructor):
    course = CourseFactory(instructor=instructor)
    client = as_user(instructor)
    url = f"/api/v1/course/instructor/all/{course.pk}/"
    assert client.delete(url).status_code == 204
    assert client.delete(url).status_code == 404
    assert only(AuditAction.COURSE_DELETED).actor == instructor


def test_admin_lecture_delete(admin_user):
    lecture = LectureFactory()
    client = as_user(admin_user)
    url = f"/api/v1/lecture/instructor/all/{lecture.pk}/"
    assert client.delete(url).status_code == 200
    assert only(AuditAction.LECTURE_DELETED).actor == admin_user
    client.delete(url)
    assert AuditLog.objects.count() == 1


def test_upload_completion_is_recorded_once(instructor, mocker):
    mocker.patch("apps.lecture.uploads.complete_upload", return_value='"abc123"')
    MultipartUploadSession.objects.create(
        user=instructor,
        object_key="lectures/video.mp4",
        upload_id="upload-1",
        request_hash="hash",
    )
    payload = {
        "key": "lectures/video.mp4",
        "upload_id": "upload-1",
        "parts": [{"ETag": '"abc123"', "PartNumber": 1}],
    }
    client = as_user(instructor)
    for _ in range(2):
        response = client.patch(
            "/api/v1/lecture/uploads/multipart/", payload, format="json"
        )
        assert response.status_code == 200, response.data
    entry = only(AuditAction.LECTURE_MEDIA_UPLOADED)
    assert entry.target_label == "lectures/video.mp4"
    assert entry.metadata == {"object_key": "lectures/video.mp4", "etag": '"abc123"'}


def test_category_update_and_delete(admin_user):
    category = CategoryFactory(title="design")
    client = as_user(admin_user)
    url = f"/api/v1/category/{category.slug}/"
    assert client.patch(url, {"title": "UX Design"}).status_code == 200
    assert only(AuditAction.CATEGORY_UPDATED).changes["title"] == {
        "from": "design",
        "to": "ux design",
    }
    category.refresh_from_db()
    assert client.delete(f"/api/v1/category/{category.slug}/").status_code == 204
    assert only(AuditAction.CATEGORY_DELETED).target_id == str(category.pk)


def test_category_create(admin_user, mocker):
    thumbnail = FileFactory()
    mocker.patch(
        "apps.category.views.CategoryService.upload_thumbnail", return_value=thumbnail
    )
    response = as_user(admin_user).post(
        "/api/v1/category/",
        {"title": "Data", "description": "Data skills", "thumbnail": b"img"},
    )
    assert response.status_code == 201, response.data
    created = only(AuditAction.CATEGORY_CREATED)
    assert created.changes["title"] == {"from": None, "to": "data"}
    assert created.changes["thumbnail"]["to"] == str(thumbnail.pk)


def test_localization_lifecycle(admin_user):
    client = as_user(admin_user)
    response = client.post(
        "/api/v1/localization/", {"language_name": "Hindi", "country": "India"}
    )
    assert response.status_code == 201, response.data
    created = only(AuditAction.LOCALIZATION_CREATED)
    url = f"/api/v1/localization/{created.target_id}/"
    assert client.patch(url, {"country": "Nepal"}).status_code == 200
    assert only(AuditAction.LOCALIZATION_UPDATED).changes == {
        "country": {"from": "India", "to": "Nepal"}
    }
    client.delete(url)
    client.delete(url)
    assert only(AuditAction.LOCALIZATION_DELETED).target_id == created.target_id
    assert only(AuditAction.LOCALIZATION_RESTORED).target_id == created.target_id


# Money


def test_coupon_lifecycle(admin_user):
    course = CourseFactory()
    client = as_user(admin_user)
    response = client.post(
        "/api/v1/coupon/management/",
        {"code": "SAVE", "course": str(course.pk)},
        format="json",
    )
    assert response.status_code == 201, response.data
    created = only(AuditAction.COUPON_CREATED)
    assert created.category == "money"
    url = f"/api/v1/coupon/management/{created.target_id}/"
    assert client.patch(url, {"code": "SAVE20"}, format="json").status_code == 200
    assert only(AuditAction.COUPON_UPDATED).changes == {
        "code": {"from": "SAVE", "to": "SAVE20"}
    }
    client.delete(url)
    client.delete(url)
    assert only(AuditAction.COUPON_DELETED).target_id == created.target_id
    assert only(AuditAction.COUPON_RESTORED).target_id == created.target_id


def test_bank_account_lifecycle_masks_account_numbers(instructor):
    client = as_user(instructor)
    response = client.post(
        "/api/v1/bank/",
        {
            "name": "Example Bank",
            "ifsc_code": "BANK0001",
            "account_number": "1234567890",
        },
        format="json",
    )
    assert response.status_code == 201, response.data
    created = only(AuditAction.BANK_ACCOUNT_CREATED)
    assert created.target_label == "Example Bank ••••7890"
    assert created.changes["account_number"] == {"from": None, "to": "••••••7890"}
    assert "1234567890" not in str(created.changes)

    url = f"/api/v1/bank/{created.target_id}/"
    response = client.patch(url, {"account_number": "9999999999"}, format="json")
    assert response.status_code == 200, response.data
    updated = only(AuditAction.BANK_ACCOUNT_UPDATED)
    assert updated.changes == {
        "account_number": {"from": "••••••7890", "to": "••••••9999"}
    }

    second = BankFactory(user=instructor)
    response = client.patch(f"/api/v1/bank/{second.pk}/", {"default": True})
    assert response.status_code == 200
    default = AuditLog.objects.get(
        action=AuditAction.BANK_ACCOUNT_UPDATED, target_id=str(second.pk)
    )
    assert default.changes == {"default": {"from": False, "to": True}}

    client.delete(url)
    assert only(AuditAction.BANK_ACCOUNT_DELETED).target_id == created.target_id


def test_payments_record_success_and_failure(active_user, mocker):
    mocker.patch("apps.order.service.razorpay.Client")
    client = as_user(active_user)
    url = "/api/v1/order/success-payment/"
    paid_course = CourseFactory(is_free=False)
    response = client.post(
        url,
        {
            "course": str(paid_course.pk),
            "total_paid": 0,
            "is_free": True,
            "response": {"razorpay_signature": "sig"},
        },
        format="json",
    )
    assert response.status_code == 400
    failed = only(AuditAction.PAYMENT_FAILED)
    assert failed.outcome == "failure"
    assert failed.target_id == str(paid_course.pk)
    assert failed.metadata["reason"]

    free_course = CourseFactory(is_free=True, price=0)
    response = client.post(
        url,
        {"course": str(free_course.pk), "total_paid": 0, "is_free": True},
        format="json",
    )
    assert response.status_code == 200, response.data
    succeeded = only(AuditAction.PAYMENT_SUCCEEDED)
    order = Order.objects.get()
    assert succeeded.target_id == str(order.pk)
    assert succeeded.target_label == free_course.title
    assert succeeded.metadata["is_free"] is True


def test_django_admin_order_status_change(admin_user):
    order = OrderFactory(status=Order.STATUS.SUCCESS)
    request = RequestFactory().post("/admin/", REMOTE_ADDR="198.51.100.1")
    request.user = admin_user
    order.status = Order.STATUS.REJECTED
    order.reject_reason = "Refunded"
    site._registry[Order].save_model(request, order, form=None, change=True)
    entry = only(AuditAction.ORDER_STATUS_CHANGED)
    assert entry.actor == admin_user
    assert entry.ip_address == "198.51.100.1"
    assert entry.changes == {
        "status": {"from": Order.STATUS.SUCCESS, "to": Order.STATUS.REJECTED}
    }
    assert entry.metadata == {"reject_reason": "Refunded"}


def test_secrets_in_request_payloads_are_never_stored(active_user):
    APIClient().post(
        "/api/v1/auth/sign-in/",
        {"email": active_user.email, "password": "hunter2-secret"},
    )
    entry = only(AuditAction.LOGIN_FAILED)
    assert "hunter2-secret" not in f"{entry.metadata}{entry.changes}"
