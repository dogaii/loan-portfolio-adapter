"""Tenant-scoped JSON endpoints for manual sync, current data and profiles."""

import json
import logging
import re

from adapter.models import LoanType, Portfolio, SyncRun, WarehouseState
from adapter.warehouse import reporting, service
from api.authentication import TenantAPIKeyAuthentication
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.db import DatabaseError
from django.http import Http404
from rest_framework.exceptions import (
    APIException,
    NotFound,
    ParseError,
    PermissionDenied,
    ValidationError,
)
from rest_framework.parsers import JSONParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView

logger = logging.getLogger(__name__)
SCOPE_FIELDS = {"tenant_id", "loan_type"}


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Repeated field.")
    return result


class SyncParser(JSONParser):
    """Only two short strings belong on the sync endpoint."""

    def parse(self, stream, media_type=None, parser_context=None):
        body = stream.read(4097)
        if len(body) > 4096:
            raise ParseError("Sync request too large.")
        try:
            return json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object)
        except (ValueError, RecursionError):
            raise ParseError("Expected a JSON object without duplicate fields.") from None


def _positive(value, name, maximum=2**63 - 1):
    if not re.fullmatch(r"[1-9][0-9]{0,18}", value) or int(value) > maximum:
        raise ValidationError({name: "Outside the supported range."})
    return int(value)


def _scope(request, optional=()):
    query = request.query_params
    if request.method == "POST":
        if query:
            raise ParseError("Send the portfolio in the JSON body only.")
        params = request.data
    else:
        if request.META.get("CONTENT_LENGTH") not in ("", None, "0"):
            raise ParseError("Use query parameters only.")
        if any(len(query.getlist(key)) != 1 for key in query):
            raise ParseError("Repeated parameter.")
        params = query.dict()
    if not isinstance(params, dict) or set(params) - SCOPE_FIELDS - set(optional):
        raise ParseError("Expected only supported portfolio fields.")
    tenant = request.user.tenant.code
    if not isinstance(params.get("tenant_id"), str) or not params["tenant_id"].strip():
        raise ValidationError({"tenant_id": "Required."})
    if params["tenant_id"] != tenant:
        raise PermissionDenied("You cannot access another tenant's data.")
    if params.get("loan_type") not in LoanType.values:
        raise ValidationError({"loan_type": "Expected RETAIL or COMMERCIAL."})
    try:
        return Portfolio.objects.get(tenant_id=tenant, loan_type=params["loan_type"])
    except Portfolio.DoesNotExist:
        raise NotFound("Portfolio not found.") from None


def _label(portfolio):
    return {"tenant_id": portfolio.tenant_id, "loan_type": portfolio.loan_type}


def _active(portfolio, params):
    version = _positive(params["version"], "version") if "version" in params else None
    try:
        state = WarehouseState.objects.get(portfolio=portfolio)
    except WarehouseState.DoesNotExist:
        raise NotFound("No published warehouse data for this portfolio.") from None
    if version is not None and version != state.version:
        raise reporting.VersionChanged
    state.portfolio = portfolio
    return state


def _metadata(state):
    return {
        **_label(state.portfolio),
        "version": state.version,
        "synced_at": state.synced_at,
        "loan_count": state.loan_count,
        "payment_count": state.payment_count,
    }


def _run(run):
    return {
        "run_id": run.pk,
        "status": run.status,
        "trigger": run.trigger,
        "source_version": run.source_version,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "loans_read": run.loan_count,
        "payments_read": run.payment_count,
        "errors": run.errors,
        "warnings": run.warnings,
        "examples": [
            {key: issue.get(key) for key in ("severity", "code", "kind", "field", "row_number")}
            for issue in run.examples[:48]
        ],
    }


class WarehouseView(APIView):
    authentication_classes = (TenantAPIKeyAuthentication,)
    permission_classes = (IsAuthenticated,)
    renderer_classes = (JSONRenderer,)
    parser_classes = (SyncParser,)

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "private, no-store"
        return response

    def handle_exception(self, exc):
        if isinstance(exc, reporting.BadCursor):
            return Response({"detail": "Invalid page cursor."}, status=400)
        if isinstance(exc, reporting.VersionChanged):
            return Response(
                {"detail": "Version changed. Restart from the first page."}, status=409
            )
        if isinstance(exc, service.PortfolioBusy):
            return Response({"detail": "Portfolio sync already running."}, status=409)
        if isinstance(exc, DatabaseError):
            return Response({"detail": "Warehouse unavailable."}, status=503)
        if isinstance(exc, (APIException, Http404, DjangoPermissionDenied)):
            return super().handle_exception(exc)
        # Keep keys, third-party error strings and financial rows out of debug pages.
        logger.error("Unexpected warehouse request failure (%s)", type(exc).__name__)
        return Response({"detail": "Warehouse request failed."}, status=500)


def _sync_status(run):
    if run.status != SyncRun.Status.FAILED:
        return 200
    if "NO_SNAPSHOT" in run.errors:
        return 404
    if run.errors.keys() & {"STALE_VERSION", "PUBLICATION_CONFLICT", "SOURCE_VERSION_CHANGED"}:
        return 409
    if run.errors.keys() & {"BANK_READ_FAILED", "PORTFOLIO_MISMATCH", "PIPELINE_FAILED"}:
        return 502
    if run.errors.keys() & {"PROCESSOR_FAILED", "DATABASE_FAILED", "INTERRUPTED"}:
        return 503
    return 422


class SyncView(WarehouseView):
    def post(self, request):
        portfolio = _scope(request)
        run = service.sync_portfolio(portfolio, trigger=SyncRun.Trigger.MANUAL)
        current = WarehouseState.objects.filter(portfolio=portfolio).first()
        if current:
            current.portfolio = portfolio
        return Response(
            {
                **_label(portfolio),
                **_run(run),
                "active": _metadata(current) if current else None,
            },
            status=_sync_status(run),
        )


class DataView(WarehouseView):
    def get(self, request):
        portfolio = _scope(request, ("kind", "limit", "after", "version"))
        query = request.query_params
        kind = query.get("kind", "LOAN")
        if kind not in ("LOAN", "PAYMENT"):
            raise ValidationError({"kind": "Expected LOAN or PAYMENT."})
        limit = _positive(query.get("limit", "100"), "limit", maximum=500)
        state = _active(portfolio, query)
        page = reporting.read_page(state, kind, limit, query.get("after"))
        return Response({**_metadata(state), **page})


class ProfileView(WarehouseView):
    def get(self, request):
        portfolio = _scope(request, ("version",))
        state = _active(portfolio, request.query_params)
        return Response({**_metadata(state), **reporting.profile_portfolio(state)})


class RunView(WarehouseView):
    def get(self, request):
        portfolio = _scope(request, ("run_id",))
        runs = SyncRun.objects.filter(portfolio=portfolio)
        if "run_id" in request.query_params:
            run = runs.filter(pk=_positive(request.query_params["run_id"], "run_id")).first()
            if run is None:
                raise NotFound("Run not found.")
            return Response({**_label(portfolio), **_run(run)})
        recent = runs.order_by("-started_at", "-pk")[:10]
        return Response({**_label(portfolio), "runs": [_run(run) for run in recent]})
