import pytest
from django.contrib.auth.models import Group
from rest_framework.test import APIClient

from apps.users.tests.factories import SuperuserFactory, UserFactory


@pytest.fixture
def api_client():
    return APIClient()


@pytest.fixture
def admin_user(db):
    user = SuperuserFactory()
    user.groups.add(Group.objects.get_or_create(name="admin")[0])
    return user


@pytest.fixture
def instructor(db):
    user = UserFactory()
    user.groups.add(Group.objects.get_or_create(name="instructor")[0])
    return user


@pytest.fixture
def student(db):
    return UserFactory()


@pytest.fixture
def admin_client(api_client, admin_user):
    api_client.force_authenticate(user=admin_user)
    return api_client
