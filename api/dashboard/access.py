"""Bank identity belongs to the server-side session, never to a URL or a form."""

from functools import wraps
from hashlib import sha256

from adapter.models import TenantAPIKey
from django.middleware.csrf import rotate_token
from django.utils.cache import add_never_cache_headers
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

SESSION_KEY = "portfolio_identity"


def private(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        response = view(request, *args, **kwargs)
        add_never_cache_headers(response)
        response["Referrer-Policy"] = "same-origin"
        response["X-Frame-Options"] = "DENY"
        response["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        return response

    return wrapper


def _binding(key):
    # Distinguish a credential rotation from an unchanged row with the same pk.
    return salted_hmac("dashboard.key", key.key_digest, algorithm="sha256").hexdigest()


@sensitive_variables("raw", "digest")
def sign_in(request):
    if set(request.POST) - {"api_key", "csrfmiddlewaretoken"} or request.FILES:
        return False
    if len(request.POST.getlist("api_key")) != 1:
        return False
    raw = request.POST["api_key"].strip()
    if not 1 <= len(raw) <= 512 or not raw.isascii() or not raw.isprintable() or " " in raw:
        return False
    # Same active-key table and digest format as the adapter REST endpoints.
    digest = sha256(raw.encode("ascii")).hexdigest()
    key = TenantAPIKey.objects.filter(key_digest=digest, is_active=True).first()
    if key is None:
        return False
    request.session.flush()
    rotate_token(request)
    request.session[SESSION_KEY] = [key.pk, key.tenant_id, _binding(key)]
    request.session.set_expiry(1800)
    return True


def identity(request):
    value = request.session.get(SESSION_KEY)
    if not value:
        return None
    key_id, tenant_id, binding = value
    key = (
        TenantAPIKey.objects.filter(pk=key_id, tenant_id=tenant_id, is_active=True)
        .only("tenant_id", "key_digest")
        .first()
    )
    if not key or not constant_time_compare(binding, _binding(key)):
        request.session.flush()
        return None
    return key.tenant_id
