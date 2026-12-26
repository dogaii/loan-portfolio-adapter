"""Dashboard integration checks. PostgreSQL is real, bank transport and Rust are isolated."""

import hashlib
import secrets
from unittest.mock import patch

import pytest
import requests
from adapter import bank_upload
from adapter.bank_client import BankClientError, BankSnapshot
from adapter.models import Portfolio, SyncRun, Tenant, TenantAPIKey
from adapter.warehouse import reporting, service
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.utils import timezone
from test_warehouse import active, fake_source, load, loan, payment

pytestmark = pytest.mark.django_db
LOGIN = "/dashboard/login/"
OUT = "/dashboard/logout/"
BASE = "/dashboard/commercial/"
PAGES = ("overview", "records", "health", "history", "profile", "upload")


def digest(text):
    return hashlib.sha256(text.encode("ascii")).hexdigest()


@pytest.fixture
def banks():
    result = {}
    for bank in ("BANK001", "BANK002", "BANK003"):
        tenant = Tenant.objects.create(code=bank)
        for kind in ("COMMERCIAL", "RETAIL"):
            Portfolio.objects.create(tenant=tenant, loan_type=kind)
        key = secrets.token_urlsafe(32)
        TenantAPIKey.objects.create(tenant=tenant, key_digest=digest(key))
        result[bank] = key
    return result


def sign_in(key):
    client = Client()
    response = client.post(LOGIN, {"api_key": key})
    assert response.status_code == 302 and response.url == BASE + "overview/"
    return client


@pytest.fixture
def signed(banks):
    return sign_in(banks["BANK001"])


@pytest.fixture
def scope(banks):
    return Portfolio.objects.get(tenant_id="BANK001", loan_type="COMMERCIAL")


@pytest.mark.parametrize("name", PAGES)
def test_pages_require_session_and_never_cache(name):
    result = Client().get(BASE + name + "/")
    assert result.status_code == 302 and result.url == LOGIN
    assert "no-store" in result["Cache-Control"]


@pytest.mark.parametrize("key", ["", "wrong", "wrong\nkey", "é", "x" * 513, ["A", "B"]])
def test_invalid_key_is_never_reflected(key, banks):
    result = Client().post(LOGIN, {"api_key": key})
    assert result.status_code == 401
    assert b"Key not recognized" in result.content and b"wrong" not in result.content


def test_sign_in_uses_no_raw_key_and_sign_out_flushes_session(signed, banks):
    raw = banks["BANK001"]
    page = signed.get(BASE + "overview/")
    assert page.status_code == 200
    assert page["Referrer-Policy"] == "same-origin"
    assert page["X-Frame-Options"] == "DENY"
    assert "no-store" in page["Cache-Control"]
    for secret in (raw, digest(raw)):
        assert (
            secret not in str(dict(signed.session)) + str(signed.cookies) + page.content.decode()
        )
    assert signed.get(OUT).status_code == 405
    assert signed.post(OUT).url == LOGIN
    assert signed.get(BASE + "overview/").url == LOGIN


@pytest.mark.parametrize("change", ["revoke", "rotate", "reassign"])
def test_key_must_still_belong_to_the_same_bank_on_every_request(signed, change):
    key = TenantAPIKey.objects.get(tenant_id="BANK001")
    if change == "revoke":
        key.is_active = False
    if change == "rotate":
        key.key_digest = digest("replacement")
    if change == "reassign":
        key.tenant_id = "BANK002"
    key.save()
    with patch.object(service, "sync_portfolio") as execute:
        assert signed.post(BASE + "sync/").url == LOGIN
        execute.assert_not_called()
    assert signed.get(BASE + "history/").url == LOGIN


def test_csrf_and_post_only_controls(banks):
    client = Client(enforce_csrf_checks=True)
    client.get(LOGIN)
    old = client.cookies["csrftoken"].value
    assert client.post(LOGIN, {"api_key": banks["BANK001"]}).status_code == 403
    assert (
        client.post(LOGIN, {"api_key": banks["BANK001"]}, HTTP_X_CSRFTOKEN=old).status_code == 302
    )
    assert client.cookies["csrftoken"].value != old
    assert client.get(BASE + "sync/").status_code == 405
    for url in (OUT, BASE + "sync/", BASE + "upload/"):
        assert client.post(url, {}).status_code == 403
        assert client.post(url, {}, HTTP_X_CSRFTOKEN=old).status_code == 403
    assert not SyncRun.objects.exists()


def test_session_does_not_authorize_json_api(signed):
    assert (
        signed.get("/api/data", {"tenant_id": "BANK001", "loan_type": "COMMERCIAL"}).status_code
        == 401
    )


def test_explicit_tenant_overrides_are_rejected(signed):
    with (
        patch.object(service, "sync_portfolio") as execute,
        patch.object(bank_upload, "upload_pair") as send,
    ):
        for name in PAGES:
            assert signed.get(BASE + name + "/?tenant_id=BANK002").status_code == 400
        assert signed.post(BASE + "sync/", {"tenant_id": "BANK002"}).status_code == 400
        assert signed.post(BASE + "upload/", {"tenant_id": "BANK002"}).status_code == 400
        assert signed.get("/dashboard/unknown/records/").status_code == 404
        assert signed.get(BASE + "records/?kind=LOAN&kind=PAYMENT").status_code == 400
        execute.assert_not_called()
        send.assert_not_called()


def test_records_and_history_never_cross_scope_even_for_the_same_account(banks):
    for p in Portfolio.objects.all():
        row = loan(kind=p.loan_type)
        row["customer_id"] = f"{p.tenant_id}-{p.loan_type}"
        assert load(p, loans=[row]).status == "SUCCEEDED"
    for p in Portfolio.objects.all():
        c = sign_in(banks[p.tenant_id])
        route = "/dashboard/" + p.loan_type.lower() + "/"
        content = c.get(route + "records/").content.decode()
        assert f"{p.tenant_id}-{p.loan_type}" in content
        assert (
            sum(f"{b}-{kind}" in content for b in banks for kind in ("COMMERCIAL", "RETAIL")) == 1
        )
        assert c.get(route + "history/").content.count(b'class="run"') == 1


def test_empty_active_portfolio_is_distinct_from_zero_warnings(signed):
    for name in ("overview", "records", "profile"):
        result = signed.get(BASE + name + "/")
        assert result.status_code == 200 and b"No commercial data yet" in result.content
    assert b"No sync attempts yet" in signed.get(BASE + "history/").content


def test_aggregates_and_profiles_are_scoped(signed, scope):
    rows = [loan("A"), loan("B")]
    rows[1]["days_past_due"] = 45
    rows[0]["customer_id"] = "<script>cannotRun()</script>"
    load(scope, loans=rows, payments=[payment("A")])
    response = signed.get(BASE + "overview/")
    assert response.context["current"] == response.context["late"] == 1
    assert response.context["calendar"][2026][2] == 1
    assert response.context["current_pct"] == 50
    assert b"cannotRun" not in response.content
    profile = signed.get(BASE + "profile/")
    assert profile.content.count(b"<meter ") == 46
    assert b"Std. dev." in profile.content and b"Most frequent" in profile.content
    records = signed.get(BASE + "records/")
    assert b"&lt;script&gt;cannotRun()" in records.content
    assert b"123456789.123456789012345678" in records.content
    assert b"2025-03-15" in records.content


def test_bounded_records_and_stale_cursor(signed, scope):
    load(scope, payments=[payment(number=n) for n in range(1, 29)])
    url = BASE + "records/"
    first = signed.get(url, {"kind": "PAYMENT"})
    assert len(first.context["rows"]) == 25
    params = {"kind": "PAYMENT", "after": first.context["cursor"]}
    assert len(signed.get(url, params).context["rows"]) == 3
    assert signed.get(url, {"after": params["after"]}).status_code == 400
    load(scope, version=2)
    assert signed.get(url, params).status_code == 409
    assert signed.get(url, {"version": "1"}).status_code == 409


def test_failed_and_skipped_sync_preserve_active_health(signed, scope):
    run = load(scope)
    run.warnings = {"ZERO_INSTALLMENT_COUNT": 3}
    run.save(update_fields=["warnings"])
    before = active(scope)
    with fake_source(scope, 1, [], []):
        assert signed.post(BASE + "sync/").status_code == 302
    page = signed.get(BASE + "overview/")
    assert b"Already up to date" in page.content
    assert page.context["warning_count"] == 3
    with fake_source(scope, 2, [loan()], [payment("ABSENT")]):
        assert signed.post(BASE + "sync/").status_code == 302
    failed = signed.get(BASE + "overview/")
    assert b"Version 1 is still active" in failed.content
    assert failed.context["warning_count"] == 3
    assert b"ORPHAN_PAYMENT" in signed.get(BASE + "health/").content
    assert b"ABSENT" not in signed.get(BASE + "history/").content
    assert active(scope) == before


def test_successful_sync_and_busy_behavior(signed, scope):
    with fake_source(scope, 2, [loan()], [payment()]):
        assert signed.post(BASE + "sync/").status_code == 302
    assert b"Version 2 was published" in signed.get(BASE + "overview/").content
    with patch.object(service, "sync_portfolio", side_effect=service.PortfolioBusy):
        assert signed.post(BASE + "sync/").status_code == 409


def files(expected=0):
    return {
        "expected": str(expected),
        "unit": "PERCENT_POINTS",
        "confirm": "yes",
        "loans": SimpleUploadedFile("private.csv", b"credits"),
        "payments": SimpleUploadedFile("private.csv", b"payments"),
    }


def test_browser_upload_uses_the_session_portfolio_only(signed, scope):
    result = BankSnapshot("BANK001", "COMMERCIAL", 1, 4, 15, "PERCENT_POINTS", timezone.now())
    with patch.object(bank_upload, "upload_pair", return_value=result) as send:
        assert signed.post(BASE + "upload/", files()).status_code == 302
        assert send.call_args.args == (scope,)
    assert not SyncRun.objects.exists()


@pytest.mark.parametrize("has_version", [True, False])
def test_streaming_pair_and_correct_bank_endpoint(scope, has_version):
    content = files(int(has_version))
    del content["confirm"]
    with patch.object(bank_upload, "BankClient") as constructor:
        bank = constructor.return_value.__enter__.return_value
        if has_version:
            bank.latest.return_value.version = 1
        else:
            bank.latest.side_effect = BankClientError("empty", status_code=404)
        reply = bank._http.post.return_value.__enter__.return_value
        reply.status_code = 201
        reply.json.return_value = {
            "tenant_id": "BANK001",
            "loan_type": "COMMERCIAL",
            "version": 2,
            "loan_count": 1,
            "payment_count": 2,
            "bare_rate_unit": "PERCENT_POINTS",
            "published_at": timezone.now().isoformat(),
        }
        assert bank_upload.upload_pair(scope, **content).version == 2
        constructor.assert_called_once_with("BANK001")
        bank._http.post.assert_called_once()
        call = bank._http.post.call_args
        assert call.args[0].endswith("/update" if has_version else "/upload")
        assert call.kwargs["allow_redirects"] is False
        body = call.kwargs["data"]
        assert len(body) == len(b"".join(body))
        assert b"private.csv" not in b"".join(body)
        assert b"BANK001" in b"".join(body)


def test_oversized_file_rejected_before_contacting_bank(scope):
    content = files()
    del content["confirm"]
    content["loans"].size = bank_upload.MAX_BYTES + 1
    with (
        patch.object(bank_upload, "BankClient") as factory,
        pytest.raises(bank_upload.UploadError),
    ):
        bank_upload.upload_pair(scope, **content)
    factory.assert_not_called()


def test_post_not_replayed_on_timeout_or_stale_source(scope):
    with patch.object(bank_upload, "BankClient") as constructor:
        bank = constructor.return_value.__enter__.return_value
        bank.latest.return_value.version = 3
        bank._http.post.side_effect = requests.Timeout("do not show")
        for version in (2, 3):
            content = files(version)
            del content["confirm"]
            with pytest.raises(bank_upload.UploadError) as error:
                bank_upload.upload_pair(scope, **content)
            assert "do not show" not in str(error.value)
        bank._http.post.assert_called_once()


def test_version_race_never_displays_a_mixed_overview(signed, scope):
    load(scope)
    with patch.object(reporting, "ensure_current", side_effect=reporting.VersionChanged):
        result = signed.get(BASE + "overview/")
    assert result.status_code == 409 and b"Open latest version" in result.content


def test_plan_link_only_reads_one_loan_and_expires_with_the_version(banks, signed, scope):
    loans = [loan("ONE"), loan("TWO")]
    load(
        scope,
        loans=loans,
        payments=[payment("ONE", i) for i in range(1, 28)] + [payment("TWO", 1)],
    )
    route = BASE + "records/"
    entry = signed.get(route).context["rows"][0]
    token = entry["plan"]
    plan = signed.get(route, {"kind": "PAYMENT", "plan": token})
    assert plan.status_code == 200
    assert plan.context["total"] == 27
    assert all(r["cells"][0] == "ONE" for r in plan.context["rows"])
    follow = signed.get(route, {"kind": "PAYMENT", "plan": plan.context["cursor"]})
    assert len(follow.context["rows"]) == 2
    other = Portfolio.objects.get(tenant_id="BANK002", loan_type="COMMERCIAL")
    load(other, loans=[loan("ONE")], payments=[payment("ONE", 1)])
    second = sign_in(banks["BANK002"])
    assert second.get(route, {"kind": "PAYMENT", "plan": token}).status_code == 400
    load(scope, version=2)
    assert signed.get(route, {"kind": "PAYMENT", "plan": token}).status_code == 409
