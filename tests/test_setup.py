from django.apps import apps
from django.conf import settings


def test_database_engine():
    assert (
        settings.DATABASES["default"]["ENGINE"]
        == "django.db.backends.postgresql"
    )


def test_required_apps():
    assert apps.is_installed("adapter")
    assert apps.is_installed("api")
    assert apps.is_installed("rest_framework")
