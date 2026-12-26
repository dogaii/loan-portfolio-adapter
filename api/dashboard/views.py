"""HTML endpoints share the same tenant-scoped warehouse services as the REST API."""

from adapter.bank_client import BankClient, BankClientError
from adapter.models import LoanType, Portfolio, SyncRun, WarehouseState
from django.db import DatabaseError
from django.http import HttpResponse, HttpResponseNotAllowed
from django.middleware.csrf import rotate_token
from django.shortcuts import redirect, render
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from adapter import bank_upload
from adapter.warehouse import reporting, service

from . import access, mappings, presentation

NAV = (
    ("overview", "Overview", "grid"),
    ("records", "Records", "rows"),
    ("profile", "Field profile", "bars"),
    ("health", "Data health", "shield"),
    ("upload", "Upload CSV", "upload"),
    ("history", "Sync history", "history"),
)
SCREENS = {item[0] for item in NAV}
POST_FIELDS = {"csrfmiddlewaretoken"}
UPLOAD_FIELDS = {"expected", "unit", "confirm"}
FILES = {"loans", "payments"}


def go(kind, screen="overview"):
    return redirect("dashboard:screen", loan_type=kind, screen=screen)


def failure(message="Invalid request.", status=400):
    return HttpResponse(message, status=status, content_type="text/plain")


@access.private
@require_GET
def home(request):
    if request.GET:
        return failure()
    return go("commercial") if access.identity(request) else redirect("dashboard:login")


@access.private
@sensitive_post_parameters("api_key")
@csrf_protect
@require_http_methods(["GET", "POST"])
def login(request):
    if request.GET:
        return failure()
    if access.identity(request):
        return go("commercial")
    if request.method == "POST":
        if access.sign_in(request):
            return go("commercial")
        return render(request, "dashboard/login.html", {"invalid": True}, status=401)
    return render(request, "dashboard/login.html")


@access.private
@require_POST
@csrf_protect
def logout(request):
    request.session.flush()
    rotate_token(request)
    return redirect("dashboard:login")


def _single(mapping, allowed):
    return not set(mapping) - allowed and all(len(mapping.getlist(k)) == 1 for k in mapping)


def _valid_request(request, screen):
    if request.method == "GET":
        if screen == "history" and request.GET:
            return _single(request.GET, {"view", "before"}) and request.GET.get("view") == "mappings"
        allowed = {"kind", "after", "version", "plan"} if screen == "records" else set()
        return _single(request.GET, allowed)
    if request.GET:
        return False
    if screen == "upload":
        return (
            _single(request.POST, POST_FIELDS | UPLOAD_FIELDS)
            and _single(request.FILES, FILES)
            and set(request.FILES) == FILES
        )
    return _single(request.POST, POST_FIELDS) and not request.FILES


def _sync(request, portfolio):
    try:
        run = service.sync_portfolio(portfolio, trigger=SyncRun.Trigger.MANUAL)
    except service.PortfolioBusy:
        return failure("This portfolio is already syncing. Check Sync history.", 409)
    except (DatabaseError, RuntimeError, ValueError):
        return failure("Sync could not finish. Check Sync history.", 503)
    request.session["sync_note"] = [portfolio.pk, run.pk]
    return go(portfolio.loan_type.lower())


def _upload(request, portfolio, ctx):
    if request.method == "POST":
        if request.POST.get("confirm") != "yes":
            ctx["upload_error"] = "Confirm the bank and loan type first."
        else:
            try:
                snapshot = bank_upload.upload_pair(
                    portfolio,
                    expected=request.POST.get("expected"),
                    unit=request.POST.get("unit"),
                    loans=request.FILES["loans"],
                    payments=request.FILES["payments"],
                )
            except bank_upload.UploadError as exc:
                ctx["upload_error"] = str(exc)
            except BankClientError:
                ctx["upload_error"] = (
                    "Cannot reach the bank. Check the bank service and its credentials."
                )
            else:
                request.session["uploaded"] = [portfolio.pk, snapshot.version]
                return go(portfolio.loan_type.lower(), "upload")
    # Fetch bank metadata only on the upload screen. Other views work offline.
    try:
        with BankClient(portfolio.tenant_id) as bank:
            ctx["source"] = bank_upload.latest_or_empty(bank, portfolio.loan_type)
    except BankClientError:
        ctx["offline"] = True
    receipt = request.session.pop("uploaded", None)
    if receipt and receipt[0] == portfolio.pk:
        ctx["received"] = receipt[1]
    return render(
        request, "dashboard/upload.html", ctx, status=400 if ctx.get("upload_error") else 200
    )


def _page(request, portfolio, screen):
    state = WarehouseState.objects.filter(portfolio=portfolio).first()
    if state:
        state.portfolio = portfolio
    ctx = {
        "nav": NAV,
        "screen": screen,
        "portfolio": portfolio,
        "bank": portfolio.tenant_id,
        "kind": portfolio.loan_type.lower(),
        "state": state,
    }
    if screen == "upload":
        return _upload(request, portfolio, ctx)
    ctx.update(presentation.run_status(portfolio, state))
    if screen == "overview":
        note = request.session.pop("sync_note", None)
        if note and note[0] == portfolio.pk:
            ctx["receipt"] = portfolio.sync_runs.filter(pk=note[1]).first()
        if state:
            ctx.update(presentation.overview(state))
    elif screen == "records":
        version = request.GET.get("version")
        if version is not None and (not state or str(state.version) != version):
            raise reporting.VersionChanged
        if state:
            ctx.update(presentation.records(state, request.GET))
    elif screen == "profile" and state:
        ctx.update(presentation.profile(state))
    elif screen == "history" and request.GET.get("view") == "mappings":
        ctx.update(mappings.mapping_page(portfolio, request.GET.get("before")))
    elif screen == "history":
        runs = portfolio.sync_runs.order_by("-started_at", "-pk")[:20]
        ctx["history"] = [(run, presentation.issues(run)) for run in runs]
    if state:
        reporting.ensure_current(state)
    return render(request, "dashboard/" + screen + ".html", ctx)


@access.private
@csrf_protect
@require_http_methods(["GET", "POST"])
def workspace(request, loan_type, screen):
    tenant = access.identity(request)
    if not tenant:
        return redirect("dashboard:login")
    if loan_type not in {"commercial", "retail"} or screen not in SCREENS | {"sync"}:
        return failure("Page not found.", 404)
    if screen == "sync" and request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    if request.method == "POST" and screen not in {"upload", "sync"}:
        return HttpResponseNotAllowed(["GET"])
    if not _valid_request(request, screen):
        return failure("Use the fields on this page only. Check both CSV files.", 400)
    portfolio = Portfolio.objects.filter(
        tenant_id=tenant, loan_type=LoanType(loan_type.upper())
    ).first()
    if portfolio is None:
        return failure("Portfolio unavailable.", 404)
    if screen == "sync":
        return _sync(request, portfolio)
    try:
        return _page(request, portfolio, screen)
    except mappings.InvalidPage:
        return failure("Invalid page. Reopen AI mappings.", 400)
    except reporting.BadCursor:
        return failure("Invalid page. Reopen Records.", 400)
    except reporting.VersionChanged:
        return render(
            request, "dashboard/changed.html", {"kind": loan_type, "screen": screen}, status=409
        )
    except DatabaseError:
        return failure("The warehouse is unavailable. Try again later.", 503)
