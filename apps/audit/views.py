from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import filters, generics

from apps.core.permission import IsSuperuser

from .filters import AuditLogFilter
from .models import AuditLog
from .serializers import AuditLogPageSerializer, AuditLogSerializer


@extend_schema_view(
    get=extend_schema(
        tags=["Audit"],
        description=(
            "Administrator-only, newest-first list of audit entries. Filter by "
            "category, action, outcome, actor (user UUID), target_type, "
            "target_id, or inclusive creation dates (created_at_after/before). "
            "Search by actor, target, action, or IP address. Order by "
            "created_at (prefix with '-' for descending). Entries are "
            "append-only and cannot be changed through the API."
        ),
        responses={200: AuditLogPageSerializer},
    ),
)
class AuditLogListView(generics.ListAPIView):
    permission_classes = [IsSuperuser]
    serializer_class = AuditLogSerializer
    queryset = AuditLog.objects.all()
    filter_backends = (
        DjangoFilterBackend,
        filters.SearchFilter,
        filters.OrderingFilter,
    )
    filterset_class = AuditLogFilter
    search_fields = (
        "actor_label",
        "target_label",
        "target_id",
        "action",
        "ip_address",
    )
    ordering_fields = ("created_at",)
    ordering = ("-created_at",)


@extend_schema_view(
    get=extend_schema(
        tags=["Audit"],
        description="Administrator-only details of one audit entry.",
    ),
)
class AuditLogDetailView(generics.RetrieveAPIView):
    permission_classes = [IsSuperuser]
    serializer_class = AuditLogSerializer
    queryset = AuditLog.objects.all()
