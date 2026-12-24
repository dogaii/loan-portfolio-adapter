import pytest

from django.db import connection


@pytest.mark.django_db
def test_uses_bank_test_database():
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database()")
        database = cursor.fetchone()[0]

    assert database == "test_bank_db"