from django.urls import include, path

from apps.course.views import CourseTagListView

urlpatterns = [
    path("dashboard/", include("apps.common.urls")),
    path("auth/", include("apps.auth.urls", namespace="auth")),
    path("users/", include("apps.users.urls", namespace="user")),
    path("category/", include("apps.category.urls", namespace="category")),
    path("bank/", include("apps.bank.urls", namespace="bank")),
    path("localization/", include("apps.localization.urls", namespace="localization")),
    path("wallet/", include("apps.wallet.urls", namespace="wallet")),
    path("course/", include("apps.course.urls", namespace="course")),
    path("tag/", CourseTagListView.as_view(), name="tag-list"),
    path("section/", include("apps.section.urls", namespace="section")),
    path("lecture/", include("apps.lecture.urls", namespace="lecture")),
    path("coupon/", include("apps.coupon.urls", namespace="coupon")),
    path("enroll/", include("apps.enroll.urls", namespace="enroll")),
    path("order/", include("apps.order.urls", namespace="order")),
    path("transaction/", include("apps.transaction.urls", namespace="transaction")),
    path("rating/", include("apps.rating.urls", namespace="rating")),
    path("audit/", include("apps.audit.urls", namespace="audit")),
]
