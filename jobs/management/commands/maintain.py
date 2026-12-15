import time

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from jobs import health, maintenance


class Command(BaseCommand):
    help = "Keep waiting OMERO sessions alive and delete expired archives."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Run once and exit.")
        parser.add_argument(
            "--interval",
            type=int,
            default=None,
            help="Seconds between runs (default TRANSFER_KEEPALIVE_SECONDS).",
        )

    def handle(self, *args, once=False, interval=None, **options):
        interval = interval or settings.TRANSFER_KEEPALIVE_SECONDS
        strikes: dict[int | tuple[int, str], int] = {}
        lost: set[int] = set()
        while True:
            now = timezone.now()
            kept = maintenance.keepalive_sessions(strikes)
            maintenance.reconcile_with_queue(lost)
            purged = maintenance.purge_expired(now)
            maintenance.remind_before_purge(now)
            maintenance.purge_orphan_logins(now)
            health.beat()
            self.stdout.write(f"kept {kept} sessions alive; purged jobs {purged}")
            if once:
                return
            time.sleep(interval)
