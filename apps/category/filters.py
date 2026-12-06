import django_filters
from django.db.models import Count, Q
from rest_framework import filters

from .models import Category


class CategoryFilter(django_filters.FilterSet):
    title = django_filters.CharFilter(lookup_expr="iexact")
    slug = django_filters.CharFilter(lookup_expr="iexact")
    popular = django_filters.BooleanFilter(method="filter_popular")

    def filter_popular(self, queryset, name, value):
        if not value:
            return queryset
        return queryset.annotate(
            _active_enrollment_count=Count(
                "category__enroll",
                filter=Q(
                    category__deleted_at__isnull=True,
                    category__status="published",
                    category__instructor__status="AC",
                    category__enroll__deleted_at__isnull=True,
                ),
                distinct=True,
            )
        )

    class Meta:
        model = Category
        fields = ("title", "slug")


class CategoryOrderingFilter(filters.OrderingFilter):
    def filter_queryset(self, request, queryset, view):
        is_popular = request.query_params.get("popular", "").lower() in {
            "true",
            "1",
            "yes",
        }
        if is_popular and not request.query_params.get(self.ordering_param):
            if not hasattr(queryset, "_active_enrollment_count"):
                queryset = CategoryFilter(
                    data=request.query_params, queryset=queryset
                ).qs
            return queryset.order_by("-_active_enrollment_count", "-created_at", "-id")
        return super().filter_queryset(request, queryset, view)
