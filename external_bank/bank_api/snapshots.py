from django.db import transaction
from django.utils import timezone

from bank_api.models import (
    BankPortfolio,
    SourceSnapshot,
    BareRateUnit,
)
from bank_api.storage import store_records


class SnapshotConflictError(ValueError):
    pass


@transaction.atomic
def publish_snapshot(
    portfolio,
    loan_file,
    payment_file,
    bare_rate_unit=BareRateUnit.PERCENT_POINTS,
    is_update=False
):
    portfolio = BankPortfolio.objects.select_for_update().get(
        pk=portfolio.pk
    )

    latest_version = (
        SourceSnapshot.objects.filter(
            portfolio=portfolio,
            version__isnull=False
        )
        .order_by("-version")
        .values_list("version", flat=True)
        .first()
    )

    if is_update and latest_version is None:
        raise SnapshotConflictError("No existing snapshot")

    if not is_update and latest_version is not None:
        raise SnapshotConflictError("Use the update endpoint")

    snapshot = SourceSnapshot.objects.create(
        portfolio=portfolio,
        bare_rate_unit=bare_rate_unit
    )

    snapshot.loan_count = store_records(
        snapshot, loan_file, "LOAN"
    )

    snapshot.payment_count = store_records(
        snapshot, payment_file, "PAYMENT"
    )

    snapshot.version = (latest_version or 0) + 1
    snapshot.published_at = timezone.now()

    snapshot.save()

    return snapshot