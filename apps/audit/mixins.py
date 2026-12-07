from .models import AuditAction
from .services import record_changes, record_created, record_event, snapshot


class AuditedModelMixin:
    """Record ``<audit_subject>.created`` and ``.updated`` around DRF saves."""

    audit_subject = ""

    def audit_action(self, verb):
        return AuditAction(f"{self.audit_subject}.{verb}")

    def perform_create(self, serializer):
        super().perform_create(serializer)
        record_created(
            self.audit_action("created"), serializer.instance, serializer.validated_data
        )

    def perform_update(self, serializer):
        before = snapshot(serializer.instance, serializer.validated_data)
        super().perform_update(serializer)
        record_changes(self.audit_action("updated"), serializer.instance, before)

    def audit_deleted_or_restored(self, instance):
        verb = "deleted" if instance.is_deleted else "restored"
        record_event(self.audit_action(verb), target=instance)
