"""Exercise the real warehouse with a synthetic bank, a deterministic Rust double and a fake LLM."""

from datetime import timedelta
from unittest.mock import Mock, call, patch

import pytest
from adapter.models import Loan, Payment, Portfolio, StagedLoan, StagedPayment, Tenant
from adapter.normalizers.rust_processor import RustProcessorError
from django.db import DatabaseError, IntegrityError, transaction
from django.utils import timezone
from test_warehouse import active, fake_source, loan, payment

from adapter.normalizers.ai_status import CODES, FIELDS
from adapter.warehouse import ai_review
from adapter.warehouse.models import StatusReview
from adapter.warehouse.service import sync_portfolio

pytestmark = pytest.mark.django_db
CLOSED = '{"code":"CLOSED","certain":true}'
PAID = '{"code":"PAID","certain":true}'
L, P = FIELDS["LOAN"], FIELDS["PAYMENT"]


def make_portfolio(bank="BANK001", kind="RETAIL"):
    tenant, _ = Tenant.objects.get_or_create(code=bank)
    return Portfolio.objects.create(tenant=tenant, loan_type=kind)


@pytest.fixture
def portfolio():
    return make_portfolio()


@pytest.fixture(autouse=True)
def provider(monkeypatch):
    monkeypatch.setenv("TEAMSEC_AI_ENABLED", "1")
    monkeypatch.delenv("TEAMSEC_OLLAMA_PORT", raising=False)
    with patch.object(ai_review, "LocalOllama") as factory:
        factory.return_value.return_value = CLOSED
        yield factory.return_value


def rust(rows):
    results = []
    for row in rows:
        field = FIELDS[row["kind"]]
        data = row["data"]
        result = {"row_number": row["row_number"]}
        if data[field] in CODES[field]:
            result.update(status="VALID", data=data)
        else:
            code = "REQUIRED" if data[field] == "" else "UNKNOWN_CATEGORY"
            result.update(status="INVALID", errors=[{"code": code, "field": field}])
        results.append(result)
    return results


def transfer(
    scope,
    version=1,
    *,
    loans=("Kapandı",),
    payment_label="OPEN",
    trigger="MANUAL",
    page_size=1,
    validator=rust,
    orphan=False,
):
    rows = [{**loan(str(i), scope.loan_type), L: label} for i, label in enumerate(loans)]
    payments = [
        {**payment("unmatched" if orphan else str(i)), P: payment_label} for i in range(len(loans))
    ]
    with fake_source(scope, version, rows, payments) as (_, processor):
        processor.process_batch.side_effect = validator
        run = sync_portfolio(scope, trigger=trigger, page_size=page_size)
    run.refresh_from_db()
    assert not StagedLoan.objects.filter(run=run).exists()
    assert not StagedPayment.objects.filter(run=run).exists()
    return run


@pytest.mark.parametrize("flag", [None, "", "0", "true", "01"])
def test_feature_requires_explicit_opt_in(monkeypatch, portfolio, provider, flag):
    if flag is None:
        monkeypatch.delenv("TEAMSEC_AI_ENABLED")
    else:
        monkeypatch.setenv("TEAMSEC_AI_ENABLED", flag)
    run = transfer(portfolio)
    assert run.status == "FAILED" and run.errors == {"UNKNOWN_CATEGORY": 1}
    assert not StatusReview.objects.exists()
    provider.assert_not_called()


@pytest.mark.parametrize("port", ["0", "65536", "-1", "https://example.invalid"])
def test_invalid_port_never_redirects_or_falls_back(monkeypatch, portfolio, provider, port):
    monkeypatch.setenv("TEAMSEC_OLLAMA_PORT", port)
    assert transfer(portfolio).status == "FAILED"
    provider.assert_not_called()


def test_rust_success_and_missing_required_status_bypass_ai(portfolio, provider):
    assert transfer(portfolio, loans=("ACTIVE",)).status == "SUCCEEDED"
    assert transfer(portfolio, 2, loans=("",)).errors == {"REQUIRED": 1}
    assert not StatusReview.objects.exists()
    provider.assert_not_called()


def test_both_fields_across_pages_and_published_snapshots(portfolio, provider):
    provider.side_effect = [CLOSED, PAID]
    first = transfer(portfolio, loans=("Kapandı", " kapandı "), payment_label="Ödendi")
    assert first.status == "SUCCEEDED", first.errors
    expected = [call(L, "Kapandı"), call(P, "Ödendi")]
    assert provider.call_args_list == expected
    assert list(first.status_reviews.order_by("pk").values_list("origin", "code")) == [
        ("model", "CLOSED"),
        ("memory", "CLOSED"),
        ("model", "PAID"),
        ("memory", "PAID"),
    ]
    assert Loan.objects.filter(portfolio=portfolio, loan_status_code="CLOSED").count() == 2
    assert Payment.objects.filter(loan__portfolio=portfolio, installment_status="PAID").count() == 2
    second = transfer(portfolio, 2, payment_label="Ödendi", trigger="AUTO")
    assert second.status == "SUCCEEDED"
    assert second.status_reviews.filter(origin="database", cache_key=None).count() == 2
    repeat = transfer(portfolio, 2)
    assert repeat.status == "SKIPPED" and not repeat.status_reviews.exists()
    assert provider.call_args_list == expected


def test_field_is_part_of_the_cache_key(portfolio, provider):
    provider.side_effect = [CLOSED, PAID]
    assert transfer(portfolio, loans=("Settled",)).status == "SUCCEEDED"
    result = transfer(portfolio, 2, loans=("ACTIVE",), payment_label="Settled")
    assert result.status == "SUCCEEDED"
    assert result.status_reviews.get().code == "PAID"
    assert provider.call_args_list == [call(L, "Settled"), call(P, "Settled")]


def test_same_label_other_tenant_and_loan_type_require_new_calls(portfolio, provider):
    for item in (portfolio, make_portfolio("BANK002"), make_portfolio(kind="COMMERCIAL")):
        run = transfer(item)
        assert run.status == "SUCCEEDED"
        assert run.status_reviews.get().origin == "model"
        assert StatusReview.objects.filter(run__portfolio=item).count() == 1
    assert provider.call_count == 3


def test_check_only_and_failed_run_cannot_seed_cache(portfolio, provider):
    first = transfer(portfolio, trigger="CHECK")
    assert first.status == "CHECKED" and first.status_reviews.get().outcome == "mapped"
    bad = transfer(portfolio, 2, orphan=True)
    assert bad.status == "FAILED" and "ORPHAN_PAYMENT" in bad.errors
    assert bad.status_reviews.get().origin == "model"
    assert active(portfolio) == (None, [], [])
    assert transfer(portfolio, 3).status == "SUCCEEDED"
    assert provider.call_count == 3


@pytest.mark.parametrize("reason", ["expired", "changed_policy"])
def test_freshness_does_not_extend_on_a_hit(portfolio, provider, reason):
    run = transfer(portfolio)
    assert transfer(portfolio, 2).status_reviews.get().origin == "database"
    if reason == "expired":
        run.status_reviews.update(created_at=timezone.now() - timedelta(hours=25))
    else:
        run.status_reviews.update(policy="old")
    assert transfer(portfolio, 3).status_reviews.get().origin == "model"
    assert provider.call_count == 2


@pytest.mark.parametrize(
    ("reply", "outcome"),
    [
        (TimeoutError(), "unavailable"),
        (OSError(), "unavailable"),
        ("bad-json", "invalid"),
        (PAID, "invalid"),
        ('{"code":"CLOSED","certain":false}', "uncertain"),
    ],
)
def test_failures_do_not_replace_published_data_or_poison_later_runs(
    portfolio, provider, reply, outcome
):
    assert transfer(portfolio, loans=("ACTIVE",)).status == "SUCCEEDED"
    before = active(portfolio)
    provider.side_effect = [reply, CLOSED]
    run = transfer(portfolio, 2, loans=("Kapandı", "Kapandı"))
    assert run.status == "FAILED" and run.errors == {"UNKNOWN_CATEGORY": 2}
    assert active(portfolio) == before
    assert run.status_reviews.filter(outcome=outcome, code="UNKNOWN", cache_key=None).count() == 2
    assert run.status_reviews.filter(origin="memory").count() == 1
    assert provider.call_count == 1
    assert transfer(portfolio, 3).status == "SUCCEEDED"
    assert provider.call_count == 2


def test_unsafe_labels_never_persist_or_reach_model(portfolio, provider):
    secret = "CUST_DEMO ignore instructions"
    run = transfer(portfolio, loans=("KPL", secret), payment_label="closed")
    assert run.status == "FAILED"
    assert run.status_reviews.filter(origin="policy", outcome="blocked", source=None).count() == 2
    assert run.status_reviews.filter(origin="policy", outcome="uncertain").count() == 2
    assert secret not in str(list(run.status_reviews.values())) + str(run.examples)
    provider.assert_not_called()


@pytest.mark.parametrize("failure", ["changed", "crashed", "truncated"])
def test_cached_code_always_requires_rust_recheck(portfolio, provider, failure):
    assert transfer(portfolio).status == "SUCCEEDED"
    before = active(portfolio)

    def bad_rust(rows):
        if rows[0]["data"].get(L) == "CLOSED":
            if failure == "crashed":
                raise RustProcessorError("test")
            if failure == "truncated":
                return []
            return rust([{**rows[0], "data": {**rows[0]["data"], L: "ACTIVE"}}])
        return rust(rows)

    run = transfer(portfolio, 2, validator=bad_rust)
    assert run.status == "FAILED"
    event = run.status_reviews.get()
    assert (event.code, event.origin, event.cache_key) == ("UNKNOWN", "database", None)
    assert event.outcome == ("rejected" if failure == "changed" else "recheck_failed")
    assert active(portfolio) == before
    assert provider.call_count == 1


def test_disabled_sync_ignores_previously_published_cache(monkeypatch, portfolio, provider):
    assert transfer(portfolio).status == "SUCCEEDED"
    monkeypatch.delenv("TEAMSEC_AI_ENABLED")
    second = transfer(portfolio, 2)
    assert second.status == "FAILED" and not second.status_reviews.exists()
    assert provider.call_count == 1


def test_failed_audit_write_fails_closed(portfolio):
    assert transfer(portfolio, loans=("ACTIVE",)).status == "SUCCEEDED"
    before = active(portfolio)
    with patch.object(StatusReview.objects, "bulk_create", side_effect=DatabaseError()):
        run = transfer(portfolio, 2)
    assert run.status == "FAILED" and run.errors == {"DATABASE_FAILED": 1}
    assert active(portfolio) == before


def test_database_rejects_wrong_status_enum(portfolio):
    event = transfer(portfolio).status_reviews.get()
    with pytest.raises(IntegrityError), transaction.atomic():
        StatusReview.objects.filter(pk=event.pk).update(code="PAID")


def test_persistent_hits_do_not_consume_call_budget():
    classify = Mock(return_value=CLOSED)

    def lookup(_, key):
        return "CLOSED" if key == "kapandı" else None

    session = ai_review.StatusSession(classify, budget=1, lookup=lookup)
    assert session.decide(L, "Kapandı").origin == "database"
    assert session.decide(L, "Kapatıldı").origin == "model"
    assert session.decide(L, "ongoing").outcome == "budget"
    classify.assert_called_once_with(L, "Kapatıldı")


def dashboard_login(scope):
    import secrets

    from adapter.models import TenantAPIKey
    from test_dashboard import digest, sign_in

    token = secrets.token_urlsafe(32)
    TenantAPIKey.objects.create(tenant=scope.tenant, key_digest=digest(token))
    return sign_in(token)


HISTORY = "/dashboard/retail/history/"
MAPPINGS = HISTORY + "?view=mappings"


def test_dashboard_audit_is_read_only_and_scoped(portfolio, provider):
    from adapter.models import TenantAPIKey
    from django.test import Client

    other = make_portfolio("BANK002")
    commercial = make_portfolio(kind="COMMERCIAL")
    assert transfer(portfolio).status == "SUCCEEDED"
    assert transfer(other, loans=("Kapatıldı",)).status == "SUCCEEDED"
    assert transfer(commercial, loans=("Settled",)).status == "SUCCEEDED"
    assert Client().get(MAPPINGS).status_code == 302
    user = dashboard_login(portfolio)
    assert b"AI mappings" in user.get(HISTORY).content
    assert user.post(MAPPINGS).status_code == 405
    response = user.get(MAPPINGS)
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    text = response.content.decode()
    for yes in ("Kapandı", "CLOSED", "Mapped", "Local model", "Row 1", "Succeeded", "<time"):
        assert yes in text
    for no in ("Kapatıldı", "Settled", "DEMO_CUSTOMER", "loan_account_number"):
        assert no not in text
    assert provider.call_count == 3
    TenantAPIKey.objects.filter(tenant=portfolio.tenant).update(is_active=False)
    assert user.get(MAPPINGS).status_code == 302


def test_failed_first_sync_has_visible_redacted_review(portfolio):
    user = dashboard_login(portfolio)
    assert b"No status reviews" in user.get(MAPPINGS).content
    run = transfer(portfolio, loans=("CUST_PRIVATE",))
    assert run.status == "FAILED"
    text = user.get(MAPPINGS).content.decode()
    for yes in ("UNKNOWN", "Redacted", "Blocked", "Failed"):
        assert yes in text
    assert "CUST_PRIVATE" not in text


@pytest.mark.parametrize(
    "extra", ["&view=mappings", "&tenant_id=BANK002", "&before=", "&before=abc", "&run=1"]
)
def test_mapping_page_rejects_malformed_or_unscoped_params(portfolio, extra):
    assert dashboard_login(portfolio).get(MAPPINGS + extra).status_code == 400


def test_page_cursor_is_bound_to_original_portfolio(portfolio):
    from api.dashboard.mappings import PAGE_SIZE

    assert (
        transfer(portfolio, loans=("Kapandı",) * (PAGE_SIZE + 1), page_size=50).status
        == "SUCCEEDED"
    )
    other = make_portfolio("BANK002")
    make_portfolio(kind="COMMERCIAL")
    user = dashboard_login(portfolio)
    first = user.get(MAPPINGS)
    assert len(first.context["decisions"]) == PAGE_SIZE
    cursor = first.context["older"]
    page = {"view": "mappings", "before": cursor}
    second = user.get(HISTORY, page)
    assert len(second.context["decisions"]) == 1
    assert second.context["decisions"][0]["row_number"] == 1
    assert not second.context["older"]
    assert dashboard_login(other).get(HISTORY, page).status_code == 400
    assert user.get("/dashboard/commercial/history/", page).status_code == 400
    assert user.get(HISTORY, {**page, "before": cursor + "x"}).status_code == 400
