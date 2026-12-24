from django.core.management.base import BaseCommand
from django.db import transaction

from adapter.models import Tenant, Portfolio, LoanType


class Command(BaseCommand):
    help = "Create initial tenants and portfolios"

    @transaction.atomic
    def handle(self, *args, **options):
        for code in ["BANK001", "BANK002", "BANK003"]:
            tenant, _ = Tenant.objects.get_or_create(
                code=code
            )

            for loan_type in LoanType.values:
                Portfolio.objects.get_or_create(
                    tenant=tenant,
                    loan_type=loan_type
                )

        self.stdout.write(
            self.style.SUCCESS(
                "Tenants and portfolios are ready."
            )
        )
