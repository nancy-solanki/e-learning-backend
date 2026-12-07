from rest_framework import serializers

from .models import AuditLog


class AuditLogSerializer(serializers.ModelSerializer):
    action_label = serializers.CharField(source="get_action_display", read_only=True)
    actor_id = serializers.UUIDField(read_only=True, allow_null=True)

    class Meta:
        model = AuditLog
        fields = (
            "id",
            "created_at",
            "category",
            "action",
            "action_label",
            "outcome",
            "actor_id",
            "actor_label",
            "actor_role",
            "target_type",
            "target_id",
            "target_label",
            "changes",
            "metadata",
            "ip_address",
            "user_agent",
        )
        read_only_fields = fields


class AuditLogPageSerializer(serializers.Serializer):
    count = serializers.IntegerField()
    next = serializers.URLField(allow_null=True)
    previous = serializers.URLField(allow_null=True)
    results = AuditLogSerializer(many=True)
