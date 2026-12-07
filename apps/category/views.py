from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import filters, status, viewsets
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response

from apps.audit.models import AuditAction
from apps.audit.services import record_changes, record_created, record_event, snapshot
from apps.core.permission import IsSuperuserOrReadOnly

from .filters import CategoryFilter, CategoryOrderingFilter
from .models import Category
from .pagination import CategoryPagination
from .schema import CategoryUploadSerializer
from .serializers import CategorySerializer
from .service import CategoryService


@extend_schema_view(
    list=extend_schema(tags=["Category"]),
    retrieve=extend_schema(tags=["Category"]),
    create=extend_schema(tags=["Category"], request=CategoryUploadSerializer),
    update=extend_schema(tags=["Category"], request=CategoryUploadSerializer),
    partial_update=extend_schema(tags=["Category"], request=CategoryUploadSerializer),
    destroy=extend_schema(tags=["Category"]),
)
class CategoryViewSet(viewsets.ModelViewSet):
    permission_classes = (IsSuperuserOrReadOnly,)
    serializer_class = CategorySerializer
    queryset = Category.objects.none()
    lookup_field = "slug"
    filter_backends = (
        DjangoFilterBackend,
        CategoryOrderingFilter,
        filters.SearchFilter,
    )
    filterset_class = CategoryFilter
    pagination_class = CategoryPagination
    search_fields = ["title", "slug", "description"]
    ordering_fields = ["created_at", "title"]
    ordering = ["-created_at", "-id"]
    parser_classes = (MultiPartParser,)

    def get_queryset(self):
        return CategoryService.get_queryset_for_user(self.request.user)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            file_instance = CategoryService.upload_thumbnail(
                request.FILES.getlist("thumbnail")
            )
        except ValueError as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        serializer.save(user=request.user, thumbnail=file_instance)
        record_created(
            AuditAction.CATEGORY_CREATED,
            serializer.instance,
            [*serializer.validated_data, "thumbnail"],
        )
        CategoryService.notify_instructors(serializer.instance, event="created")
        headers = self.get_success_headers(serializer.data)
        return Response(
            serializer.data, status=status.HTTP_201_CREATED, headers=headers
        )

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        instance = self.get_object()

        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        previous_title = instance.title
        thumbnail = request.FILES.getlist("thumbnail")
        if not thumbnail and not partial:
            return Response(
                {"detail": "Thumbnail is required."}, status=status.HTTP_400_BAD_REQUEST
            )
        save_kwargs = {}
        if thumbnail:
            try:
                save_kwargs["thumbnail"] = CategoryService.upload_thumbnail(thumbnail)
            except ValueError as e:
                return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        before = snapshot(instance, [*serializer.validated_data, *save_kwargs])
        serializer.save(**save_kwargs)
        record_changes(AuditAction.CATEGORY_UPDATED, instance, before)
        if instance.title != previous_title:
            CategoryService.notify_instructors(
                instance,
                event="renamed",
                previous_title=previous_title,
            )
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_200_OK, headers=headers)

    def destroy(self, request, *args, **kwargs):
        category = self.get_object()
        CategoryService.notify_instructors(category, event="deleted")
        CategoryService.delete_category(category)
        record_event(AuditAction.CATEGORY_DELETED, target=category)
        return Response(status=status.HTTP_204_NO_CONTENT)
