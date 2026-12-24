from rest_framework.decorators import api_view, parser_classes
from rest_framework.parsers import MultiPartParser
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from bank_api.models import BareRateUnit
from bank_api.scoping import get_scoped_portfolio
from bank_api.snapshots import (
    publish_snapshot,
    SnapshotConflictError,
)
from bank_api.csv_reader import CSVFormatError
from rest_framework.exceptions import NotFound
from bank_api.models import SourceSnapshot
from bank_api.models import RawRecord, RecordKind
MAX_CSV_BYTES = 200_000_000


def handle_upload(request, is_update):
    portfolio = get_scoped_portfolio(
        request,
        request.data.get("tenant_id"),
        request.data.get("loan_type")
    )

    loan_file = request.FILES.get("loan_file")
    payment_file = request.FILES.get("payment_file")

    if not loan_file or not payment_file:
        raise ValidationError(
            "Both loan and payment CSV files are required"
        )

    for uploaded_file in [loan_file, payment_file]:
        if uploaded_file.size > MAX_CSV_BYTES:
            return Response(
                {"detail": "CSV file exceeds 200 MB"},
                status=413
            )

    bare_rate_unit = request.data.get(
        "bare_rate_unit",
        BareRateUnit.PERCENT_POINTS
    )

    if bare_rate_unit not in BareRateUnit.values:
        raise ValidationError("Invalid rate unit")

    try:
        snapshot = publish_snapshot(
            portfolio,
            loan_file.file,
            payment_file.file,
            bare_rate_unit=bare_rate_unit,
            is_update=is_update
        )

    except CSVFormatError as exc:
        raise ValidationError(str(exc))

    except SnapshotConflictError as exc:
        return Response(
            {"detail": str(exc)},
            status=409
        )

    return Response({
        "tenant_id": portfolio.tenant_id,
        "loan_type": portfolio.loan_type,
        "version": snapshot.version,
        "loan_count": snapshot.loan_count,
        "payment_count": snapshot.payment_count,
        "bare_rate_unit": snapshot.bare_rate_unit,
        "published_at": snapshot.published_at
    }, status=201)


@api_view(["POST"])
@parser_classes([MultiPartParser])
def upload(request):
    return handle_upload(request, is_update=False)


@api_view(["POST"])
@parser_classes([MultiPartParser])
def update(request):
    return handle_upload(request, is_update=True)

def get_latest_snapshot(portfolio):
    snapshot = (
        SourceSnapshot.objects.filter(
            portfolio=portfolio,
            version__isnull=False
        )
        .order_by("-version")
        .first()
    )

    if snapshot is None:
        raise NotFound("No published snapshot")

    return snapshot


@api_view(["GET"])
def latest(request):
    portfolio = get_scoped_portfolio(
        request,
        request.query_params.get("tenant_id"),
        request.query_params.get("loan_type")
    )

    snapshot = get_latest_snapshot(portfolio)

    return Response({
        "tenant_id": portfolio.tenant_id,
        "loan_type": portfolio.loan_type,
        "version": snapshot.version,
        "loan_count": snapshot.loan_count,
        "payment_count": snapshot.payment_count,
        "bare_rate_unit": snapshot.bare_rate_unit,
        "published_at": snapshot.published_at
    })

def parse_integer(value, name, minimum, maximum):
    try:
        number = int(value)
    except (ValueError, TypeError):
        raise ValidationError(f"Invalid {name}")

    if not minimum <= number <= maximum:
        raise ValidationError(f"Invalid {name} range")

    return number


@api_view(["GET"])
def data(request):
    portfolio = get_scoped_portfolio(
        request,
        request.query_params.get("tenant_id"),
        request.query_params.get("loan_type")
    )

    kind = request.query_params.get("kind")

    if kind not in RecordKind.values:
        raise ValidationError("kind must be LOAN or PAYMENT")

    version = request.query_params.get("version")

    if version is None:
        snapshot = get_latest_snapshot(portfolio)
    else:
        version = parse_integer(
            version, "version", 1, 2**63 - 1
        )

        snapshot = SourceSnapshot.objects.filter(
            portfolio=portfolio,
            version=version,
            published_at__isnull=False
        ).first()

        if snapshot is None:
            raise NotFound("Snapshot not found")

    after = parse_integer(
        request.query_params.get("after", "0"),
        "after", 0, 2**63 - 1
    )

    limit = parse_integer(
        request.query_params.get("limit", "1000"),
        "limit", 1, 1000
    )

    rows = list(
        RawRecord.objects.filter(
            snapshot=snapshot,
            kind=kind,
            row_number__gt=after
        )
        .order_by("row_number")
        .values("row_number", "data")[:limit + 1]
    )

    has_more = len(rows) > limit
    records = rows[:limit]

    next_cursor = (
        records[-1]["row_number"] if has_more else None
    )

    return Response({
        "tenant_id": portfolio.tenant_id,
        "loan_type": portfolio.loan_type,
        "version": snapshot.version,
        "kind": kind,
        "total_count": (
            snapshot.loan_count
            if kind == "LOAN"
            else snapshot.payment_count
        ),
        "records": records,
        "next_cursor": next_cursor
    })