"""A read-only page of status decisions for the portfolio selected by the session."""

from django.core import signing

from adapter.normalizers.ai_status import safe_label
from adapter.warehouse.models import StatusReview

PAGE_SIZE = 25
SALT = "dashboard.status-review.page.v1"
ORIGINS = {
    "model": "Local model",
    "memory": "Same run",
    "database": "Saved mapping",
    "policy": "Local rule",
}
OUTCOMES = {
    "mapped": "Mapped",
    "uncertain": "Uncertain",
    "blocked": "Blocked",
    "unavailable": "Unavailable",
    "budget": "Call limit",
    "invalid": "Invalid reply",
    "rejected": "Rust rejected",
    "recheck_failed": "Recheck failed",
    "disabled": "Disabled",
}


class InvalidPage(ValueError):
    pass


def mapping_page(portfolio, before=None):
    query = StatusReview.objects.filter(run__portfolio=portfolio)
    if before is not None:
        if not before or len(before) > 256:
            raise InvalidPage
        try:
            scope, key = signing.loads(before, salt=SALT)
        except (signing.BadSignature, ValueError, TypeError):
            raise InvalidPage from None
        if scope != portfolio.pk or type(key) is not int or not 0 < key < 2**63:
            raise InvalidPage
        query = query.filter(pk__lt=key)

    # Fetch one extra row instead of counting an entire history.
    page = list(
        query.order_by("-pk").values(
            "pk",
            "field",
            "row_number",
            "source",
            "code",
            "origin",
            "outcome",
            "created_at",
            "run_id",
            "run__status",
            "run__source_version",
        )[: PAGE_SIZE + 1]
    )
    cursor = None
    if len(page) > PAGE_SIZE:
        page.pop()
        cursor = signing.dumps([portfolio.pk, page[-1]["pk"]], salt=SALT)
    for row in page:
        row["field"] = "Loan" if row["field"] == "loan_status_code" else "Installment"
        row["source"] = safe_label(row["source"]) or "Redacted"
        row["method"] = ORIGINS.get(row["origin"], "Unspecified")
        row["label"] = OUTCOMES.get(row["outcome"], "Unresolved")
    return {"mapping_mode": True, "decisions": page, "older": cursor, "paged": before is not None}
