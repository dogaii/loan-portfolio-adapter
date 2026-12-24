import csv
import io
import secrets

import pytest

from django.core.management import call_command
from django.core.files.uploadedfile import SimpleUploadedFile

from bank_api.models import BankAPIKey, SourceSnapshot, RawRecord
from bank_api.schemas import EXPECTED_HEADERS
from bank_api.security import hash_api_key


pytestmark = pytest.mark.django_db


@pytest.fixture
def bank_keys():
    call_command("seed_bank")

    keys = {}

    for tenant in ["BANK001", "BANK002", "BANK003"]:
        key = secrets.token_urlsafe(32)

        BankAPIKey.objects.create(
            tenant_id=tenant,
            key_digest=hash_api_key(key)
        )

        keys[tenant] = key

    return keys


def create_csv(loan_type, kind, count):
    headers = sorted(EXPECTED_HEADERS[(loan_type, kind)])

    output = io.StringIO()

    writer = csv.DictWriter(
        output,
        fieldnames=headers,
        delimiter=";"
    )

    writer.writeheader()

    for i in range(count):
        row = {field: "0" for field in headers}
        row["loan_account_number"] = f"TEST_LOAN_{i + 1}"

        if kind == "PAYMENT":
            row["installment_number"] = "1"

        writer.writerow(row)

    return SimpleUploadedFile(
        f"{kind.lower()}.csv",
        output.getvalue().encode("utf-8"),
        content_type="text/csv"
    )


def post_snapshot(
    client, key, loan_type, count,
    endpoint="upload", payment_file=None,
    tenant="BANK001"
):

    if payment_file is None:
        payment_file = create_csv(
            loan_type, "PAYMENT", count
        )

    return client.post(
        f"/bank/api/{endpoint}",
        {
            "tenant_id": tenant,
            "loan_type": loan_type,
            "loan_file": create_csv(
                loan_type, "LOAN", count
            ),
            "payment_file": payment_file
        },
        HTTP_X_API_KEY=key
    )

@pytest.mark.parametrize("loan_type", ["RETAIL", "COMMERCIAL"])
def test_upload_and_pagination(client, bank_keys, loan_type):
    key = bank_keys["BANK001"]

    response = post_snapshot(client, key, loan_type, 3)

    assert response.status_code == 201
    assert response.json()["version"] == 1
    assert response.json()["loan_count"] == 3
    assert response.json()["payment_count"] == 3

    params = {
        "tenant_id": "BANK001",
        "loan_type": loan_type,
        "version": 1,
        "kind": "LOAN",
        "limit": 2
    }

    first = client.get(
        "/bank/api/data",
        params,
        HTTP_X_API_KEY=key
    ).json()

    assert first["total_count"] == 3
    assert len(first["records"]) == 2
    assert first["next_cursor"] == 2

    params["after"] = first["next_cursor"]

    second = client.get(
        "/bank/api/data",
        params,
        HTTP_X_API_KEY=key
    ).json()

    assert len(second["records"]) == 1
    assert second["records"][0]["row_number"] == 3
    assert second["next_cursor"] is None

def test_update_creates_new_version(client, bank_keys):
    key = bank_keys["BANK001"]

    first = post_snapshot(
        client, key, "COMMERCIAL", 2
    )

    assert first.status_code == 201

    updated = post_snapshot(
        client, key, "COMMERCIAL", 3,
        endpoint="update"
    )

    assert updated.status_code == 201
    assert updated.json()["version"] == 2

    latest = client.get(
        "/bank/api/latest",
        {
            "tenant_id": "BANK001",
            "loan_type": "COMMERCIAL"
        },
        HTTP_X_API_KEY=key
    ).json()

    assert latest["version"] == 2
    assert latest["loan_count"] == 3

    old = client.get(
        "/bank/api/data",
        {
            "tenant_id": "BANK001",
            "loan_type": "COMMERCIAL",
            "version": 1,
            "kind": "LOAN"
        },
        HTTP_X_API_KEY=key
    ).json()

    assert old["total_count"] == 2

def test_invalid_update_preserves_old_snapshot(client, bank_keys):
    key = bank_keys["BANK001"]

    first = post_snapshot(
        client, key, "COMMERCIAL", 2
    )

    assert first.status_code == 201

    invalid_file = SimpleUploadedFile(
        "invalid.csv",
        b"wrong_header\ninvalid_value\n",
        content_type="text/csv"
    )

    failed = post_snapshot(
        client, key, "COMMERCIAL", 3,
        endpoint="update",
        payment_file=invalid_file
    )

    assert failed.status_code == 400
    assert SourceSnapshot.objects.count() == 1
    assert RawRecord.objects.count() == 4
    assert SourceSnapshot.objects.get().version == 1

TENANTS = ["BANK001", "BANK002", "BANK003"]


@pytest.mark.parametrize("tenant", TENANTS)
def test_own_bank_access(client, bank_keys, tenant):
    response = post_snapshot(
        client,
        bank_keys[tenant],
        "RETAIL",
        2,
        tenant=tenant
    )

    assert response.status_code == 201

    latest = client.get(
        "/bank/api/latest",
        {
            "tenant_id": tenant,
            "loan_type": "RETAIL"
        },
        HTTP_X_API_KEY=bank_keys[tenant]
    )

    assert latest.status_code == 200
    assert latest.json()["tenant_id"] == tenant
    assert latest.json()["loan_count"] == 2

@pytest.mark.parametrize(
    "requester,target",
    [
        (a, b)
        for a in TENANTS
        for b in TENANTS
        if a != b
    ]
)
def test_cross_bank_access(
    client, bank_keys, requester, target
):
    initial = post_snapshot(
        client,
        bank_keys[target],
        "COMMERCIAL",
        2,
        tenant=target
    )

    assert initial.status_code == 201

    params = {
        "tenant_id": target,
        "loan_type": "COMMERCIAL",
        "kind": "LOAN"
    }

    for endpoint in ["latest", "data"]:
        response = client.get(
            f"/bank/api/{endpoint}",
            params,
            HTTP_X_API_KEY=bank_keys[requester]
        )

        assert response.status_code == 403

    for endpoint in ["upload", "update"]:
        response = post_snapshot(
            client,
            bank_keys[requester],
            "COMMERCIAL",
            3,
            tenant=target,
            endpoint=endpoint
        )

        assert response.status_code == 403

    assert SourceSnapshot.objects.count() == 1
    assert SourceSnapshot.objects.get().loan_count == 2

@pytest.mark.parametrize("key", [None, "invalid-key"])
def test_missing_or_invalid_bank_key(client, key):
    headers = {}

    if key is not None:
        headers["HTTP_X_API_KEY"] = key

    response = client.get(
        "/bank/api/latest",
        **headers
    )

    assert response.status_code == 401


def test_inactive_bank_key(client, bank_keys):
    BankAPIKey.objects.filter(
        tenant_id="BANK001"
    ).update(is_active=False)

    response = client.get(
        "/bank/api/latest",
        HTTP_X_API_KEY=bank_keys["BANK001"]
    )

    assert response.status_code == 401

def test_duplicate_initial_upload(client, bank_keys):
    key = bank_keys["BANK001"]

    first = post_snapshot(
        client, key, "COMMERCIAL", 2
    )
    assert first.status_code == 201

    duplicate = post_snapshot(
        client, key, "COMMERCIAL", 3
    )

    assert duplicate.status_code == 409
    assert SourceSnapshot.objects.count() == 1


def test_update_without_existing_snapshot(client, bank_keys):
    response = post_snapshot(
        client,
        bank_keys["BANK001"],
        "COMMERCIAL",
        2,
        endpoint="update"
    )

    assert response.status_code == 409
    assert SourceSnapshot.objects.count() == 0


def test_missing_payment_file(client, bank_keys):
    response = client.post(
        "/bank/api/upload",
        {
            "tenant_id": "BANK001",
            "loan_type": "RETAIL",
            "loan_file": create_csv("RETAIL", "LOAN", 2)
        },
        HTTP_X_API_KEY=bank_keys["BANK001"]
    )

    assert response.status_code == 400


def test_wrong_loan_schema(client, bank_keys):
    response = client.post(
        "/bank/api/upload",
        {
            "tenant_id": "BANK001",
            "loan_type": "RETAIL",
            "loan_file": create_csv("COMMERCIAL", "LOAN", 2),
            "payment_file": create_csv("RETAIL", "PAYMENT", 2)
        },
        HTTP_X_API_KEY=bank_keys["BANK001"]
    )

    assert response.status_code == 400
    assert SourceSnapshot.objects.count() == 0


def test_file_size_limit(client, bank_keys, monkeypatch):
    monkeypatch.setattr(
        "bank_api.views.MAX_CSV_BYTES", 10
    )

    response = post_snapshot(
        client,
        bank_keys["BANK001"],
        "COMMERCIAL",
        2
    )

    assert response.status_code == 413
    assert SourceSnapshot.objects.count() == 0


def test_payment_data(client, bank_keys):
    key = bank_keys["BANK001"]

    uploaded = post_snapshot(
        client, key, "RETAIL", 3
    )

    assert uploaded.status_code == 201

    response = client.get(
        "/bank/api/data",
        {
            "tenant_id": "BANK001",
            "loan_type": "RETAIL",
            "kind": "PAYMENT",
            "limit": 2
        },
        HTTP_X_API_KEY=key
    )

    assert response.status_code == 200
    assert response.json()["total_count"] == 3
    assert len(response.json()["records"]) == 2