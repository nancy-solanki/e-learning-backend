from django.http import Http404
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import filters, status, viewsets
from rest_framework.generics import ListAPIView
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from apps.core.email_notifications import notify_course_learners
from apps.core.idempotency import idempotent_mutation
from apps.core.moderation import (
    AdminStatusOnlyMixin,
    InstructorSubmissionMixin,
    audit_created,
)
from apps.core.permission import IsInstructorOrAdmin
from apps.core.schema import MessageSerializer

from .filters import LectureFilter
from .models import Lecture
from .repository import LectureRepository
from .serializers import LectureSerializer
from .service import LectureService

IDEMPOTENCY_KEY_PARAMETER = OpenApiParameter(
    "Idempotency-Key",
    OpenApiTypes.STR,
    location=OpenApiParameter.HEADER,
    required=False,
    description="Reuse the same key and payload to safely retry this mutation.",
)


class LectureFilteringMixin:
    filter_backends = (
        DjangoFilterBackend,
        filters.SearchFilter,
        filters.OrderingFilter,
    )
    filterset_class = LectureFilter
    search_fields = ("title", "description", "course__title", "section__title")
    ordering_fields = ("order", "title", "created_at", "updated_at")
    ordering = ("order", "-created_at", "id")


@extend_schema_view(
    list=extend_schema(
        tags=["Lecture"],
        description="List all active lectures. Available for public view.",
    ),
    retrieve=extend_schema(
        tags=["Lecture"], description="Retrieve a specific lecture by its ID."
    ),
)
class LectureViewSet(LectureFilteringMixin, viewsets.ModelViewSet):
    """
    ViewSet for public-facing lecture listing and detail.
    """

    permission_classes = [AllowAny]
    queryset = LectureRepository.get_active_lectures()
    serializer_class = LectureSerializer
    lookup_field = "id"
    http_method_names = ["get", "head", "options"]


@extend_schema_view(
    list=extend_schema(
        responses=LectureSerializer(many=True),
        tags=["Lecture"],
        description="List all lectures for management. Admin sees all, instructors see their own.",
    ),
    retrieve=extend_schema(
        responses=LectureSerializer,
        tags=["Lecture"],
        description="Retrieve a specific lecture for management.",
    ),
    create=extend_schema(
        request=LectureSerializer,
        responses={201: LectureSerializer},
        parameters=[IDEMPOTENCY_KEY_PARAMETER],
        tags=["Lecture"],
        description=(
            "Create a lecture as a non-admin instructor. "
            "Course and section must belong to the instructor. Handles video processing "
            "and course updates. New lectures default to draft; only admins may set status."
        ),
    ),
    update=extend_schema(
        request=LectureSerializer,
        responses={200: LectureSerializer},
        parameters=[IDEMPOTENCY_KEY_PARAMETER],
        tags=["Lecture"],
        description=(
            "Instructors may edit their own lecture but must submit it for review "
            "before publication; admins may update only status."
        ),
    ),
    partial_update=extend_schema(
        request=LectureSerializer,
        responses={200: LectureSerializer},
        parameters=[IDEMPOTENCY_KEY_PARAMETER],
        tags=["Lecture"],
        description=(
            "Instructors may edit their own lecture but must submit it for review "
            "before publication; admins may update only status."
        ),
    ),
    destroy=extend_schema(
        responses={200: MessageSerializer},
        tags=["Lecture"],
        description=(
            "Admins soft-delete idempotently without restoring; "
            "instructors toggle soft deletion."
        ),
    ),
)
class AllLectureViewSet(
    InstructorSubmissionMixin,
    AdminStatusOnlyMixin,
    LectureFilteringMixin,
    viewsets.ModelViewSet,
):
    """
    ViewSet for administrator and instructor to manage all lectures.
    """

    admin_delete_status = status.HTTP_200_OK
    submission_label = "Lecture"
    permission_classes = [IsInstructorOrAdmin, IsAuthenticated]
    serializer_class = LectureSerializer

    queryset = Lecture.objects.none()

    def get_throttles(self):
        self.throttle_scope = (
            "lecture_upload"
            if getattr(self, "action", None) in {"create", "update", "partial_update"}
            else None
        )
        return super().get_throttles()

    def get_queryset(self):
        if self.request.user.is_admin:
            return LectureRepository.get_admin_lectures()
        return LectureRepository.get_instructor_lectures(self.request.user)

    def create(self, request, *args, **kwargs):
        return idempotent_mutation(
            request,
            scope="lecture:create",
            resource_model=Lecture,
            create_response=lambda: super(AllLectureViewSet, self).create(
                request, *args, **kwargs
            ),
        )

    def update(self, request, *args, **kwargs):
        return idempotent_mutation(
            request,
            scope=f"lecture:update:{kwargs.get('pk')}",
            resource_model=Lecture,
            create_response=lambda: super(AllLectureViewSet, self).update(
                request, *args, **kwargs
            ),
        )

    def partial_update(self, request, *args, **kwargs):
        return idempotent_mutation(
            request,
            scope=f"lecture:update:{kwargs.get('pk')}",
            resource_model=Lecture,
            create_response=lambda: super(AllLectureViewSet, self).partial_update(
                request, *args, **kwargs
            ),
        )

    def perform_create(self, serializer):
        # We let the service handle the creation logic including video processing
        # and course/section updates.
        serializer.instance = LectureService.create_lecture(
            user=self.request.user, validated_data=serializer.validated_data
        )
        audit_created(serializer.instance, serializer.validated_data)

    def _destroy_instructor(self, request, *args, **kwargs):
        instance = self.get_object()
        message = LectureService.toggle_lecture_status(instance)
        if "deleted" in message:
            notify_course_learners(
                instance.course,
                subject=f"Course update: {instance.course.title}",
                title="Course content was removed",
                message=(
                    f'The lecture "{instance.title}" in "{instance.course.title}" '
                    "is no longer available."
                ),
            )
        # Check if it was a deletion or activation for status code
        if "activated" in message:
            return Response({"message": message}, status=status.HTTP_200_OK)
        return Response({"message": message}, status=status.HTTP_200_OK)


@extend_schema_view(
    get=extend_schema(
        tags=["Lecture"],
        description="Retrieve all lectures belonging to a specific section slug.",
    ),
)
class LectureBySectionView(LectureFilteringMixin, ListAPIView):
    """
    API View to retrieve lectures associated with a specific section.
    """

    serializer_class = LectureSerializer
    permission_classes = [AllowAny]

    queryset = Lecture.objects.none()

    def get_queryset(self):
        lectures = LectureRepository.get_lectures_by_section_slug(self.kwargs["slug"])
        if not lectures.exists():
            raise Http404
        return lectures
