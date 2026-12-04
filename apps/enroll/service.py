from io import BytesIO

import boto3
from django.conf import settings
from django.utils import timezone
from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfgen import canvas

from apps.core.email_notifications import queue_notification_email
from apps.lecture.models import Lecture

from .models import Enroll
from .repository import EnrollRepository


def _certificate_pdf(enrollment):
    stream = BytesIO()
    pdf = canvas.Canvas(stream, pagesize=landscape(A4))
    pdf.setTitle(f"Certificate of Completion - {enrollment.course.title}")
    pdf.setFont("Helvetica-Bold", 30)
    pdf.drawCentredString(420, 430, "Certificate of Completion")
    pdf.setFont("Helvetica", 18)
    pdf.drawCentredString(420, 360, "This certifies that")
    pdf.setFont("Helvetica-Bold", 26)
    pdf.drawCentredString(
        420, 310, enrollment.user.get_full_name() or enrollment.user.email
    )
    pdf.setFont("Helvetica", 18)
    pdf.drawCentredString(420, 255, f"has completed {enrollment.course.title}")
    pdf.setFont("Helvetica", 12)
    pdf.drawCentredString(420, 200, f"Issued {timezone.localdate().isoformat()}")
    instructor = enrollment.course.instructor
    pdf.drawCentredString(
        420, 140, f"Instructor: {instructor.get_full_name() or instructor.email}"
    )
    pdf.save()
    return stream.getvalue()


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
