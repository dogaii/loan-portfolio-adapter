"""Small, scoped view models for the dashboard. No credentials or raw CSV rows."""

from collections import defaultdict

from adapter.models import Loan, Payment, SyncRun
from adapter.warehouse import reporting
from django.core import signing
from django.db.models import Count, Sum
from django.db.models.functions import ExtractMonth, ExtractYear

LABELS = {
    "PAYMENT_COMPONENT_MISMATCH": "Installment components do not match the total",
    "INSTALLMENT_COUNT_MISMATCH": "Paid and outstanding counts do not add up",
    "PRINCIPAL_EXCEEDS_ORIGINAL": "Outstanding principal exceeds the original loan",
    "ZERO_INSTALLMENT_COUNT": "Loan has zero installments",
    "ORPHAN_PAYMENT": "Installment refers to a loan missing from this upload",
    "DUPLICATE_LOAN": "Loan account appears more than once",
    "DUPLICATE_PAYMENT": "Installment appears more than once",
    "NO_SNAPSHOT": "The bank has no files for this portfolio yet",
    "BANK_READ_FAILED": "Could not read the bank service",
    "PROCESSOR_FAILED": "The validation process could not finish",
    "DATABASE_FAILED": "The warehouse operation could not finish",
    "PIPELINE_FAILED": "The response could not be processed",
    "INTERRUPTED": "The previous sync stopped before publication",
    "EMPTY_LOANS": "The loan file has no rows",
}


def label(key):
    return key.replace("_", " ").capitalize()


def issues(run):
    """Samples intentionally contain coordinates only, never rejected values."""
    if not run:
        return []
    rows = []
    for severity, counts in (("Error", run.errors), ("Warning", run.warnings)):
        for code, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
            samples = []
            for item in run.examples[:48]:
                if item.get("code") == code and item.get("severity") == severity.upper():
                    parts = [str(item.get("kind") or "Portfolio").title()]
                    if item.get("row_number") is not None:
                        parts.append("row " + str(item["row_number"]))
                    if item.get("field"):
                        parts.append(item["field"])
                    samples.append(" · ".join(parts))
            rows.append(
                {
                    "code": code,
                    "name": LABELS.get(code, label(code)),
                    "severity": severity,
                    "count": count,
                    "samples": samples,
                }
            )
    return rows


def overview(state):
    loans = Loan.objects.filter(portfolio_id=state.portfolio_id)
    payments = Payment.objects.filter(loan__portfolio_id=state.portfolio_id)
    # One row per month, irrespective of the number of individual installments.
    monthly = (
        payments.annotate(
            year=ExtractYear("scheduled_payment_date"),
            month=ExtractMonth("scheduled_payment_date"),
        )
        .values("year", "month")
        .annotate(n=Count("pk"))
        .order_by("year", "month")
    )
    calendar = defaultdict(lambda: [0] * 12)
    for row in monthly:
        calendar[row["year"]][row["month"] - 1] = row["n"]
    busiest = max(calendar, key=lambda year: (sum(calendar[year]), year), default=None)
    clean = loans.filter(days_past_due=0).count()
    return {
        "calendar": dict(calendar),
        "selected_year": busiest,
        "current": clean,
        "late": state.loan_count - clean,
        "current_pct": round(clean * 100 / state.loan_count, 1),
    }


def profile(state):
    report = reporting.profile_portfolio(state)
    groups = []
    for key, name in (("loans", "Loans"), ("payments", "Installments")):
        info = report[key]
        fields = [
            dict(field=f, title=label(f), **details) for f, details in info["fields"].items()
        ]
        groups.append(
            {
                "name": name,
                "count": info["row_count"],
                "key": key,
                "fields": fields,
                "numeric": [f for f in fields if f["type"] == "numeric"],
                "categorical": [f for f in fields if f["type"] == "categorical"],
            }
        )
    totals = Loan.objects.filter(portfolio_id=state.portfolio_id).aggregate(
        original=Sum("original_loan_amount"), remaining=Sum("outstanding_principal_balance")
    )
    return {"groups": groups, "totals": {k: reporting.decimal_text(v) for k, v in totals.items()}}


PLAN_SALT = "dashboard.installments.v1"


def _plan_token(state, loan_id, number=0):
    return signing.dumps([state.portfolio_id, state.version, loan_id, number], salt=PLAN_SALT)


def _installments(state, token):
    if not token or len(token) > 512:
        raise reporting.BadCursor
    try:
        portfolio_id, version, pk, last = signing.loads(token, salt=PLAN_SALT)
    except (signing.BadSignature, ValueError, TypeError):
        raise reporting.BadCursor from None
    if portfolio_id != state.portfolio_id:
        raise reporting.BadCursor
    if version != state.version:
        raise reporting.VersionChanged
    loan = Loan.objects.filter(portfolio_id=state.portfolio_id, pk=pk).first()
    if not loan:
        raise reporting.VersionChanged
    entries = loan.payments.all()
    rows = list(
        entries.filter(installment_number__gt=last)
        .order_by("installment_number")
        .values(*reporting.PAYMENT_COLUMNS)[:26]
    )
    next_token = None
    if len(rows) > 25:
        rows.pop()
        next_token = _plan_token(state, pk, rows[-1]["installment_number"])
    return {
        "total_count": entries.count(),
        "next_cursor": next_token,
        "records": [
            {
                "loan_account_number": loan.loan_account_number,
                **{k: reporting.decimal_text(v) for k, v in row.items()},
            }
            for row in rows
        ],
        "selected": loan.loan_account_number,
        "first_token": _plan_token(state, pk),
    }


def records(state, params):
    kind = params.get("kind", "LOAN")
    if kind not in ("LOAN", "PAYMENT"):
        raise reporting.BadCursor
    if "plan" in params:
        if kind != "PAYMENT" or "after" in params:
            raise reporting.BadCursor
        page = _installments(state, params["plan"])
    else:
        page = reporting.read_page(state, kind, 25, params.get("after"))
    plans = {}
    if kind == "LOAN":
        accounts = [item["loan_account_number"] for item in page["records"]]
        loans = Loan.objects.filter(
            portfolio_id=state.portfolio_id, loan_account_number__in=accounts
        )
        plans = {
            name: _plan_token(state, pk)
            for name, pk in loans.values_list("loan_account_number", "pk")
        }
        columns = [
            "loan_account_number",
            "loan_status_code",
            "days_past_due",
            "original_loan_amount",
            "outstanding_principal_balance",
        ]
        titles = ["Loan account", "Status", "Days past due", "Original amount", "Outstanding"]
    else:
        columns = [
            "loan_account_number",
            "installment_number",
            "scheduled_payment_date",
            "installment_status",
            "installment_amount",
        ]
        titles = ["Loan account", "Number", "Due date", "Status", "Amount"]
    rows = [
        {
            "plan": plans.get(item["loan_account_number"]),
            "cells": [item[name] for name in columns],
            "details": [(label(k), v) for k, v in item.items()],
        }
        for item in page["records"]
    ]
    return {
        "dataset": kind,
        "titles": titles,
        "total": page["total_count"],
        "rows": rows,
        "cursor": page["next_cursor"],
        "selected": page.get("selected"),
        "first_token": page.get("first_token"),
    }


def run_status(portfolio, state):
    runs = SyncRun.objects.filter(portfolio=portfolio).order_by("-started_at", "-pk")
    latest = runs.exclude(trigger=SyncRun.Trigger.CHECK).first()
    published = (
        runs.filter(status=SyncRun.Status.SUCCEEDED, source_version=state.version).first()
        if state
        else None
    )
    return {
        "latest": latest,
        "published": published,
        "warning_count": sum(published.warnings.values()) if published else None,
        "error_count": sum(published.errors.values()) if published else None,
        "problems": issues(published),
        "latest_problems": issues(latest),
    }
