import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("lecture", "0003_s3_video_source"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="MultipartUploadSession",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("object_key", models.CharField(max_length=1024, unique=True)),
                ("upload_id", models.CharField(max_length=2048, unique=True)),
                (
                    "request_key",
                    models.CharField(blank=True, max_length=255, null=True),
                ),
                ("request_hash", models.CharField(max_length=64)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("initiated", "Initiated"),
                            ("completed", "Completed"),
                            ("aborted", "Aborted"),
                        ],
                        default="initiated",
                        max_length=16,
                    ),
                ),
                (
                    "completion_hash",
                    models.CharField(blank=True, max_length=64, null=True),
                ),
                ("etag", models.CharField(blank=True, max_length=255, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("user", "request_key"),
                        name="unique_user_multipart_request_key",
                    )
                ]
            },
        )
    ]
