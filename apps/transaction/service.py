from django.db import IntegrityError, transaction

from apps.core.email_notifications import queue_notification_email

from .models import Transaction
from .repository import TransactionRepository


class TransactionService:
    """
    Service to handle business logic for Transaction.
    """

    @staticmethod
    def get_transaction_queryset():
        return TransactionRepository.get_transaction_queryset()

    @staticmethod
    def get_user_transactions(user):
        return TransactionRepository.get_user_transactions(user)

    @staticmethod
    def get_admin_transactions():
        return TransactionRepository.get_admin_transactions()

    @staticmethod
    def get_instructor_transactions(user):
        return TransactionRepository.get_instructor_transactions(user)

    @staticmethod
    def create_transaction(
        user,
        amount,
        transaction_type,
        status="pending",
        wallet=None,
        description=None,
        tx_id=None,
    ):
        """
        Creates a new transaction.
        """
        values = dict(
            user=user,
            amount=amount,
            transaction_type=transaction_type,
            status=status,
            wallet=wallet,
            description=description,
            tx_id=tx_id,
        )
        if tx_id:
            existing = Transaction.objects.filter(tx_id=tx_id).first()
            if existing:
                if TransactionService._same_transaction(existing, values):
                    return existing
                raise ValueError("Transaction ID already used for different details")
        try:
            with transaction.atomic():
                return TransactionRepository.create_transaction(**values)
        except IntegrityError:
            if tx_id:
                existing = Transaction.objects.filter(tx_id=tx_id).first()
                if existing and TransactionService._same_transaction(existing, values):
                    return existing
            raise

    @staticmethod
    def _same_transaction(existing, values):
        return all(
            getattr(existing, field) == value
            for field, value in values.items()
            if field not in {"tx_id", "status"}
        )

    @staticmethod
    def update_transaction_status(transaction_record, status):
        """Updates the status of a transaction."""
        with transaction.atomic():
            transaction = Transaction.objects.select_for_update().get(
                pk=transaction_record.pk
            )
            return TransactionService._update_locked_transaction(transaction, status)

    @staticmethod
    def _update_locked_transaction(transaction, status):
        previous_status = transaction.status
        transaction = TransactionRepository.update_transaction(
            transaction, status=status
        )
        if previous_status != transaction.status:
            queue_notification_email(
                transaction.user,
                subject=f"Payment status: {transaction.status}",
                title=f"Payment {transaction.status}",
                message=(
                    f"Your transaction for INR {transaction.amount} is now "
                    f"{transaction.status}. {transaction.description or ''}"
                ),
                preference_required=False,
            )
        return transaction
