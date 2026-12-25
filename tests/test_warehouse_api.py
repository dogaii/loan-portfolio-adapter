"""Exercise Django URL routing, key authentication and the real PostgreSQL warehouse."""

import hashlib
import secrets
from decimal import Decimal
from unittest.mock import patch

import pytest
from adapter.bank_client import BankClientError
from adapter.models import (
    Loan,
    Payment,
    Portfolio,
    SyncRun,
    Tenant,
    TenantAPIKey,
    WarehouseState,
)
from adapter.warehouse import reporting, service
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient
from test_warehouse import active, fake_source, load, loan, payment

pytestmark = pytest.mark.django_db
PATHS = ("/api/data", "/api/profiling", "/api/sync", "/api/sync-runs")


def params(scope, **extras):
    return {"tenant_id": scope.tenant_id, "loan_type": scope.loan_type, **extras}


def invoke(client, path, data):
    if path == "/api/sync":
        return client.post(path, data, format="json")
    return client.get(path, data)


@pytest.fixture
def clients():
    result = {}
    for code in ("BANK001", "BANK002", "BANK003"):
        tenant = Tenant.objects.create(code=code)
        for kind in ("RETAIL", "COMMERCIAL"):
            Portfolio.objects.create(tenant=tenant, loan_type=kind)
        raw = secrets.token_urlsafe(32)
        TenantAPIKey.objects.create(
            tenant=tenant, key_digest=hashlib.sha256(raw.encode("ascii")).hexdigest()
        )
        client = APIClient()
        client.credentials(HTTP_X_API_KEY=raw)
        result[code] = client
    return result


@pytest.fixture
def scope(clients):
    return Portfolio.objects.get(tenant_id="BANK001", loan_type="COMMERCIAL")


@pytest.fixture
def api(clients):
    return clients["BANK001"]


@pytest.mark.parametrize("path", PATHS)
def test_authentication_required_for_each_route(scope, path, api):
    for headers in ({}, {"HTTP_X_API_KEY": "invalid"}):
        visitor = APIClient()
        visitor.credentials(**headers)
        response = invoke(visitor, path, params(scope))
        assert response.status_code == 401
        assert "no-store" in response["Cache-Control"]
    TenantAPIKey.objects.filter(tenant=scope.tenant).update(is_active=False)
    assert invoke(api, path, params(scope)).status_code == 401
    assert not SyncRun.objects.exists()


@pytest.mark.parametrize("path", PATHS)
def test_all_six_cross_tenant_pairs_are_forbidden(clients, path):
    with patch.object(service, "sync_portfolio") as sync:
        for code, client in clients.items():
            for other in Portfolio.objects.filter(loan_type="COMMERCIAL").exclude(
                tenant_id=code
            ):
                response = invoke(client, path, params(other))
                assert response.status_code == 403
        sync.assert_not_called()


@pytest.mark.parametrize("path", PATHS)
def test_required_scope_and_no_unknown_fields(api, scope, path):
    for wrong in (
        {},
        {"tenant_id": "BANK001"},
        {"loan_type": "RETAIL"},
        params(scope, loan_type="BUSINESS"),
        params(scope, stray="x"),
    ):
        assert invoke(api, path, wrong).status_code == 400


def test_reject_ambiguous_sources_and_repeated_keys(api, scope):
    for body in (
        '{"tenant_id":"BANK002","tenant_id":"BANK001","loan_type":"COMMERCIAL"}',
        '["BANK001","COMMERCIAL"]',
        "{",
        '{"tenant_id":123,"loan_type":"RETAIL"}',
        " " * 4097 + "{}",
    ):
        assert api.post("/api/sync", body, content_type="application/json").status_code == 400
    assert invoke(api, "/api/sync", params(scope, loan_type=[])).status_code == 400
    assert (
        api.post("/api/sync?tenant_id=BANK002", params(scope), format="json").status_code == 400
    )
    assert api.post("/api/sync", params(scope), format="multipart").status_code == 415
    assert (
        api.get("/api/data?tenant_id=BANK002&tenant_id=BANK001&loan_type=RETAIL").status_code
        == 400
    )
    assert not SyncRun.objects.exists()


def test_correct_http_verbs_and_empty_portfolio(api, scope):
    assert api.get("/api/sync", params(scope)).status_code == 405
    for path in ("/api/data", "/api/profiling"):
        assert api.get(path, params(scope)).status_code == 404
        assert api.post(path, params(scope), format="json").status_code == 405
    assert api.get("/api/sync-runs", params(scope)).json()["runs"] == []


def test_read_both_loan_types_and_three_tenants_with_same_account(clients):
    for p in Portfolio.objects.order_by("pk"):
        item = loan(kind=p.loan_type)
        item["customer_id"] = f"{p.tenant_id}_{p.loan_type}"
        assert load(p, loans=[item], payments=[payment(number=p.pk)]).status == "SUCCEEDED"
    for p in Portfolio.objects.all():
        client = clients[p.tenant_id]
        result = client.get("/api/data", params(p))
        assert result.status_code == 200
        assert "no-store" in result["Cache-Control"]
        data = result.json()
        assert data["tenant_id"] == p.tenant_id and data["loan_type"] == p.loan_type
        assert data["version"] == 1 and data["total_count"] == 1
        assert data["next_cursor"] is None and len(data["records"]) == 1
        row = data["records"][0]
        assert row["customer_id"] == f"{p.tenant_id}_{p.loan_type}"
        assert set(row) == set(loan(kind=p.loan_type))
        assert row["loan_account_number"] == "001"
        assert row["nominal_interest_rate"] == "0.185"
        assert row["original_loan_amount"] == "123456789.123456789012345678"
        assert row["loan_start_date"] == "2025-03-15" and row["loan_closing_date"] is None
        data = client.get("/api/data", params(p, kind="PAYMENT")).json()
        assert len(data["records"]) == 1
        entry = data["records"][0]
        assert set(entry) == set(payment())
        assert entry["installment_number"] == p.pk and entry["loan_account_number"] == "001"
        assert entry["installment_amount"] == "110.5"
        assert entry["actual_payment_date"] is None


@pytest.mark.parametrize("kind", ("LOAN", "PAYMENT"))
def test_signed_pages_and_changed_versions(api, scope, kind):
    loans = [loan(x) for x in ("A", "B", "C")]
    payments = [payment(x, n) for x in ("A", "B", "C") for n in (4, 1, 10)]
    load(scope, loans=loans, payments=payments)
    url = "/api/data"
    query = params(scope, kind=kind, limit=2)
    page = api.get(url, query).json()
    token = page["next_cursor"]
    assert token
    keys = []
    for _ in range(6):
        assert page["version"] == 1
        assert 1 <= len(page["records"]) <= 2
        keys.extend(
            (x["loan_account_number"], x.get("installment_number")) for x in page["records"]
        )
        if page["next_cursor"] is None:
            break
        page = api.get(url, {**query, "after": page["next_cursor"]}).json()
    expected = loans if kind == "LOAN" else payments
    assert sorted(keys) == sorted(
        (x["loan_account_number"], x.get("installment_number")) for x in expected
    )
    other = "LOAN" if kind == "PAYMENT" else "PAYMENT"
    assert api.get(url, params(scope, kind=other, after=token)).status_code == 400
    for bad in ("", token + "x", "x" * 513):
        assert api.get(url, {**query, "after": bad}).status_code == 400
    second = Portfolio.objects.get(tenant=scope.tenant, loan_type="RETAIL")
    load(second)
    assert api.get(url, params(second, kind=kind, after=token)).status_code == 400
    load(scope, version=2)
    assert api.get(url, {**query, "after": token}).status_code == 409
    for path in (url, "/api/profiling"):
        assert api.get(path, params(scope, version=1)).status_code == 409
        assert api.get(path, params(scope, version=2)).json()["version"] == 2


@pytest.mark.parametrize(
    "extras",
    [
        {"limit": "0"},
        {"limit": "501"},
        {"limit": "1.0"},
        {"limit": "-1"},
        {"limit": "9" * 100},
        {"kind": "payments"},
        {"version": "0"},
        {"version": str(2**63)},
    ],
)
def test_bad_page_parameters(api, scope, extras):
    assert api.get("/api/data", params(scope, **extras)).status_code == 400


def test_sync_end_to_end_replacement_retry_and_rejection(api, scope):
    with fake_source(scope, 1, [loan()], [payment()]):
        ok = invoke(api, "/api/sync", params(scope))
        assert ok.status_code == 200 and ok.json()["status"] == "SUCCEEDED"
        assert ok.json()["trigger"] == "MANUAL" and ok.json()["active"]["version"] == 1
        again = invoke(api, "/api/sync", params(scope)).json()
        assert again["status"] == "SKIPPED" and again["loans_read"] == 0
        assert again["active"]["loan_count"] == 1
    with fake_source(scope, 2, [loan("002")], [payment("002")]):
        assert invoke(api, "/api/sync", params(scope)).json()["active"]["version"] == 2
    assert not Loan.objects.filter(portfolio=scope, loan_account_number="001").exists()
    before = active(scope)
    profile = api.get("/api/profiling", params(scope))
    assert profile.status_code == 200 and profile.json()["version"] == 2
    with fake_source(scope, 3, [loan("003")], [payment("002")]):
        bad = invoke(api, "/api/sync", params(scope))
    assert bad.status_code == 422
    data = bad.json()
    assert data["status"] == "FAILED" and data["errors"] == {"ORPHAN_PAYMENT": 1}
    assert data["source_version"] == 3 and data["active"]["version"] == 2
    assert active(scope) == before
    assert api.get("/api/profiling", params(scope)).json() == profile.json()
    assert (
        api.get("/api/data", params(scope)).json()["records"][0]["loan_account_number"] == "002"
    )


def test_runs_are_scoped_and_redact_extra_example_fields(clients, api, scope):
    run = load(scope, payments=[payment("UNKNOWN")])
    run.examples[0]["raw"] = "never-return"
    run.save(update_fields=["examples"])
    path = "/api/sync-runs"
    result = api.get(path, params(scope, run_id=run.pk))
    assert result.status_code == 200 and b"never-return" not in result.content
    assert result.json()["errors"] == {"ORPHAN_PAYMENT": 1}
    assert result.json()["examples"][0]["row_number"] == 1
    assert api.get(path, params(scope)).json()["runs"][0]["run_id"] == run.pk
    for p in Portfolio.objects.exclude(pk=scope.pk):
        other = clients[p.tenant_id]
        assert other.get(path, params(p, run_id=run.pk)).status_code == 404
        assert other.get(path, params(p)).json()["runs"] == []


@pytest.mark.parametrize(
    "bank_status, http, code",
    [(404, 404, "NO_SNAPSHOT"), (403, 502, "BANK_READ_FAILED"), (503, 502, "BANK_READ_FAILED")],
)
def test_bank_errors_do_not_expose_internal_details(scope, api, bank_status, http, code):
    with patch.object(service, "BankClient") as factory:
        factory.return_value.__enter__.return_value.latest.side_effect = BankClientError(
            "never-return", status_code=bank_status
        )
        response = invoke(api, "/api/sync", params(scope))
    assert response.status_code == http
    assert b"never-return" not in response.content and response.json()["errors"] == {code: 1}
    assert response.json()["active"] is None


def test_busy_conflict(scope, api):
    with patch.object(service, "sync_portfolio", side_effect=service.PortfolioBusy("private")):
        response = invoke(api, "/api/sync", params(scope))
    assert response.status_code == 409 and b"private" not in response.content


@pytest.mark.parametrize("path", ("/api/data", "/api/profiling"))
def test_concurrent_change_during_a_read_never_returns_mixed_rows(api, scope, path):
    load(scope)
    check = reporting.ensure_current

    def switched(state):
        WarehouseState.objects.filter(portfolio=scope).update(version=2)
        check(state)

    with patch.object(reporting, "ensure_current", side_effect=switched):
        response = api.get(path, params(scope))
    assert response.status_code == 409 and b"records" not in response.content


def test_known_profile_for_every_column_zeroes_nulls_and_ties(api, scope):
    rows = [
        dict(loan("A"), customer_type="V", original_loan_amount="10", internal_rating=None),
        dict(loan("B"), customer_type="T", original_loan_amount="30", internal_rating=0),
    ]
    entries = [
        payment("A"),
        dict(payment("B"), actual_payment_date="2026-03-15", installment_status="PAID"),
    ]
    load(scope, loans=rows, payments=entries)
    other = Portfolio.objects.get(tenant_id="BANK002", loan_type="COMMERCIAL")
    load(other, loans=[dict(loan(), original_loan_amount="99999")])
    profile = api.get("/api/profiling", params(scope)).json()
    assert profile["loan_count"] == profile["loans"]["row_count"] == 2
    assert profile["payment_count"] == profile["payments"]["row_count"] == 2
    loans, payments = profile["loans"]["fields"], profile["payments"]["fields"]
    assert set(loans) == set(loan()) and set(payments) == set(payment())
    for item in [*loans.values(), *payments.values()]:
        assert "missing_count" in item and "missing_pct" in item
        if item["type"] == "numeric":
            assert {"min", "max", "avg", "stddev"} <= item.keys()
        if item["type"] == "categorical":
            assert {"most_frequent", "most_frequent_count", "unique_count"} <= item.keys()
    amount = loans["original_loan_amount"]
    assert [Decimal(amount[x]) for x in ("min", "max", "avg", "stddev")] == [10, 30, 20, 10]
    assert loans["customer_type"]["unique_count"] == 2
    assert loans["customer_type"]["most_frequent"] == "T"
    assert loans["loan_status_code"]["most_frequent_count"] == 2
    assert loans["internal_rating"]["missing_pct"] == "50"
    assert loans["internal_rating"]["min"] == 0 and loans["internal_rating"]["stddev"] == "0"
    assert loans["external_rating"]["missing_pct"] == "100"
    assert (
        loans["external_rating"]["avg"] is None and loans["external_rating"]["stddev"] is None
    )
    assert (
        loans["loan_account_number"]["type"] == "identifier"
        and "avg" not in loans["customer_id"]
    )
    assert payments["actual_payment_date"]["missing_pct"] == "50"
    assert payments["installment_status"]["unique_count"] == 2
    assert payments["loan_account_number"]["missing_pct"] == "0"
    assert "DEMO_CUSTOMER" not in str(profile)


def test_retail_boolean_empty_payments_and_single_row(api, scope):
    retail = Portfolio.objects.get(tenant=scope.tenant, loan_type="RETAIL")
    load(retail, payments=[])
    profile = api.get("/api/profiling", params(retail)).json()
    fields = profile["loans"]["fields"]
    assert set(fields) == set(loan(kind="RETAIL"))
    assert fields["insurance_included"]["most_frequent"] is False
    assert fields["insurance_included"]["missing_pct"] == "0"
    assert fields["original_loan_amount"]["stddev"] == "0"
    assert profile["payments"]["row_count"] == 0
    empty = profile["payments"]["fields"]
    assert all(f["missing_pct"] is None and f["missing_count"] == 0 for f in empty.values())
    assert empty["installment_status"]["most_frequent"] is None
    assert empty["installment_status"]["unique_count"] == 0
    assert empty["installment_amount"]["min"] is None


def test_page_and_profile_sql_query_count_do_not_grow_with_rows(scope):
    load(scope, payments=[payment(number=i) for i in range(1, 301)])
    state = WarehouseState.objects.select_related("portfolio").get(portfolio=scope)
    with CaptureQueriesContext(connection) as queries:
        page = reporting.read_page(state, "PAYMENT", 25)
    assert len(queries) == 2
    assert len(page["records"]) == 25
    assert "LIMIT 26" in queries[0]["sql"].upper()
    with CaptureQueriesContext(connection) as queries:
        profile = reporting.profile_portfolio(state)
    assert len(queries) <= 16 and profile["payments"]["row_count"] == 300
    assert any("STDDEV_POP" in q["sql"].upper() for q in queries)
    assert Payment.objects.filter(loan__portfolio=scope).count() == 300


def test_missing_page_is_distinct_from_no_snapshot(api, scope):
    load(scope)
    before = active(scope)
    with fake_source(scope, 2, [loan()], [payment()]) as (bank, _):
        bank.fetch_page.side_effect = BankClientError("missing page", status_code=404)
        response = invoke(api, "/api/sync", params(scope))
    assert response.status_code == 502
    assert response.json()["errors"] == {"BANK_READ_FAILED": 1}
    assert active(scope) == before


def test_unexpected_error_is_private_even_in_debug_mode(api, scope, settings, caplog):
    settings.DEBUG = True
    with patch.object(service, "sync_portfolio", side_effect=RuntimeError("secret-marker")):
        response = invoke(api, "/api/sync", params(scope))
    assert response.status_code == 500
    assert response.json() == {"detail": "Warehouse request failed."}
    assert "secret-marker" not in caplog.text
