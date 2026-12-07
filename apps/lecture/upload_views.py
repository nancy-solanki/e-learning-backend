import re

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.models import AuditAction
from apps.audit.services import record_event
from apps.core.idempotency import IdempotencyConflict, request_fingerprint
from apps.core.permission import IsInstructorOrAdmin

from . import uploads
from .models import MultipartUploadSession


def _initiate_upload_once(user, data, request_key, fingerprint):
    with transaction.atomic():
        if request_key:
            get_user_model().objects.select_for_update().get(pk=user.pk)
            existing = MultipartUploadSession.objects.filter(
                user=user, request_key=request_key
            ).first()
            if existing:
                if existing.request_hash != fingerprint:
                    raise IdempotencyConflict()
                return {
                    "key": existing.object_key,
                    "upload_id": existing.upload_id,
                }, True
        upload = uploads.initiate_upload(
            user.pk, data["filename"], data["content_type"], data["kind"]
        )
        MultipartUploadSession.objects.create(
            user=user,
            object_key=upload["key"],
            upload_id=upload["upload_id"],
            request_key=request_key,
            request_hash=fingerprint,
        )
        return upload, False


class InitiateUploadSerializer(serializers.Serializer):
    filename = serializers.CharField(max_length=255)
    content_type = serializers.CharField(
        max_length=255, default="application/octet-stream"
    )
    kind = serializers.ChoiceField(choices=("video", "resource"), default="video")
    size = serializers.IntegerField(min_value=1)

    def validate_size(self, value):
        data = getattr(self, "initial_data", {})
        limit = (
            settings.MAX_LECTURE_RESOURCE_SIZE
            if data.get("kind") == "resource"
            else settings.MAX_LECTURE_VIDEO_SIZE
        )
        if value > limit:
            raise serializers.ValidationError("File exceeds the configured size limit.")
        return value

    def validate(self, attrs):
        if attrs["kind"] == "video" and not attrs["content_type"].startswith("video/"):
            raise serializers.ValidationError(
                {"content_type": "Video uploads need a video content type."}
            )
        return attrs


class UploadPartSerializer(serializers.Serializer):
    key = serializers.CharField(max_length=1024)
    upload_id = serializers.CharField(max_length=2048)
    part_number = serializers.IntegerField(min_value=1, max_value=10000)


class AbortUploadSerializer(serializers.Serializer):
    key = serializers.CharField(max_length=1024)
    upload_id = serializers.CharField(max_length=2048)


class CompleteUploadSerializer(serializers.Serializer):
    key = serializers.CharField(max_length=1024)
    upload_id = serializers.CharField(max_length=2048)
    parts = serializers.ListField(child=serializers.DictField(), min_length=1)

    def validate_parts(self, parts):
        for part in parts:
            if set(part) != {"ETag", "PartNumber"}:
                raise serializers.ValidationError(
                    "Each part needs ETag and PartNumber."
                )
            if (
                not isinstance(part["PartNumber"], int)
                or not 1 <= part["PartNumber"] <= 10000
            ):
                raise serializers.ValidationError("Invalid part number.")
            if not isinstance(part["ETag"], str) or not re.fullmatch(
                r'"?[a-fA-F0-9-]+"?', part["ETag"]
            ):
                raise serializers.ValidationError("Invalid part ETag.")
        if [p["PartNumber"] for p in parts] != sorted({p["PartNumber"] for p in parts}):
            raise serializers.ValidationError(
                "Parts must be unique and ordered by part number."
            )
        return parts


class ResourceDownloadSerializer(serializers.Serializer):
    key = serializers.CharField(max_length=1024)


class MultipartUploadView(APIView):
    permission_classes = [IsAuthenticated, IsInstructorOrAdmin]

    @extend_schema(
        request=InitiateUploadSerializer,
        responses={201: dict, 409: dict},
        parameters=[
            OpenApiParameter(
                "Idempotency-Key",
                OpenApiTypes.STR,
                location=OpenApiParameter.HEADER,
                required=False,
                description="Reuse this key and metadata to retry initiation.",
            )
        ],
    )
    def post(self, request):
        serializer = InitiateUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        request_key = request.headers.get("Idempotency-Key")
        fingerprint = request_fingerprint(data)
        if request_key and len(request_key) > 255:
            raise IdempotencyConflict(
                "Idempotency-Key must be 255 characters or fewer."
            )
        upload, replayed = _initiate_upload_once(
            request.user, data, request_key, fingerprint
        )
        response = Response(
            {
                **upload,
                "part_size": settings.S3_MULTIPART_PART_SIZE,
                "max_size": (
                    settings.MAX_LECTURE_RESOURCE_SIZE
                    if serializer.validated_data["kind"] == "resource"
                    else settings.MAX_LECTURE_VIDEO_SIZE
                ),
            },
            status=status.HTTP_201_CREATED,
        )
        response["Idempotency-Replayed"] = "true" if replayed else "false"
        return response

    @extend_schema(request=UploadPartSerializer, responses={200: dict})
    def put(self, request):
        serializer = UploadPartSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            url = uploads.sign_upload_part(
                request.user.pk, data["key"], data["upload_id"], data["part_number"]
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_403_FORBIDDEN)
        return Response({"url": url})

    @extend_schema(request=CompleteUploadSerializer, responses={200: dict})
    def patch(self, request):
        serializer = CompleteUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            with transaction.atomic():
                session = MultipartUploadSession.objects.select_for_update().get(
                    user=request.user,
                    object_key=data["key"],
                    upload_id=data["upload_id"],
                )
                completion_hash = request_fingerprint(data["parts"])
                if session.status == MultipartUploadSession.Status.COMPLETED:
                    if (
                        session.completion_hash is not None
                        and session.completion_hash != completion_hash
                    ):
                        raise IdempotencyConflict(
                            "Upload was completed with a different parts list."
                        )
                    etag = session.etag
                    if session.completion_hash is None:
                        session.completion_hash = completion_hash
                        session.save(update_fields=["completion_hash", "updated_at"])
                    replayed = True
                elif session.status != MultipartUploadSession.Status.INITIATED:
                    return Response(
                        {"detail": "Upload session is no longer active."}, status=409
                    )
                else:
                    etag = uploads.complete_upload(
                        request.user.pk,
                        data["key"],
                        data["upload_id"],
                        data["parts"],
                    )
                    session.status = MultipartUploadSession.Status.COMPLETED
                    session.completion_hash = completion_hash
                    session.etag = etag
                    session.save(
                        update_fields=[
                            "status",
                            "completion_hash",
                            "etag",
                            "updated_at",
                        ]
                    )
                    record_event(
                        AuditAction.LECTURE_MEDIA_UPLOADED,
                        target_type="upload",
                        target_id=session.pk,
                        target_label=session.object_key,
                        metadata={"object_key": session.object_key, "etag": etag},
                    )
                    replayed = False
        except MultipartUploadSession.DoesNotExist:
            return Response({"detail": "Upload session not found."}, status=404)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_403_FORBIDDEN)
        response = Response({"key": data["key"], "etag": etag})
        response["Idempotency-Replayed"] = "true" if replayed else "false"
        return response

    @extend_schema(request=UploadPartSerializer, responses={204: None})
    def delete(self, request):
        serializer = AbortUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            with transaction.atomic():
                session = MultipartUploadSession.objects.select_for_update().get(
                    user=request.user,
                    object_key=data["key"],
                    upload_id=data["upload_id"],
                )
                if session.status == MultipartUploadSession.Status.ABORTED:
                    return Response(status=status.HTTP_204_NO_CONTENT)
                if session.status == MultipartUploadSession.Status.COMPLETED:
                    return Response(
                        {"detail": "Completed uploads cannot be aborted."}, status=409
                    )
                completed_etag = uploads.abort_upload(
                    request.user.pk, data["key"], data["upload_id"]
                )
                if completed_etag:
                    session.status = MultipartUploadSession.Status.COMPLETED
                    session.etag = completed_etag
                    session.save(update_fields=["status", "etag", "updated_at"])
                    return Response(
                        {"detail": "Upload had already completed."}, status=409
                    )
                session.status = MultipartUploadSession.Status.ABORTED
                session.save(update_fields=["status", "updated_at"])
        except MultipartUploadSession.DoesNotExist:
            return Response({"detail": "Upload session not found."}, status=404)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_403_FORBIDDEN)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ResourceDownloadUrlView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(parameters=[ResourceDownloadSerializer], responses={200: dict})
    def get(self, request):
        serializer = ResourceDownloadSerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        try:
            url = uploads.create_download_url(serializer.validated_data["key"])
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({"url": url, "expires_in": settings.S3_PRESIGNED_URL_TTL})
