from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import filters, generics, mixins, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.models import AuditAction, AuditOutcome
from apps.audit.services import record_event
from apps.core.permission import IsSuperuser
from apps.core.schema import ErrorSerializer, ErrorsSerializer

from .filters import OrderFilter
from .models import Order
from .schema import (
    MakePaymentSerializer,
    PaymentResultSerializer,
    RazorpayOrderSerializer,
    SuccessPaymentSerializer,
)
from .serializers import OrderSerializer
from .service import OrderService


class OrderFilteringMixin:
    filter_backends = (
        DjangoFilterBackend,
        filters.SearchFilter,
        filters.OrderingFilter,
    )
    filterset_class = OrderFilter
    search_fields = (
        "id",
        "course__title",
        "user__username",
        "user__first_name",
        "user__last_name",
        "user__email",
        "instructor__username",
        "instructor__first_name",
        "instructor__last_name",
        "instructor__email",
        "coupon__code",
    )
    ordering_fields = ("created_at", "total_paid")
    ordering = ("-created_at",)


ORDER_FILTER_DESCRIPTION = (
    " Filter by status, is_free, course/user/instructor/coupon UUID, "
    "total_paid_min/max, or inclusive creation dates "
    "(created_at_after/before). Search by order ID, course title, username, "
    "name, email, or coupon code. Order by created_at or total_paid "
    "(prefix with '-' for descending)."
)


@extend_schema_view(
    get=extend_schema(
        tags=["Order"],
        description=(
            "Retrieve orders visible to the caller: admins see all active orders; "
            "users see their own orders. Instructors do not have access to order records."
        )
        + ORDER_FILTER_DESCRIPTION,
    ),
)
class OrderView(OrderFilteringMixin, mixins.ListModelMixin, generics.GenericAPIView):
    permission_classes = [IsSuperuser]
    serializer_class = OrderSerializer
    queryset = Order.objects.none()

    def get_queryset(self):
        return OrderService.get_order_queryset()

    def get(self, request, *args, **kwargs):
        return self.list(request, *args, **kwargs)


@extend_schema_view(
    get=extend_schema(
        tags=["Order"], description="Retrieve details of a specific order by ID."
    ),
)
class SingleOrderView(mixins.RetrieveModelMixin, generics.GenericAPIView):
    permission_classes = [IsSuperuser]
    serializer_class = OrderSerializer
    queryset = Order.objects.none()

    def get_queryset(self):
        return OrderService.get_order_queryset()

    def get(self, request, *args, **kwargs):
        return self.retrieve(request, *args, **kwargs)


class MakePayment(APIView):
    throttle_scope = "payment_create"
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["Payment"],
        description="Initiate a payment and create a Razorpay order.",
        request=MakePaymentSerializer,
        responses={
            201: RazorpayOrderSerializer,
            400: ErrorsSerializer,
            500: ErrorsSerializer,
        },
    )
    def post(self, request, format=None):
        total_paid = request.data.get("total_paid")
        course_id = request.data.get("course")

        if not total_paid or not course_id:
            return Response(
                {"errors": ["Missing total_paid or course id"]},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            payment = OrderService.create_razorpay_order(
                total_paid, course_id, request.user
            )
            return Response(payment, status=status.HTTP_201_CREATED)
        except ValueError as e:
            return Response({"errors": [str(e)]}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response(
                {"errors": [str(e)]}, status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


class SuccessPayment(APIView):
    throttle_scope = "payment_verify"
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["Payment"],
        description=(
            "Verify a successful payment and complete the order and enrollment. "
            "Retrying the same verified Razorpay payment for the same user, course, "
            "and amount returns the same success response without repeating side effects."
        ),
        request=SuccessPaymentSerializer,
        responses={200: PaymentResultSerializer, 400: ErrorSerializer},
    )
    def post(self, request, format=None):
        success, message = OrderService.process_successful_payment(
            request.data, request.user
        )

        if success:
            return Response({"data": message}, status=status.HTTP_200_OK)
        record_event(
            AuditAction.PAYMENT_FAILED,
            outcome=AuditOutcome.FAILURE,
            target_type="course",
            target_id=str(request.data.get("course") or ""),
            metadata={
                "reason": message,
                "total_paid": request.data.get("total_paid"),
                "coupon": request.data.get("coupon"),
            },
        )
        return Response({"error": message}, status=status.HTTP_400_BAD_REQUEST)
