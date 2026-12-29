"""Prune expired auth codes, rate-limit buckets, and unused DCR clients (D4, F6)."""
from django.core.management.base import BaseCommand

from admineverywhere.mcp_oauth import ratelimit


class Command(BaseCommand):
    help = "Delete expired MCP OAuth codes, rate-limit counters, and unused DCR clients."

    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            default=None,
            help="Retention days for unused self-registered clients.",
        )

    def handle(self, *args, **options):
        stats = ratelimit.cleanup_unused(days=options["days"])
        self.stdout.write(
            f"cleaned codes={stats['codes_deleted']} "
            f"rate_limits={stats['rate_limits_deleted']} "
            f"clients={stats['clients_deleted']}"
        )
