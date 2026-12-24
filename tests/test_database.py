import pytest

from django.db import connection


@pytest.mark.django_db
def test_uses_separate_database():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT current_database(), current_user"
        )
        database, user = cursor.fetchone()

    assert database == "test_warehouse_db"
    assert user == "warehouse_test_user"