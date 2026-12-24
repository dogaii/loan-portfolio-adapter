from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed

from adapter.models import TenantAPIKey
from adapter.security import hash_api_key


class TenantPrincipal:
    def __init__(self, tenant):
        self.tenant = tenant

    @property
    def is_authenticated(self):
        return True


class TenantAPIKeyAuthentication(BaseAuthentication):

    def authenticate(self, request):
        api_key = request.headers.get("X-API-Key")

        if not api_key:
            return None

        try:
            key = TenantAPIKey.objects.select_related(
                "tenant"
            ).get(
                key_digest=hash_api_key(api_key),
                is_active=True
            )
        except TenantAPIKey.DoesNotExist:
            raise AuthenticationFailed("Invalid API key")

        return TenantPrincipal(key.tenant), key

    def authenticate_header(self, request):
        return "ApiKey"