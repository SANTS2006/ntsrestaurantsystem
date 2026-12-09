from django.core.management.base import BaseCommand

from apps.billing.services import run_cycle


class Command(BaseCommand):
    help = "Expire trials, issue renewal invoices, suspend overdue restaurants and check pending payments. Safe to run repeatedly."

    def handle(self, *args, **options):
        self.stdout.write(str(run_cycle()))
