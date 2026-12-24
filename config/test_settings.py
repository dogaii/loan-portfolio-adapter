import os

from .settings import *


DATABASES = {
    "default": {
        **DATABASES["default"],
        "NAME": "test_warehouse_db",
        "USER": os.environ["TEST_DB_USER"],
        "PASSWORD": os.environ["TEST_DB_PASSWORD"],
        "TEST": {
            "NAME": "test_warehouse_db"
        }
    }
}