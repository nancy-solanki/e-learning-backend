from io import BytesIO

import pytest
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from apps.category.tests.factories import CategoryFactory
from apps.course.models import Course, Tag
from apps.course.tests.factories import CourseFactory
from apps.localization.tests.factories import LocalizationFactory
from apps.users.tests.factories import UserFactory

pytestmark = pytest.mark.django_db
PUBLIC = "/api/v1/course/"
MANAGE = PUBLIC + "instructor/all/"


def test_management_admin_list_includes_deleted_and_all_owners(client):
    courses = [CourseFactory(status="draft"), CourseFactory(status="rejected")]
    courses[1].soft_delete()
    admin = UserFactory()
    admin.groups.add(Group.objects.get_or_create(name="admin")[0])
    client.force_authenticate(admin)
    response = client.get(MANAGE)
    assert response.data["count"] == 2
    assert {row["id"] for row in response.data["results"]} == {
        str(course.pk) for course in courses
    }
    response = client.get(MANAGE, {"status": "rejected"})
    assert response.data["results"][0]["deleted_at"] is not None


def test_public_list_detail_search(client, course):
    assert client.get(PUBLIC).data["count"] == 0
    course.status = "published"
    course.save()
    assert client.get(PUBLIC + course.slug + "/").status_code == 200
    assert client.get(PUBLIC, {"search": course.title}).data["count"] == 1
    assert client.get(PUBLIC, {"search": "no match"}).data["count"] == 0


def test_category_lookup(client, course):
    category = CategoryFactory()
    course.categories.add(category)
    course.status = "published"
    course.save()
    response = client.get(PUBLIC + f"category/{category.slug}/")
    assert response.status_code == 200
    assert [row["id"] for row in response.data["results"]] == [str(course.pk)]
    assert client.get(PUBLIC + "category/missing/").status_code == 404


@pytest.mark.parametrize("method", ["get", "post", "patch", "delete"])
def test_management_requires_auth(client, course, method):
    target = MANAGE if method in ("get", "post") else MANAGE + f"{course.pk}/"
    assert getattr(client, method)(target).status_code == 401


def thumbnail_upload():
    output = BytesIO()
    Image.new("RGB", (2, 2)).save(output, format="PNG")
    return SimpleUploadedFile(
        "thumbnail.png", output.getvalue(), content_type="image/png"
    )


def mock_s3_upload(mocker, *, error=None):
    s3 = mocker.Mock()
    mocker.patch("apps.common.service.settings.AWS_STORAGE_BUCKET_NAME", "test-bucket")
    mocker.patch(
        "apps.common.service.settings.CLOUDFRONT_DOMAIN", "https://example.com"
    )
    if error:
        mocker.patch("apps.common.service.boto3.client", side_effect=error)
    else:
        mocker.patch("apps.common.service.boto3.client", return_value=s3)
    return s3


def test_instructor_create_update_and_delete(client, instructor, mocker):
    client.force_authenticate(instructor)
    s3 = mock_s3_upload(mocker)
    existing_tag = Tag.objects.create(name="Python")
    category = CategoryFactory()
    localization = LocalizationFactory()
    payload = {
        "title": "New",
        "short_description": "Short",
        "long_description": "Long",
        "learn_description_points": "Basics",
        "requirements": "None",
        "thumbnail": thumbnail_upload(),
        "categories": [str(category.pk)],
        "localization": str(localization.pk),
        "tags": ["python", "Django", "Python"],
    }
    response = client.post(MANAGE, payload, format="multipart")
    assert response.status_code == 201, response.data
    course = Course.objects.get(pk=response.data["id"])
    assert course.instructor == instructor
    assert course.status == Course.Status.DRAFT
    assert course.localization == localization
    assert str(response.data["localization"]) == str(localization.pk)
    key = s3.put_object.call_args.kwargs["Key"]
    assert response.data["thumbnail"]["url"] == f"https://example.com/{key}"
    assert {tag["name"] for tag in response.data["tags"]} == {"Python", "Django"}
    assert existing_tag in course.tags.all()
    assert Tag.objects.count() == 2
    assert key.startswith("course/")
    target = MANAGE + f"{course.pk}/"
    assert client.patch(target, {"title": "Updated"}, format="json").status_code == 200
    course.refresh_from_db()
    assert course.title == "Updated"
    assert client.delete(target).status_code == 204
    course.refresh_from_db()
    assert course.is_deleted


def test_instructor_submits_course_for_admin_review(client, course):
    client.force_authenticate(course.instructor)
    target = MANAGE + f"{course.pk}/"
    response = client.patch(target, {"status": Course.Status.PUBLISHED}, format="json")
    assert response.status_code == 400
    assert "status" in response.data

    response = client.post(target + "submit/")
    assert response.status_code == 200
    assert response.data["status"] == Course.Status.IN_REVIEW
    assert "published once an admin approves" in response.data["message"]
    course.refresh_from_db()
    assert course.status == Course.Status.IN_REVIEW
    assert client.get(PUBLIC + f"{course.slug}/").status_code == 404

    admin = UserFactory()
    admin.groups.add(Group.objects.get_or_create(name="admin")[0])
    client.force_authenticate(admin)
    response = client.patch(target, {"status": Course.Status.PUBLISHED}, format="json")
    assert response.status_code == 200
    assert client.get(PUBLIC + f"{course.slug}/").status_code == 200


def test_update_thumbnail_and_clear_tags(client, course, mocker):
    client.force_authenticate(course.instructor)
    course.tags.add(Tag.objects.create(name="Python"))
    original_thumbnail = course.thumbnail_id
    target = MANAGE + f"{course.pk}/"
    response = client.patch(target, {"title": "Updated"}, format="multipart")
    assert response.status_code == 200
    course.refresh_from_db()
    assert course.thumbnail_id == original_thumbnail
    assert course.tags.count() == 1
    mock_s3_upload(mocker)
    response = client.patch(
        target, {"thumbnail": thumbnail_upload(), "tags": "[]"}, format="multipart"
    )
    assert response.status_code == 200, response.data
    assert response.data["tags"] == []
    assert response.data["thumbnail"]["id"] != str(original_thumbnail)


@pytest.mark.parametrize("tags", ['["Python", "Django"]', ["Python", "Django"]])
def test_multipart_tag_names(client, course, tags):
    client.force_authenticate(course.instructor)
    response = client.patch(
        MANAGE + f"{course.pk}/", {"tags": tags}, format="multipart"
    )
    assert response.status_code == 200, response.data
    assert {tag["name"] for tag in response.data["tags"]} == {"Python", "Django"}


def test_upload_failure_does_not_change_course_or_create_tags(client, course, mocker):
    client.force_authenticate(course.instructor)
    original_thumbnail = course.thumbnail_id
    mock_s3_upload(mocker, error=ValueError("Upload failed"))
    response = client.patch(
        MANAGE + f"{course.pk}/",
        {"thumbnail": thumbnail_upload(), "tags": ["New"]},
        format="multipart",
    )
    assert response.status_code == 400
    assert "thumbnail" in response.data
    course.refresh_from_db()
    assert course.thumbnail_id == original_thumbnail
    assert not Tag.objects.exists()


@pytest.mark.parametrize(
    "payload", [{"tags": ["!!!"]}, {"tags": "[invalid"}, {"thumbnail": "not-a-file"}]
)
def test_invalid_upload_payload(client, course, payload):
    client.force_authenticate(course.instructor)
    response = client.patch(MANAGE + f"{course.pk}/", payload, format="multipart")
    assert response.status_code == 400


def test_foreign_course_hidden_and_student_denied(client, instructor):
    foreign = CourseFactory()
    client.force_authenticate(instructor)
    assert client.patch(MANAGE + f"{foreign.pk}/", {}).status_code == 404
    client.force_authenticate(UserFactory())
    assert client.get(MANAGE).status_code == 403


def test_admin_delete_does_not_restore(client, course):
    user = UserFactory()
    user.groups.add(Group.objects.get_or_create(name="admin")[0])
    course.soft_delete()
    client.force_authenticate(user)
    assert client.delete(MANAGE + f"{course.pk}/").status_code == 204
    course.refresh_from_db()
    assert course.is_deleted


@pytest.mark.parametrize("endpoint", [PUBLIC, "category", MANAGE])
def test_combined_course_filters(client, instructor, endpoint):
    from apps.course.models import Tag

    category = CategoryFactory()
    tag = Tag.objects.create(name="Web development")
    matching = CourseFactory(
        instructor=instructor,
        title="Django basics",
        status="published",
        price=100,
        is_best_seller=True,
    )
    matching.categories.add(category)
    matching.tags.add(tag)
    other = CourseFactory(instructor=instructor, status="published", price=200)
    other.categories.add(category)
    if endpoint == MANAGE:
        client.force_authenticate(instructor)
    elif endpoint == "category":
        endpoint = PUBLIC + f"category/{category.slug}/"
    response = client.get(
        endpoint,
        {
            "search": "django",
            "category": str(category.pk),
            "category_slug": category.slug,
            "tag": str(tag.pk),
            "tag_slug": tag.slug,
            "instructor": str(instructor.pk),
            "price_min": 100,
            "price_max": 100,
            "is_free": "false",
            "is_best_seller": "true",
        },
    )
    assert response.status_code == 200, response.data
    assert [row["id"] for row in response.data["results"]] == [str(matching.pk)]


def test_filters_preserve_public_visibility(client):
    published = CourseFactory(status="published", is_free=True)
    CourseFactory(status="draft", is_free=True)
    deleted = CourseFactory(status="published", is_free=True)
    deleted.soft_delete()
    inactive = CourseFactory(status="published", is_free=True)
    inactive.instructor.status = "IA"
    inactive.instructor.save()
    response = client.get(PUBLIC, {"is_free": "true"})
    assert [row["id"] for row in response.data["results"]] == [str(published.pk)]


def test_popular_and_enrolled_course_filters(client):
    from apps.enroll.models import Enroll

    popular = CourseFactory(status="published")
    less_popular = CourseFactory(status="published")
    Enroll.objects.create(course=popular, user=UserFactory())
    Enroll.objects.create(course=popular, user=UserFactory())
    Enroll.objects.create(course=less_popular, user=UserFactory())

    response = client.get(PUBLIC, {"popular": "true"})
    assert [row["id"] for row in response.data["results"]][:2] == [
        str(popular.pk),
        str(less_popular.pk),
    ]
    response = client.get(PUBLIC, {"enrolled": "true"})
    assert response.data["count"] == 0

    learner = UserFactory()
    Enroll.objects.create(course=popular, user=learner)
    client.force_authenticate(learner)
    response = client.get(PUBLIC, {"enrolled": "true"})
    assert [row["id"] for row in response.data["results"]] == [str(popular.pk)]


def test_search_and_popular_combination_orders_search_results(client, mocker):
    from apps.enroll.models import Enroll

    popular = CourseFactory(status="published", title="Python popular")
    less_popular = CourseFactory(status="published", title="Python less popular")
    Enroll.objects.create(course=popular, user=UserFactory())
    Enroll.objects.create(course=popular, user=UserFactory())
    Enroll.objects.create(course=less_popular, user=UserFactory())
    mocker.patch("apps.course.views.settings.OPENSEARCH_ENABLED", True, create=True)
    mocker.patch(
        "apps.course.views.search_course_ids",
        return_value=[less_popular.pk, popular.pk],
    )

    response = client.get(PUBLIC, {"search": "python", "popular": "true"})
    assert [row["id"] for row in response.data["results"]] == [
        str(popular.pk),
        str(less_popular.pk),
    ]


def test_management_status_search_preserves_ownership(client, instructor):
    own = CourseFactory(instructor=instructor, status="draft", title="Django")
    CourseFactory(status="draft", title="Django")
    CourseFactory(instructor=instructor, status="published", title="Django")
    client.force_authenticate(instructor)
    response = client.get(MANAGE, {"status": "draft", "search": "Django"})
    assert [row["id"] for row in response.data["results"]] == [str(own.pk)]


def test_management_enrolled_filter_is_ignored(client, instructor):
    own = CourseFactory(instructor=instructor, status="draft")
    client.force_authenticate(instructor)
    response = client.get(MANAGE, {"enrolled": "true"})
    assert [row["id"] for row in response.data["results"]] == [str(own.pk)]


@pytest.mark.parametrize(
    "params",
    [
        {"category": "invalid"},
        {"tag": "invalid"},
        {"instructor": "invalid"},
        {"price_min": "invalid"},
    ],
)
def test_invalid_course_filters(client, params):
    assert client.get(PUBLIC, params).status_code == 400


def test_related_search_has_no_duplicates_and_supports_ordering(client):
    first = CourseFactory(status="published", price=10)
    second = CourseFactory(status="published", price=20)
    categories = [
        CategoryFactory(title="Web design"),
        CategoryFactory(title="Web apps"),
    ]
    first.categories.add(*categories)
    second.categories.add(*categories)
    response = client.get(PUBLIC, {"search": "web", "ordering": "-price"})
    assert response.data["count"] == 2
    assert [row["id"] for row in response.data["results"]] == [
        str(second.pk),
        str(first.pk),
    ]
