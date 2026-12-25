"""Run as one separate supervised process alongside the Django services."""

from time import sleep

from adapter.polling import poll_all
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, close_old_connections
from django.utils import timezone


class Command(BaseCommand):
    help = "Check every configured bank portfolio and import unseen source versions."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Run one sweep and exit.")
        parser.add_argument(
            "--dry-run", action="store_true", help="Inspect versions without any warehouse writes."
        )
        parser.add_argument(
            "--interval", type=int, default=30, help="Seconds to wait between sweeps (default 30)."
        )

    def sweep(self, dry_run):
        count = 0
        for portfolio, result in poll_all(dry_run=dry_run):
            stamp = timezone.now().isoformat(timespec="seconds")
            version = f" v{result.version}" if result.version is not None else ""
            run = f" run={result.run_id}" if result.run_id is not None else ""
            self.stdout.write(
                f"{stamp} {portfolio.tenant_id} {portfolio.loan_type}{version} | {result.status}{run}"
            )
            count += 1
        self.stdout.write(f"Checked: {count} portfolios")

    def handle(self, *args, **options):
        if options["interval"] <= 0:
            raise CommandError("The polling interval must be positive.")
        if options["dry_run"]:
            self.stdout.write("DRY RUN | Metadata only")
        try:
            while True:
                close_old_connections()
                try:
                    self.sweep(options["dry_run"])
                except DatabaseError:
                    if options["once"]:
                        raise CommandError("Portfolio list unavailable.") from None
                    self.stderr.write("Portfolio list unavailable. Retrying on the next sweep.")
                finally:
                    close_old_connections()
                if options["once"]:
                    return
                sleep(options["interval"])
        except KeyboardInterrupt:
            self.stdout.write("Polling stopped.")
