import secrets

from django.core.management.base import BaseCommand, CommandError

from adapter.models import Tenant, TenantAPIKey
from adapter.security import hash_api_key


class Command(BaseCommand):
    help = "Generate an API key for a tenant"

    def add_arguments(self, parser):
        parser.add_argument("tenant_code")

    def handle(self, *args, **options):
        tenant_code = options["tenant_code"]

        try:
            tenant = Tenant.objects.get(code=tenant_code)
        except Tenant.DoesNotExist:
            raise CommandError("Tenant does not exist")

        api_key = secrets.token_urlsafe(32)

        TenantAPIKey.objects.create(
            tenant=tenant,
            key_digest=hash_api_key(api_key)
        )

        self.stdout.write(api_key)