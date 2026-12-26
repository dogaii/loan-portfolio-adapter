"""Replay synthetic pages against local Ollama, the release Rust binary and a private warehouse."""

import argparse
import os
from contextlib import closing, nullcontext
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from adapter.bank_client import BankPage, BankSnapshot
from adapter.normalizers.ollama_status import LocalOllama
from scripts.benchmark_bank import configure, note
from scripts.benchmark_postgres import isolated_postgres
from scripts.large_csv import (
    LOANS,
    PAYMENTS,
    TERM,
    BenchmarkError,
    checked_rows,
    require,
    write_pair,
)


def samples():
    """Two fully repaid loans. Repeat the two unseen labels across different pages."""
    with TemporaryDirectory(prefix="teamsec-ai-sync-") as tmp:
        folder = Path(tmp) / "input"
        write_pair(folder, 200_000)
        with closing(checked_rows(folder, LOANS, 200_000)) as stream:
            loans = list(islice(stream, 2))
        with closing(checked_rows(folder, PAYMENTS, 200_000)) as stream:
            payments = list(islice(stream, 2 * TERM))
    for loan in loans:
        loan.update(
            loan_status_code="Kapandı",
            loan_closing_date=loan["final_maturity_date"],
            paid_installment_count=str(TERM),
            outstanding_installment_count="0",
            outstanding_principal_balance="0.00",
        )
    for payment in payments:
        payment.update(
            installment_status="Ödendi" if payment["installment_number"] == "1" else "K",
            actual_payment_date=payment["scheduled_payment_date"].replace("-", ""),
        )
    return {"LOAN": loans, "PAYMENT": payments}


def replay(portfolio, rows, version):
    from adapter.models import StagedLoan, StagedPayment
    from adapter.warehouse import service
    from django.utils import timezone

    tenant = portfolio.tenant_id
    kind = portfolio.loan_type
    info = BankSnapshot(
        tenant,
        kind,
        version,
        len(rows["LOAN"]),
        len(rows["PAYMENT"]),
        "PERCENT_POINTS",
        timezone.now(),
    )

    class Bank:
        def latest(self, loan_type):
            require(loan_type == kind, "Wrong loan type.")
            return info

        def fetch_page(self, snapshot, kind, *, after, limit):
            require(snapshot == info, "Wrong snapshot.")
            source = rows[kind]
            stop = min(len(source), after + limit)
            return BankPage(
                tenant,
                info.loan_type,
                version,
                kind,
                len(source),
                stop if stop < len(source) else None,
                [
                    {"row_number": number + 1, "data": source[number]}
                    for number in range(after, stop)
                ],
            )

    def connect(bank):
        require(bank == tenant, "Unexpected tenant.")
        return nullcontext(Bank())

    with patch.object(service, "BankClient", connect):
        result = service.sync_portfolio(portfolio, trigger="MANUAL", page_size=1)
    result.refresh_from_db()
    require(
        not StagedLoan.objects.exists() and not StagedPayment.objects.exists(), "Staging not empty."
    )
    return result


def published(portfolio):
    from adapter.models import Loan, Payment, WarehouseState
    from adapter.warehouse.reporting import profile_portfolio

    state = WarehouseState.objects.get(portfolio=portfolio)
    loans = Loan.objects.filter(portfolio=portfolio).order_by("pk")
    payments = Payment.objects.filter(loan__portfolio=portfolio).order_by("pk")
    require(
        (state.loan_count, state.payment_count) == (2, 2 * TERM)
        and loans.filter(loan_status_code="CLOSED").count() == 2
        and payments.filter(installment_status="PAID").count() == 2 * TERM,
        "Unexpected model prediction or warehouse value. Inspect the synthetic demo before continuing.",
    )
    return (
        state.version,
        state.synced_at,
        list(loans.values()),
        list(payments.values()),
        profile_portfolio(state),
    )


def check_dashboard(first, second):
    from hashlib import sha256
    from secrets import token_urlsafe

    from adapter.models import Portfolio, TenantAPIKey
    from django.test import Client

    path = "/dashboard/retail/history/?view=mappings"
    host = "127.0.0.1"
    require(Client(HTTP_HOST=host).get(path).status_code == 302, "Expected sign-in redirect.")
    for portfolio, expected in ((first, 12), (second, 4)):
        token = token_urlsafe(32)
        key = TenantAPIKey.objects.create(
            tenant=portfolio.tenant, key_digest=sha256(token.encode("ascii")).hexdigest()
        )
        Portfolio.objects.get_or_create(tenant=portfolio.tenant, loan_type="COMMERCIAL")
        client = Client(HTTP_HOST=host)
        response = client.post("/dashboard/login/", {"api_key": token})
        require(response.status_code == 302, "Temporary sign-in failed.")
        response = client.get(path)
        html = response.content.decode()
        require(
            response.status_code == 200
            and "no-store" in response["Cache-Control"]
            and html.count('<td data-label="Source label">') == expected
            and all(word in html for word in ("Kapandı", "CLOSED", "Ödendi", "PAID", "<time"))
            and ("Redacted" in html) == (portfolio == first)
            and "KPL" not in html
            and token not in html
            and "CUST_" not in html
            and "LOAN_" not in html,
            "Dashboard mapping visibility mismatch.",
        )
        require(
            b"No status reviews"
            in client.get("/dashboard/commercial/history/?view=mappings").content
            and client.get(path + "&tenant_id=BANK003").status_code == 400,
            "Unexpected dashboard scope handling.",
        )
        key.is_active = False
        key.save(update_fields=["is_active"])
        require(client.get(path).status_code == 302, "Revoked access was not blocked.")
    note("DASHBOARD PASS | BANK001 12 decisions | BANK002 4 decisions | sessions isolated")


def exercise(port, calls):
    from adapter.models import Portfolio, Tenant, WarehouseState
    from adapter.warehouse.models import StatusReview

    def make(code):
        tenant = Tenant.objects.get_or_create(code=code)[0]
        return Portfolio.objects.get_or_create(tenant=tenant, loan_type="RETAIL")[0]

    first, second = make("BANK001"), make("BANK002")
    rows = samples()
    expected = [("loan_status_code", "Kapandı"), ("installment_status", "Ödendi")]
    with patch.dict(os.environ, {"TEAMSEC_AI_ENABLED": "0"}):
        off = replay(first, rows, 1)
        require(
            off.status == "FAILED"
            and off.errors == {"UNKNOWN_CATEGORY": 4}
            and not calls
            and not StatusReview.objects.exists()
            and not WarehouseState.objects.exists(),
            "Unexpected Rust-only baseline. Run the category demo before continuing.",
        )
        note("OFF PASS | 4 unknown statuses | no calls or publication")

    with patch.dict(os.environ, {"TEAMSEC_AI_ENABLED": "1", "TEAMSEC_OLLAMA_PORT": str(port)}):
        one = replay(first, rows, 1)
        require(
            one.status == "SUCCEEDED"
            and calls == expected
            and one.status_reviews.filter(origin="model", outcome="mapped").count() == 2
            and one.status_reviews.filter(origin="memory", outcome="mapped").count() == 2,
            f"v1 failed. Error codes {sorted(one.errors)}. Check local model availability and output.",
        )
        require(published(first)[0] == 1, "Expected v1.")
        note("V1 PASS | BANK001 | 2 loans | 24 installments | 2 local calls + 2 memory hits")

        two = replay(first, rows, 2)
        require(
            two.status == "SUCCEEDED"
            and calls == expected
            and two.status_reviews.filter(origin="database", outcome="mapped").count() == 4,
            "The new snapshot did not reuse the verified mappings.",
        )
        original = published(first)
        repeat = replay(first, rows, 2)
        require(
            original[0] == 2
            and repeat.status == "SKIPPED"
            and not repeat.status_reviews.exists()
            and calls == expected,
            "Repeated v2 was not skipped.",
        )
        note("V2 PASS | 4 database hits | 0 new calls | repeat SKIPPED")

        invalid = {
            **rows,
            "LOAN": [{**rows["LOAN"][0], "loan_status_code": "KPL"}, rows["LOAN"][1]],
        }
        failed = replay(first, invalid, 3)
        require(
            failed.status == "FAILED"
            and failed.errors == {"UNKNOWN_CATEGORY": 1}
            and failed.status_reviews.filter(outcome="blocked", source=None, code="UNKNOWN").count()
            == 1
            and calls == expected
            and published(first) == original,
            "An unsafe status affected the active portfolio or the audit record.",
        )
        note("V3 PASS | KPL blocked and redacted | v2 data and profile preserved")

        other = replay(second, rows, 1)
        require(
            other.status == "SUCCEEDED"
            and calls == expected * 2
            and published(second)[0] == 1
            and other.status_reviews.filter(origin="model").count() == 2
            and not other.status_reviews.filter(origin="database").exists()
            and published(first) == original,
            "Unexpected cross-bank cache reuse or publication.",
        )
        note("ISOLATION PASS | BANK002 used its own 2 calls | BANK001 unchanged")
        check_dashboard(first, second)
        require(calls == expected * 2, "A read-only page called the model.")


def run(port):
    from adapter.normalizers.rust_processor import RustProcessor
    from django.db import connections

    require(1 <= port <= 65535, "Invalid local port.")
    require(
        not os.environ.get("PGHOSTADDR") and not os.environ.get("PGSERVICE"),
        "Unset PGHOSTADDR and PGSERVICE.",
    )
    require(os.access(RustProcessor().executable, os.X_OK), "Build the Rust release binary first.")
    calls = []
    original = LocalOllama.__call__

    def observe(client, field, label):
        calls.append((field, label))
        return original(client, field, label)

    with isolated_postgres() as (dbs, version, _):
        note(f"PRIVATE DB | PostgreSQL {version} | synthetic RETAIL pages | no bank HTTP")
        try:
            configure("warehouse", dbs["warehouse"])
            with patch.object(LocalOllama, "__call__", observe):
                exercise(port, calls)
        finally:
            connections.close_all()
    note("AI SYNC PASS | 4 local requests | disposable warehouse stopped")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", required=True)
    parser.add_argument("--port", type=int, default=11434)
    args = parser.parse_args()
    try:
        run(args.port)
    except BenchmarkError as exc:
        raise SystemExit(f"STOP | {exc}") from None
    except KeyboardInterrupt:
        raise SystemExit("STOP | cancelled") from None
    except Exception as exc:  # noqa: BLE001 - keep credentials and raw records out of the console
        raise SystemExit(f"STOP | {type(exc).__name__} during the isolated sync check.") from None


if __name__ == "__main__":
    main()
