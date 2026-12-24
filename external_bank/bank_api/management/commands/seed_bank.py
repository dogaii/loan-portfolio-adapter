from django.core.management.base import BaseCommand
from django.db import transaction

from bank_api.models import BankTenant, BankPortfolio, LoanType


class Command(BaseCommand):
    help = "Create bank tenants and portfolios"

    @transaction.atomic
    def handle(self, *args, **options):
        for code in ["BANK001", "BANK002", "BANK003"]:
            tenant, _ = BankTenant.objects.get_or_create(
                code=code
            )

            for loan_type in LoanType.values:
                BankPortfolio.objects.get_or_create(
                    tenant=tenant,
                    loan_type=loan_type
                )

        self.stdout.write(
            self.style.SUCCESS("Bank tenants are ready.")
        )