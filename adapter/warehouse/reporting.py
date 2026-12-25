"""Scoped warehouse reads. The caller supplies an authorized, active state."""

from decimal import Decimal

from django.core import signing
from django.db import models
from django.db.models import Avg, Count, F, Max, Min, Q, StdDev, Window
from django.db.models.functions import Collate

from .models import Loan, Payment, WarehouseState
from .staging import PAYMENT_COLUMNS, SOURCES

CURSOR_SALT = "teamsec.warehouse.page.v1"


class VersionChanged(Exception):
    """A later publication superseded the client's version."""


class BadCursor(Exception):
    """The token is invalid or belongs to a different portfolio or dataset."""


def decimal_text(value):
    """Keep decimal precision all the way through the JSON renderer."""
    if not isinstance(value, Decimal):
        return value
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def ensure_current(state):
    # Publication changes the rows and strictly increases the version in one
    # transaction. Check again AFTER evaluating all queries, before returning.
    if not WarehouseState.objects.filter(
        portfolio_id=state.portfolio_id, version=state.version
    ).exists():
        raise VersionChanged


def _position(token, state, kind):
    if token is None:
        return 0, 0
    if not 1 <= len(token) <= 512:
        raise BadCursor
    try:
        portfolio, dataset, version, loan_id, installment = signing.loads(
            token, salt=CURSOR_SALT
        )
    except (signing.BadSignature, ValueError, TypeError):
        raise BadCursor from None
    if (portfolio, dataset) != (state.portfolio_id, kind):
        raise BadCursor
    if version != state.version:
        raise VersionChanged
    return loan_id, installment


def read_page(state, kind, limit, after=None):
    """Seek from the last key. Fetch one extra row to detect the last page."""
    if kind not in ("LOAN", "PAYMENT") or not 1 <= limit <= 500:
        raise ValueError("Invalid page options.")
    last_id, last_number = _position(after, state, kind)
    columns = SOURCES[state.portfolio.loan_type, kind]
    if kind == "LOAN":
        total = state.loan_count
        query = (
            Loan.objects.filter(portfolio_id=state.portfolio_id, pk__gt=last_id)
            .order_by("pk")
            .values("id", *columns)
        )
    else:
        total = state.payment_count
        query = (
            Payment.objects.filter(loan__portfolio_id=state.portfolio_id, loan_id__gte=last_id)
            .filter(Q(loan_id__gt=last_id) | Q(installment_number__gt=last_number))
            .order_by("loan_id", "installment_number")
            .values(
                "loan_id", *PAYMENT_COLUMNS, loan_account_number=F("loan__loan_account_number")
            )
        )
    rows = list(query[: limit + 1])
    token = None
    if len(rows) > limit:
        rows.pop()
        last = rows[-1]
        token = signing.dumps(
            [
                state.portfolio_id,
                kind,
                state.version,
                last["id" if kind == "LOAN" else "loan_id"],
                last.get("installment_number", 0),
            ],
            salt=CURSOR_SALT,
        )
    result = {
        "kind": kind,
        "total_count": total,
        "records": [{name: decimal_text(row[name]) for name in columns} for row in rows],
        "next_cursor": token,
    }
    ensure_current(state)
    return result


def _field_type(model, name):
    if name in ("customer_id", "loan_account_number"):
        return "identifier"
    field = model._meta.get_field(name)
    if isinstance(field, models.DateField):
        return "date"
    if isinstance(field, (models.IntegerField, models.DecimalField)):
        return "numeric"
    return "categorical"


def _category_stats(query, name):
    # Count groups in a window after GROUP BY, without returning all groups.
    order = (
        name
        if isinstance(query.model._meta.get_field(name), models.BooleanField)
        else Collate(name, "C")
    )
    winner = (
        query.filter(**{name + "__isnull": False})
        .values(name)
        .annotate(frequency=Count("pk"), groups=Window(Count("*")))
        .order_by("-frequency", order)
        .first()
    )
    return {
        "unique_count": winner["groups"] if winner else 0,
        "most_frequent": winner[name] if winner else None,
        "most_frequent_count": winner["frequency"] if winner else 0,
    }


def _profile(query, columns):
    types = {name: _field_type(query.model, name) for name in columns}
    aggregates = {"rows": Count("pk")}
    for name, kind in types.items():
        # The account number is required on the referenced loan. The FK is
        # enough for counting non-null references on the payment side.
        field = "loan_id" if query.model is Payment and name == "loan_account_number" else name
        aggregates["present_" + name] = Count(field)
        if kind == "numeric":
            # PostgreSQL gives numeric results for bigint/numeric inputs.
            aggregates["min_" + name] = Min(name)
            aggregates["max_" + name] = Max(name)
            aggregates["avg_" + name] = Avg(name, output_field=models.DecimalField())
            aggregates["stddev_" + name] = StdDev(
                name, sample=False, output_field=models.DecimalField()
            )
    values = query.aggregate(**aggregates)
    size = values["rows"]
    fields = {}
    for name, kind in types.items():
        missing = size - values["present_" + name]
        item = {
            "type": kind,
            "missing_count": missing,
            "missing_pct": decimal_text(round(Decimal(missing) * 100 / size, 6))
            if size
            else None,
        }
        if kind == "numeric":
            for key in ("min", "max", "avg", "stddev"):
                item[key] = decimal_text(values[key + "_" + name])
        elif kind == "categorical":
            item.update(_category_stats(query, name))
        fields[name] = item
    return {"row_count": size, "fields": fields}


def profile_portfolio(state):
    """Compute both profiles from the latest successful publication only."""
    loan_type = state.portfolio.loan_type
    report = {
        "loans": _profile(
            Loan.objects.filter(portfolio_id=state.portfolio_id),
            SOURCES[loan_type, "LOAN"],
        ),
        "payments": _profile(
            Payment.objects.filter(loan__portfolio_id=state.portfolio_id),
            SOURCES[loan_type, "PAYMENT"],
        ),
    }
    ensure_current(state)
    return report
