import json
import math
import os
from decimal import ROUND_DOWN, Decimal

import razorpay
from django.db import IntegrityError, transaction
from django.db.models import Q

from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.core.email_notifications import queue_notification_email
from apps.coupon.models import Coupon
from apps.course.models import Course
from apps.enroll.repository import EnrollRepository
from apps.wallet.ledger import record_entry
from apps.wallet.models import Wallet
from apps.wallet.repository import WalletRepository

from .models import Order
from .repository import OrderRepository


class OrderService:
    """
    Service to handle business logic for Order.
    """

    @staticmethod
    def get_order_queryset():
        return OrderRepository.get_order_queryset()

    @staticmethod
    def get_user_orders(user):
        return OrderRepository.get_user_orders(user)

    @staticmethod
    def create_razorpay_order(total_paid, course_id, user):
        """
        Creates a Razorpay order for payment.
        """
        try:
            course = Course.objects.get(id=course_id)
        except Course.DoesNotExist:
            OrderService.notify_payment_failure(
                user,
                message="The selected course could not be found.",
            )
            raise ValueError("Course not found")

        if course.instructor == user:
            OrderService.notify_payment_failure(
                user,
                course=course,
                message="You cannot enroll in your own course.",
            )
            raise ValueError("You can't enroll in your own course!")

        enroll = (
            EnrollRepository.get_enrollments_by_course(course).filter(user=user).first()
        )
        if enroll:
            OrderService.notify_payment_failure(
                user,
                course=course,
                message="You are already enrolled in this course.",
            )
            raise ValueError("Already enrolled in this course!")

        razorpay_client = razorpay.Client(
            auth=(os.environ.get("RAZOR_KEY_ID"), os.environ.get("RAZOR_KEY_SECRET"))
        )

        try:
            payment = razorpay_client.order.create(
                {
                    "amount": int(total_paid) * 100,
                    "currency": "INR",
                    "payment_capture": "1",
                }
            )
        except Exception:
            OrderService.notify_payment_failure(
                user,
                course=course,
                message="No charge was completed. Please try again later.",
            )
            raise
        return payment

    @staticmethod
    def process_successful_payment(data, user):
        """Process a confirmation, returning the original result on safe retries."""
        try:
            return OrderService._process_successful_payment(data, user)
        except IntegrityError:
            # The unique payment ID is the concurrency guard when two identical
            # confirmations arrive before either transaction commits.
            response = data.get("response")
            try:
                response = (
                    json.loads(response) if isinstance(response, str) else response
                )
                payment_id = response.get("razorpay_payment_id")
                course_id = data.get("course")
                total = math.floor(float(data["total_paid"]))
            except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
                raise
            existing = Order.objects.filter(gateway_payment_id=payment_id).first()
            if (
                existing
                and existing.user_id == user.pk
                and str(existing.course_id) == str(course_id)
                and existing.total_paid == total
                and existing.status == Order.STATUS.SUCCESS
            ):
                return True, "Payment success"
            raise

    @staticmethod
    @transaction.atomic
    def _process_successful_payment(data, user):
        """
        Processes successful payment and updates related records.
        """
        try:
            total = math.floor(float(data["total_paid"]))
            course_id = data["course"]
        except (KeyError, ValueError, TypeError, OverflowError):
            OrderService.notify_payment_failure(
                user,
                message=(
                    "The payment details were invalid. Please retry with valid "
                    "course and amount information."
                ),
            )
            return False, "Invalid payment data"
        if total < 0:
            OrderService.notify_payment_failure(
                user,
                message="The payment amount was invalid. No charge was completed.",
            )
            return False, "Invalid payment amount"
        coupon_id = data.get("coupon")
        is_free = data.get("is_free", False)

        try:
            course = Course.objects.get(id=course_id)
        except Course.DoesNotExist:
            OrderService.notify_payment_failure(
                user,
                message="The selected course could not be found.",
            )
            return False, "Course not found"

        if course.instructor == user:
            OrderService.notify_payment_failure(
                user,
                course=course,
                message="You cannot enroll in your own course.",
            )
            return False, "You can't enroll in your own course!"

        if is_free and not course.is_free:
            OrderService.notify_payment_failure(
                user,
                course=course,
                message="This course is not marked as free.",
            )
            return False, "Course is not free"

        coupon = None
        if coupon_id:
            try:
                coupon = Coupon.objects.get(id=coupon_id)
            except Coupon.DoesNotExist:
                OrderService.notify_payment_failure(
                    user,
                    course=course,
                    message="The selected coupon could not be found.",
                )
                return False, "Coupon not found"

        if not is_free:
            try:
                res = (
                    json.loads(data["response"])
                    if isinstance(data["response"], str)
                    else data["response"]
                )
                verification_data = {
                    "razorpay_order_id": res.get("razorpay_order_id"),
                    "razorpay_payment_id": res.get("razorpay_payment_id"),
                    "razorpay_signature": res.get("razorpay_signature"),
                }

                razorpay_client = razorpay.Client(
                    auth=(
                        os.environ.get("RAZOR_KEY_ID"),
                        os.environ.get("RAZOR_KEY_SECRET"),
                    )
                )

                check = razorpay_client.utility.verify_payment_signature(
                    verification_data
                )

                if check is not True:
                    OrderService.notify_payment_failure(
                        user,
                        course=course,
                        message="The payment could not be verified. Please try again.",
                    )
                    return False, "Payment verification failed"
            except (json.JSONDecodeError, KeyError, Exception) as e:
                OrderService.notify_payment_failure(
                    user,
                    course=course,
                    message=f"Error processing payment response: {str(e)}",
                )
                return False, f"Error processing payment response: {str(e)}"

            payment_id = verification_data["razorpay_payment_id"]
            if not payment_id:
                return False, "Payment ID is missing"
            existing_order = Order.objects.filter(gateway_payment_id=payment_id).first()
            if existing_order:
                if (
                    existing_order.user_id == user.pk
                    and existing_order.course_id == course.pk
                    and existing_order.total_paid == total
                    and existing_order.status == Order.STATUS.SUCCESS
                ):
                    return True, "Payment success"
                return False, "Payment ID has already been processed"

        enroll = (
            EnrollRepository.get_enrollments_by_course(course).filter(user=user).first()
        )
        if enroll:
            if (
                is_free
                and Order.objects.filter(
                    user=user,
                    course=course,
                    is_free=True,
                    status=Order.STATUS.SUCCESS,
                ).exists()
            ):
                return True, "Payment success"
            OrderService.notify_payment_failure(
                user,
                course=course,
                message="You are already enrolled in this course.",
            )
            return False, "Already enrolled in this course!"

        if coupon:
            if not coupon.is_unlimited:
                coupon.used = coupon.used + 1
                coupon.save()

        order = OrderRepository.create_order(
            course=course,
            user=user,
            instructor=course.instructor,
            total_paid=total,
            is_free=is_free,
            coupon=coupon,
            gateway_payment_id=(
                verification_data["razorpay_payment_id"] if not is_free else None
            ),
        )

        enroll = EnrollRepository.create_enrollment(user=user, course=course)
        order.enroll = enroll
        order.save()

        admin_fee = math.floor(total * (10 / 100))
        instructor_earning = total - admin_fee

        order.admin_commission = admin_fee
        order.status = Order.STATUS.SUCCESS
        order.save()
        record_event(
            AuditAction.PAYMENT_SUCCEEDED,
            target=order,
            target_label=course.title,
            metadata={
                "course": course.pk,
                "total_paid": total,
                "is_free": is_free,
                "coupon": coupon.code if coupon else None,
                "admin_commission": admin_fee,
                "gateway_payment_id": order.gateway_payment_id,
            },
        )

        # Update Wallets
        site_wallet = WalletRepository.get_site_wallet()
        admin_wallets = Wallet.objects.filter(
            Q(user__is_superuser=True) | Q(user__groups__name="admin"),
            deleted_at__isnull=True,
        ).distinct()
        admin_wallets = list(admin_wallets.order_by("pk"))
        instructor_wallet = WalletRepository.get_wallet_by_user(course.instructor)

        if site_wallet and total:
            record_entry(
                site_wallet,
                reference=f"order:{order.pk}:site:{site_wallet.pk}",
                amount=total,
                kind="earning",
                description=course.title,
            )

        if instructor_wallet and instructor_earning:
            record_entry(
                instructor_wallet,
                reference=f"order:{order.pk}:instructor:{instructor_wallet.pk}",
                amount=instructor_earning,
                kind="earning",
                description=course.title,
            )

        if admin_wallets:
            count = len(admin_wallets)
            single_admin_earning = (Decimal(admin_fee) / count).quantize(
                Decimal("0.01"), rounding=ROUND_DOWN
            )
            remainder = Decimal(admin_fee) - single_admin_earning * count
            for index, wallet in enumerate(admin_wallets):
                share = single_admin_earning + (remainder if index == 0 else Decimal(0))
                if share:
                    record_entry(
                        wallet,
                        reference=f"order:{order.pk}:wallet:{wallet.pk}",
                        amount=share,
                        kind="earning",
                        description=course.title,
                    )

        transaction.on_commit(
            lambda: queue_notification_email(
                user,
                subject=f"Payment received: {course.title}",
                title="Payment successful",
                message=(
                    f'Your payment of INR {total} for "{course.title}" was successful. '
                    "Your enrollment is confirmed."
                ),
                preference_required=False,
            )
        )
        transaction.on_commit(
            lambda: queue_notification_email(
                course.instructor,
                subject=f"New learner in {course.title}",
                title="A learner enrolled in your course",
                message=(
                    f'{user.get_full_name() or user.email} enrolled in "{course.title}".'
                ),
            )
        )

        return True, "Payment success"

    @staticmethod
    def notify_payment_failure(user, *, course=None, message):
        course_title = course.title if course is not None else "your course"
        queue_notification_email(
            user,
            subject=f"Payment failed: {course_title}",
            title="Payment unsuccessful",
            message=f"Payment for {course_title} was not completed. {message}",
            preference_required=False,
        )
