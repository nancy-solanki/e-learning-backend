from io import BytesIO

import boto3
from django.conf import settings
from django.utils import timezone

from apps.core.email_notifications import queue_notification_email
from apps.lecture.models import Lecture

from .models import Enroll
from .repository import EnrollRepository


def _certificate_pdf(enrollment):
    """Build a one-page landscape PDF using the standard Helvetica font."""
    instructor = enrollment.course.instructor
    lines = [
        ("Certificate of Completion", 30, 48),
        ("This certifies that", 18, 38),
        (enrollment.user.get_full_name() or enrollment.user.email, 25, 36),
        (f"has completed {enrollment.course.title}", 18, 38),
        (f"Issued {timezone.localdate().isoformat()}", 12, 30),
        (
            f"Instructor: {instructor.get_full_name() or instructor.email}",
            12,
            24,
        ),
    ]
    commands = ["q", "BT"]
    y = 430
    for value, font_size, leading in lines:
        # Standard PDF fonts use WinAnsi; replace unsupported characters safely.
        safe_value = value.encode("cp1252", errors="replace").decode("cp1252")
        escaped = (
            safe_value.replace("\\", "\\\\")
            .replace("(", "\\(")
            .replace(")", "\\)")
        )
        text_width = len(safe_value) * font_size * 0.5
        x = max(30, (842 - text_width) / 2)
        commands.extend(
            [
                f"/F1 {font_size} Tf",
                f"1 0 0 1 {x:.2f} {y} Tm",
                f"({escaped}) Tj",
            ]
        )
        y -= leading
    commands.extend(["ET", "Q"])
    content = "\n".join(commands).encode("cp1252")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 842 595] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        (
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
            b"/Encoding /WinAnsiEncoding >>"
        ),
        b"<< /Length "
        + str(len(content)).encode("ascii")
        + b" >>\nstream\n"
        + content
        + b"\nendstream",
    ]
    output = BytesIO()
    output.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for index, body in enumerate(objects, start=1):
        offsets.append(output.tell())
        output.write(f"{index} 0 obj\n".encode("ascii") + body + b"\nendobj\n")
    xref_offset = output.tell()
    output.write(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    output.write(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.write(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.write(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return output.getvalue()


def issue_certificate_if_complete(enrollment):
    """Issue exactly one certificate after every active published lecture is done."""
    if enrollment.certificate_key:
        return enrollment.certificate_key
    lectures = Lecture.objects.filter(
        course=enrollment.course,
        status=Lecture.Status.PUBLISHED,
        deleted_at__isnull=True,
    )
    lecture_ids = lectures.values_list("id", flat=True)
    total = lectures.count()
    if not total or enrollment.lecture_completions.filter(
        lecture_id__in=lecture_ids
    ).count() < total:
        return None
    if not settings.AWS_STORAGE_BUCKET_NAME:
        raise ValueError("AWS_STORAGE_BUCKET_NAME is not configured.")
    key = f"certificates/{enrollment.user_id}/{enrollment.course_id}/{enrollment.pk}.pdf"
    boto3.client("s3", region_name=settings.AWS_REGION).put_object(
        Bucket=settings.AWS_STORAGE_BUCKET_NAME,
        Key=key,
        Body=_certificate_pdf(enrollment),
        ContentType="application/pdf",
        ContentDisposition='attachment; filename="certificate.pdf"',
    )
    enrollment.completed_at = timezone.now()
    enrollment.certificate_key = key
    enrollment.save(update_fields=["completed_at", "certificate_key", "updated_at"])
    return key


def certificate_download_url(key):
    return boto3.client("s3", region_name=settings.AWS_REGION).generate_presigned_url(
        "get_object",
        Params={
            "Bucket": settings.AWS_STORAGE_BUCKET_NAME,
            "Key": key,
            "ResponseContentType": "application/pdf",
            "ResponseContentDisposition": 'attachment; filename="certificate.pdf"',
        },
        ExpiresIn=settings.S3_PRESIGNED_URL_TTL,
    )


class EnrollService:
    """
    Service to handle business logic relating to the Enroll model.
    """

    @staticmethod
    def get_enrollments(user):
        """Returns enrollments based on user role."""
        if user.is_admin:
            return EnrollRepository.get_all_enrollments()
        if user.is_instructor:
            return EnrollRepository.get_instructor_enrollments(user)
        return EnrollRepository.get_user_enrollments(user)

    @staticmethod
    def enroll_user_in_course(user, course) -> str:
        """Enrolls a user in a course."""
        # Add enrollment logic (e.g., check if already enrolled)
        existing_enrollment = EnrollRepository.get_user_enrollments(user).filter(
            course=course
        )
        if existing_enrollment.exists():
            return "Already enrolled"

        EnrollRepository.create_enrollment(user, course)
        queue_notification_email(
            user,
            subject=f"Enrollment confirmed: {course.title}",
            title="You are enrolled",
            message=f'Your enrollment in "{course.title}" is confirmed.',
            preference_required=False,
        )
        queue_notification_email(
            course.instructor,
            subject=f"New learner in {course.title}",
            title="A learner enrolled in your course",
            message=(
                f'{user.get_full_name() or user.email} enrolled in "{course.title}".'
            ),
        )
        return "Successfully enrolled"

    @staticmethod
    def revoke_enrollment(enrollment):
        EnrollRepository.delete_enrollment(enrollment)
        queue_notification_email(
            enrollment.user,
            subject=f"Course access revoked: {enrollment.course.title}",
            title="Course access was revoked",
            message=(
                f'Your access to "{enrollment.course.title}" has been revoked. '
                "Contact support if you believe this is a mistake."
            ),
            preference_required=False,
        )
        return "Enrollment revoked"

    @staticmethod
    def get_enrollments_by_course(slug):
        """Returns enrollments for a specific course slug."""
        return EnrollRepository.get_enrollments_by_course_slug(slug)
