from django.core.management.base import BaseCommand, CommandError

from admineverywhere.team_chat import lark_client


class Command(BaseCommand):
    help = "Poll incoming group messages from the configured international Lark chat."

    def add_arguments(self, parser):
        parser.add_argument("--chat-id", default=None, help="Override LARK_CHAT_ID")
        parser.add_argument("--page-size", type=int, default=50, help="Messages to fetch (1-50)")

    def handle(self, *args, **options):
        try:
            created = lark_client.sync_incoming_messages(
                chat_id=options["chat_id"],
                page_size=options["page_size"],
            )
        except RuntimeError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(f"Synced {len(created)} new message(s)."))
