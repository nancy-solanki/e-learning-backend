import uuid

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class AuditCategory(models.TextChoices):
    USER = "user", _("User administration")
    MODERATION = "moderation", _("Content moderation")
    CONTENT = "content", _("Content")
    MONEY = "money", _("Money")
    AUTH = "auth", _("Authentication")


class AuditAction(models.TextChoices):
    # Authentication
    LOGIN_SUCCEEDED = "auth.login_succeeded", _("Signed in")
    LOGIN_FAILED = "auth.login_failed", _("Sign-in failed")
    LOGOUT = "auth.logout", _("Signed out")
    PASSWORD_CHANGED = "auth.password_changed", _("Password changed")
    PASSWORD_RESET_REQUESTED = "auth.password_reset_requested", _(
        "Password reset requested"
    )
    PASSWORD_RESET_COMPLETED = "auth.password_reset_completed", _(
        "Password reset completed"
    )
    ACCOUNT_ACTIVATED = "auth.account_activated", _("Account activated")

    # User administration
    USER_INVITED = "user.invited", _("User invited")
    USER_INVITATION_RESENT = "user.invitation_resent", _("Invitation resent")
    USER_UPDATED = "user.updated", _("User updated")
    USER_ROLE_CHANGED = "user.role_changed", _("User role changed")
    USER_STATUS_CHANGED = "user.status_changed", _("User status changed")
    USER_DELETED = "user.deleted", _("User deleted")

    # Content moderation
    COURSE_APPROVED = "course.approved", _("Course approved")
    COURSE_REJECTED = "course.rejected", _("Course rejected")
    COURSE_MODERATED = "course.moderated", _("Course status changed")
    SECTION_APPROVED = "section.approved", _("Section approved")
    SECTION_REJECTED = "section.rejected", _("Section rejected")
    SECTION_MODERATED = "section.moderated", _("Section status changed")
    LECTURE_APPROVED = "lecture.approved", _("Lecture approved")
    LECTURE_REJECTED = "lecture.rejected", _("Lecture rejected")
    LECTURE_MODERATED = "lecture.moderated", _("Lecture status changed")

    # Content writes
    COURSE_CREATED = "course.created", _("Course created")
    COURSE_UPDATED = "course.updated", _("Course updated")
    COURSE_DELETED = "course.deleted", _("Course deleted")
    COURSE_SUBMITTED = "course.submitted", _("Course submitted for review")
    SECTION_CREATED = "section.created", _("Section created")
    SECTION_UPDATED = "section.updated", _("Section updated")
    SECTION_DELETED = "section.deleted", _("Section deleted")
    SECTION_SUBMITTED = "section.submitted", _("Section submitted for review")
    LECTURE_CREATED = "lecture.created", _("Lecture created")
    LECTURE_UPDATED = "lecture.updated", _("Lecture updated")
    LECTURE_DELETED = "lecture.deleted", _("Lecture deleted")
    LECTURE_SUBMITTED = "lecture.submitted", _("Lecture submitted for review")
    LECTURE_MEDIA_UPLOADED = "lecture.media_uploaded", _("Lecture media uploaded")
    CATEGORY_CREATED = "category.created", _("Category created")
    CATEGORY_UPDATED = "category.updated", _("Category updated")
    CATEGORY_DELETED = "category.deleted", _("Category deleted")
    LOCALIZATION_CREATED = "localization.created", _("Localization created")
    LOCALIZATION_UPDATED = "localization.updated", _("Localization updated")
    LOCALIZATION_DELETED = "localization.deleted", _("Localization deleted")
    LOCALIZATION_RESTORED = "localization.restored", _("Localization restored")

    # Money
    COUPON_CREATED = "coupon.created", _("Coupon created")
    COUPON_UPDATED = "coupon.updated", _("Coupon updated")
    COUPON_DELETED = "coupon.deleted", _("Coupon deleted")
    COUPON_RESTORED = "coupon.restored", _("Coupon restored")
    BANK_ACCOUNT_CREATED = "bank_account.created", _("Bank account added")
    BANK_ACCOUNT_UPDATED = "bank_account.updated", _("Bank account updated")
    BANK_ACCOUNT_DELETED = "bank_account.deleted", _("Bank account removed")
    PAYMENT_SUCCEEDED = "payment.succeeded", _("Payment confirmed")
    PAYMENT_FAILED = "payment.failed", _("Payment failed")
    ORDER_STATUS_CHANGED = "order.status_changed", _("Order status changed")


MONEY_SUBJECTS = {"coupon", "bank_account", "payment", "order"}
MODERATION_VERBS = {"approved", "rejected", "moderated"}


def category_for(action: str) -> str:
    subject, verb = action.split(".", 1)
    if subject in {"auth", "user"}:
        return AuditCategory(subject)
    if verb in MODERATION_VERBS:
        return AuditCategory.MODERATION
    if subject in MONEY_SUBJECTS:
        return AuditCategory.MONEY
    return AuditCategory.CONTENT


class AuditOutcome(models.TextChoices):
    SUCCESS = "success", _("Success")
    FAILURE = "failure", _("Failure")


class AuditLogQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise TypeError("Audit log entries are append-only.")


class AuditLog(models.Model):
    """An append-only record of a security- or business-relevant action."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    category = models.CharField(max_length=20, choices=AuditCategory.choices)
    action = models.CharField(max_length=64, choices=AuditAction.choices)
    outcome = models.CharField(
        max_length=10, choices=AuditOutcome.choices, default=AuditOutcome.SUCCESS
    )
    # No database constraint and no cascade: deleting a user must neither delete
    # nor rewrite their history. The id is kept even if the user is removed.
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.DO_NOTHING,
        related_name="+",
        db_constraint=False,
        db_index=False,
    )
    # Snapshots keep the entry readable after the actor or target changes.
    actor_label = models.CharField(max_length=255, blank=True)
    actor_role = models.CharField(max_length=20, blank=True)
    target_type = models.CharField(max_length=40, blank=True)
    target_id = models.CharField(max_length=64, blank=True)
    target_label = models.CharField(max_length=255, blank=True)
    changes = models.JSONField(default=dict, blank=True, encoder=DjangoJSONEncoder)
    metadata = models.JSONField(default=dict, blank=True, encoder=DjangoJSONEncoder)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True)

    objects = AuditLogQuerySet.as_manager()

    class Meta:
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["-created_at"], name="audit_created_idx"),
            models.Index(fields=["category", "-created_at"], name="audit_cat_idx"),
            models.Index(fields=["action", "-created_at"], name="audit_action_idx"),
            models.Index(fields=["actor", "-created_at"], name="audit_actor_idx"),
            models.Index(fields=["target_type", "target_id"], name="audit_target_idx"),
        ]

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M:%S} {self.action}"

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise TypeError("Audit log entries are append-only.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise TypeError("Audit log entries are append-only; use the retention task.")
