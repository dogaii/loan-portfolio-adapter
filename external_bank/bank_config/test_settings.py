import os

from .settings import *


DATABASES = {
    "default": {
        **DATABASES["default"],
        "NAME": "test_bank_db",
        "USER": os.environ["TEST_DB_USER"],
        "PASSWORD": os.environ["TEST_DB_PASSWORD"],
        "TEST": {
            "NAME": "test_bank_db"
        }
    }
}