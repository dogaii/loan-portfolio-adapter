"""Operator-only local command. No portfolio replacement without --publish."""

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from adapter.models import LoanType, Portfolio, SyncRun, WarehouseState
from adapter.warehouse.service import PortfolioBusy, sync_portfolio


class Command(BaseCommand):
    help = "Check a bank portfolio. Add --publish to replace its current data if valid."

    def add_arguments(self, parser):
        parser.add_argument("tenant_id")
        parser.add_argument("loan_type", choices=LoanType.values)
        parser.add_argument("--publish", action="store_true")
        parser.add_argument(
            "--expect-version", type=int, help="Stop if the bank now offers another version."
        )

    def handle(self, *args, **options):
        version = options["expect_version"]
        if version is not None and version < 1:
            raise CommandError("The expected version must be positive.")
        try:
            portfolio = Portfolio.objects.get(
                tenant_id=options["tenant_id"], loan_type=options["loan_type"]
            )
            trigger = SyncRun.Trigger.MANUAL if options["publish"] else SyncRun.Trigger.CHECK
            run = sync_portfolio(portfolio, trigger=trigger, expected_version=version)
            state = WarehouseState.objects.filter(portfolio=portfolio).first()
        except Portfolio.DoesNotExist:
            raise CommandError("Unknown portfolio. Check the seeded tenants.") from None
        except PortfolioBusy:
            raise CommandError("This portfolio already has a running import.") from None
        except DatabaseError:
            raise CommandError("Warehouse unavailable. Check migrations and PostgreSQL.") from None

        self.stdout.write(
            f"{portfolio.tenant_id} {portfolio.loan_type} | run {run.pk} | {run.status}"
        )
        self.stdout.write(f"Source version: {run.source_version}")
        self.stdout.write(f"Read: {run.loan_count} loans, {run.payment_count} payments")
        for label, counts in (("Errors", run.errors), ("Warnings", run.warnings)):
            self.stdout.write(f"{label}: {sum(counts.values())}")
            for code, n in sorted(counts.items()):
                self.stdout.write(f"  {code}: {n}")
        if state:
            self.stdout.write(
                f"Active: v{state.version} | {state.loan_count} loans | {state.payment_count} payments"
            )
        else:
            self.stdout.write("Active: none")
        if run.status == SyncRun.Status.FAILED:
            for issue in run.examples:
                if issue["severity"] == "ERROR":
                    self.stdout.write(
                        f"First error: {issue['code']} | {issue['kind']} "
                        f"| row {issue['row_number']} | field {issue['field']}"
                    )
                    break
            raise CommandError("Sync failed. No new portfolio was published.")
