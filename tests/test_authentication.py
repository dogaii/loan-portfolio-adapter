import secrets
import pytest

from django.core.management import call_command

from adapter.models import TenantAPIKey
from adapter.security import hash_api_key


pytestmark = pytest.mark.django_db

TENANTS = ("BANK001", "BANK002", "BANK003")


@pytest.fixture
def api_keys():
    call_command("seed_tenants")

    keys = {}

    for tenant in TENANTS:
        api_key = secrets.token_urlsafe(32)

        TenantAPIKey.objects.create(
            tenant_id=tenant,
            key_digest=hash_api_key(api_key)
        )

        keys[tenant] = api_key

    return keys


@pytest.mark.parametrize("tenant", TENANTS)
def test_own_portfolios(client, api_keys, tenant):
    response = client.get(
        "/api/portfolios",
        {"tenant_id": tenant},
        HTTP_X_API_KEY=api_keys[tenant]
    )

    assert response.status_code == 200
    assert response.json()["tenant_id"] == tenant

    portfolios = response.json()["portfolios"]

    assert len(portfolios) == 2
    assert {p["loan_type"] for p in portfolios} == {
        "RETAIL",
        "COMMERCIAL"
    }


@pytest.mark.parametrize(
    "requester,target",
    [
        (a, b)
        for a in TENANTS
        for b in TENANTS
        if a != b
    ]
)
def test_cross_tenant_access(
    client, api_keys, requester, target
):
    response = client.get(
        "/api/portfolios",
        {"tenant_id": target},
        HTTP_X_API_KEY=api_keys[requester]
    )

    assert response.status_code == 403


def test_missing_api_key(client):
    response = client.get("/api/portfolios")

    assert response.status_code == 401


def test_invalid_api_key(client):
    response = client.get(
        "/api/portfolios",
        HTTP_X_API_KEY="invalid-key"
    )

    assert response.status_code == 401


def test_inactive_api_key(client, api_keys):
    api_key = api_keys["BANK001"]

    TenantAPIKey.objects.filter(
        tenant_id="BANK001"
    ).update(is_active=False)

    response = client.get(
        "/api/portfolios",
        HTTP_X_API_KEY=api_key
    )

    assert response.status_code == 401