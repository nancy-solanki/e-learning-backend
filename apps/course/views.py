from django.conf import settings
from django.db.models import Case, Count, IntegerField, Q, When
from django.http import Http404
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import filters, status, viewsets
from rest_framework.generics import ListAPIView
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from apps.category.models import Category
from apps.core.cache import PublicResponseCacheMixin
from apps.core.email_notifications import notify_course_learners
from apps.core.idempotency import idempotent_mutation
from apps.core.moderation import (
    AdminStatusOnlyMixin,
    InstructorSubmissionMixin,
    audit_created,
)
from apps.core.permission import IsInstructorOrAdmin, IsSuperuserOrReadOnly
from apps.core.schema import MessageSerializer
from apps.enroll.models import Enroll
from apps.localization.models import Localization
from apps.localization.serializers import LocalizationSerializer

from .filters import CourseFilter, ManagementCourseFilter
from .models import Course, Tag
from .search import search_course_ids
from .serializers import (
    CourseResponseSerializer,
    CourseSerializer,
    FilteredCourseSerializer,
    InstructorCourseResponseSerializer,
    TagSerializer,
)
from .service import CourseService

# Create your views here.

IDEMPOTENCY_KEY_PARAMETER = OpenApiParameter(
    "Idempotency-Key",
    OpenApiTypes.STR,
    location=OpenApiParameter.HEADER,
    required=False,
    description="Reuse the same key and payload to safely retry this mutation.",
)


class CourseSearchFilter(filters.SearchFilter):
    """Use OpenSearch for catalog terms while keeping ORM scope/filtering."""

    def filter_queryset(self, request, queryset, view):
        query = request.query_params.get(self.search_param, "").strip()
        if query and getattr(settings, "OPENSEARCH_ENABLED", False):
            ids = search_course_ids(query)
            if not ids:
                return queryset.none()
            queryset = (
                queryset.filter(pk__in=ids)
                .annotate(
                    _opensearch_rank=Case(
                        *[When(pk=pk, then=rank) for rank, pk in enumerate(ids)],
                        output_field=IntegerField(),
                    )
                )
                .order_by("_opensearch_rank")
            )
            queryset._opensearch_relevance = True
            return queryset
        return super().filter_queryset(request, queryset, view)


class CourseOrderingFilter(filters.OrderingFilter):
    def filter_queryset(self, request, queryset, view):
        is_popular = request.query_params.get("popular", "").lower() in {
            "true",
            "1",
            "yes",
        }
        if is_popular:
            queryset = queryset.annotate(
                _active_enrollment_count=Count(
                    "enroll", filter=Q(enroll__deleted_at__isnull=True)
                )
            )
            if not request.query_params.get(self.ordering_param):
                return queryset.order_by(
                    "-_active_enrollment_count", "-created_at", "-id"
                )
        elif getattr(
            queryset, "_opensearch_relevance", False
        ) and not request.query_params.get(self.ordering_param):
            return queryset
        return super().filter_queryset(request, queryset, view)


@extend_schema(
    tags=["Course"], description="List active localizations for course selection."
)
class CourseLocalizationListView(ListAPIView):
    permission_classes = [IsAuthenticated, IsInstructorOrAdmin]
    serializer_class = LocalizationSerializer
    queryset = Localization.objects.filter(deleted_at__isnull=True).order_by(
        "language_name", "country", "id"
    )


@extend_schema(
    tags=["Course"],
    description="List active tags for instructor course selection.",
)
class CourseTagListView(ListAPIView):
    permission_classes = [IsAuthenticated, IsInstructorOrAdmin]
    serializer_class = TagSerializer
    queryset = Tag.objects.none()

    def get_queryset(self):
        queryset = Tag.objects.filter(deleted_at__isnull=True)
        if not getattr(self.request.user, "is_admin", False):
            queryset = queryset.filter(
                courses__instructor=self.request.user,
                courses__deleted_at__isnull=True,
            )
        return queryset.distinct().order_by("name", "id")


class CourseFilteringMixin:
    search_fields = [
        "title",
        "short_description",
        "long_description",
        "categories__title",
        "tags__name",
        "instructor__first_name",
        "instructor__last_name",
        "requirements",
        "learn_description_points",
    ]
    filter_backends = (
        DjangoFilterBackend,
        CourseSearchFilter,
        CourseOrderingFilter,
    )
    filterset_class = CourseFilter
    ordering_fields = ("title", "price", "created_at", "updated_at")
    ordering = ("-created_at", "-id")

    def filter_queryset(self, queryset):
        queryset = super().filter_queryset(queryset)
        if getattr(
            self, "enrolled_filter_enabled", False
        ) and self.request.query_params.get("enrolled", "").lower() in {
            "true",
            "1",
            "yes",
        }:
            if not self.request.user.is_authenticated:
                return queryset.none()
            enrolled_course_ids = Enroll.objects.filter(
                user=self.request.user,
                deleted_at__isnull=True,
            ).values("course_id")
            queryset = queryset.filter(pk__in=enrolled_course_ids)
        return queryset


@extend_schema_view(
    list=extend_schema(
        tags=["Course"],
        description=(
            "List courses within this endpoint’s visibility scope. Public endpoints "
            "return published courses; management endpoints enforce instructor/admin access."
        ),
    ),
    retrieve=extend_schema(
        tags=["Course"], description="Retrieve a specific course by ID."
    ),
)
class CourseViewSet(
    PublicResponseCacheMixin, CourseFilteringMixin, viewsets.ModelViewSet
):
    enrolled_filter_enabled = True
    permission_classes = (IsSuperuserOrReadOnly,)
    serializer_class = FilteredCourseSerializer
    queryset = Course.objects.none()
    lookup_field = "slug"
    http_method_names = ["get", "head", "options"]

    def get_queryset(self):
        return CourseService.get_public_queryset()


@extend_schema_view(
    get=extend_schema(
        tags=["Course"],
        description=(
            "Retrieve a list of courses associated with a specific category, "
            "identified by its slug. Only courses belonging to active (non-deleted) "
            "categories are returned. The response includes filtered course data "
            "based on the requesting user's context."
        ),
    ),
)
class CourseByCategoryView(PublicResponseCacheMixin, CourseFilteringMixin, ListAPIView):
    serializer_class = FilteredCourseSerializer
    queryset = Course.objects.none()
    permission_classes = [AllowAny]

    def get_queryset(self):
        category = Category.objects.filter(
            deleted_at__isnull=True, slug=self.kwargs["slug"]
        ).first()
        if not category:
            raise Http404
        return CourseService.get_courses_by_category(category)


@extend_schema_view(
    list=extend_schema(
        responses=CourseResponseSerializer(many=True),
        tags=["Course"],
        description=(
            "List courses within this endpoint’s visibility scope. Public endpoints "
            "return published courses; management endpoints enforce instructor/admin access."
        ),
    ),
    retrieve=extend_schema(
        responses=CourseResponseSerializer,
        tags=["Course"],
        description="Retrieve a specific course by ID.",
    ),
    create=extend_schema(
        responses={201: CourseResponseSerializer},
        parameters=[IDEMPOTENCY_KEY_PARAMETER],
        tags=["Course"],
        description=(
            "Create a course as an instructor. Ownership is assigned to the "
            "authenticated user."
        ),
    ),
    update=extend_schema(
        responses={200: CourseResponseSerializer},
        parameters=[IDEMPOTENCY_KEY_PARAMETER],
        tags=["Course"],
        description=(
            "Instructors may edit their own course but must submit it for review "
            "before publication; admins may update only status."
        ),
    ),
    partial_update=extend_schema(
        responses={200: CourseResponseSerializer},
        parameters=[IDEMPOTENCY_KEY_PARAMETER],
        tags=["Course"],
        description=(
            "Instructors may edit their own course but must submit it for review "
            "before publication; admins may update only status."
        ),
    ),
    destroy=extend_schema(
        responses={200: MessageSerializer, 204: None},
        tags=["Course"],
        description=(
            "Admins soft-delete idempotently without restoring; "
            "instructors toggle soft deletion."
        ),
    ),
)
class AllCourseViewSet(
    InstructorSubmissionMixin,
    AdminStatusOnlyMixin,
    CourseFilteringMixin,
    viewsets.ModelViewSet,
):
    submission_label = "Course"
    permission_classes = [IsAuthenticated, IsInstructorOrAdmin]
    serializer_class = CourseSerializer
    queryset = Course.objects.none()
    filterset_class = ManagementCourseFilter

    @extend_schema(
        responses=InstructorCourseResponseSerializer(many=True),
        parameters=[
            OpenApiParameter(
                "category", OpenApiTypes.UUID, description="Filter by category ID."
            ),
            OpenApiParameter(
                "category_slug",
                OpenApiTypes.STR,
                description="Filter by category slug (case-insensitive).",
            ),
            OpenApiParameter("tag", OpenApiTypes.UUID, description="Filter by tag ID."),
            OpenApiParameter(
                "tag_slug",
                OpenApiTypes.STR,
                description="Filter by tag slug (case-insensitive).",
            ),
            OpenApiParameter(
                "price_min",
                OpenApiTypes.NUMBER,
                description="Minimum course price, inclusive.",
            ),
            OpenApiParameter(
                "price_max",
                OpenApiTypes.NUMBER,
                description="Maximum course price, inclusive.",
            ),
            OpenApiParameter(
                "is_free", OpenApiTypes.BOOL, description="Filter free courses."
            ),
            OpenApiParameter(
                "is_best_seller", OpenApiTypes.BOOL, description="Filter best sellers."
            ),
            OpenApiParameter(
                "enrolled",
                OpenApiTypes.BOOL,
                description="Filter to courses the authenticated user is enrolled in.",
            ),
            OpenApiParameter(
                "popular",
                OpenApiTypes.BOOL,
                description="Order courses by active enrollment count when true.",
            ),
            OpenApiParameter(
                "status", OpenApiTypes.STR, description="Filter by course status."
            ),
            OpenApiParameter(
                "search",
                OpenApiTypes.STR,
                description=(
                    "Search course title, descriptions, categories, tags, instructor name, "
                    "requirements, and learning points."
                ),
            ),
            OpenApiParameter(
                "ordering",
                OpenApiTypes.STR,
                description=(
                    "Order by title, price, created_at, or updated_at; prefix with '-' "
                    "for descending order."
                ),
            ),
            OpenApiParameter(
                "page",
                OpenApiTypes.INT,
                description="Page number (20 records per page).",
            ),
        ],
        description=(
            "List courses in the authenticated user's management scope. Instructors "
            "see their own courses; admins see all courses. Filters are applied "
            "within that scope. The response is paginated with count, next, previous, "
            "and results fields."
        ),
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    def get_queryset(self, *args, **kwargs):
        return CourseService.get_queryset_for_user(self.request.user)

    def create(self, request, *args, **kwargs):
        return idempotent_mutation(
            request,
            scope="course:create",
            resource_model=Course,
            create_response=lambda: super(AllCourseViewSet, self).create(
                request, *args, **kwargs
            ),
        )

    def update(self, request, *args, **kwargs):
        return idempotent_mutation(
            request,
            scope=f"course:update:{kwargs.get('pk')}",
            resource_model=Course,
            create_response=lambda: super(AllCourseViewSet, self).update(
                request, *args, **kwargs
            ),
        )

    def partial_update(self, request, *args, **kwargs):
        return idempotent_mutation(
            request,
            scope=f"course:update:{kwargs.get('pk')}",
            resource_model=Course,
            create_response=lambda: super(AllCourseViewSet, self).partial_update(
                request, *args, **kwargs
            ),
        )

    def perform_create(self, serializer):
        course = serializer.save(instructor=self.request.user)
        audit_created(course, serializer.validated_data)

    def _destroy_instructor(self, request, *args, **kwargs):
        instance = self.get_object()
        CourseService.toggle_course_status(instance)
        if instance.is_deleted:
            notify_course_learners(
                instance,
                subject=f"Course update: {instance.title}",
                title="A course you are enrolled in was removed",
                message=(
                    f'The course "{instance.title}" is no longer available. '
                    "Contact support if you believe this is a mistake."
                ),
            )
            return Response(
                {"message": "Deleted successfully"}, status=status.HTTP_204_NO_CONTENT
            )
        return Response(
            {"message": "Activated successfully"}, status=status.HTTP_200_OK
        )
