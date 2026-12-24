import secrets

from django.core.management.base import BaseCommand, CommandError

from bank_api.models import BankTenant, BankAPIKey
from bank_api.security import hash_api_key


class Command(BaseCommand):
    help = "Generate an external bank API key"

    def add_arguments(self, parser):
        parser.add_argument("tenant_code")

    def handle(self, *args, **options):
        try:
            tenant = BankTenant.objects.get(
                code=options["tenant_code"]
            )
        except BankTenant.DoesNotExist:
            raise CommandError("Bank tenant does not exist")

        api_key = secrets.token_urlsafe(32)

        BankAPIKey.objects.create(
            tenant=tenant,
            key_digest=hash_api_key(api_key)
        )

        self.stdout.write(api_key)