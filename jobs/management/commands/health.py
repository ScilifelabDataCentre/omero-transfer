from django.core.management.base import BaseCommand, CommandError

from jobs import health


class Command(BaseCommand):
    help = (
        "Exit 1 if the database, Redis, the scheduler or the workers are not "
        "working. For an exec health probe."
    )

    def handle(self, *args, **options):
        found = health.problems()
        if found:
            raise CommandError("; ".join(found))
        self.stdout.write("ok")
