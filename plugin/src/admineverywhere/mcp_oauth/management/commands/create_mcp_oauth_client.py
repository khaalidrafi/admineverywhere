"""Create a confidential OAuth 2.1 client for remote MCP connectors.

Reused from Gemini 4 Hydrogen's command, hardened to enforce the exact same
callback allowlist used by DCR and the env-var client option (D3, F1).
"""
import secrets

from django.core.management.base import BaseCommand, CommandError

from admineverywhere.mcp_oauth import config
from admineverywhere.mcp_oauth.models import McpOAuthClient
from admineverywhere.mcp_oauth.views import _sha256_hex


class Command(BaseCommand):
    help = "Create a verified MCP OAuth 2.1 client (prints client_id and client_secret once)."

    def add_arguments(self, parser):
        parser.add_argument("--name", required=True, help="Display name.")
        parser.add_argument(
            "--redirect-uri",
            action="append",
            dest="redirect_uris",
            required=True,
            help="Allowed callback URL from MCP_OAUTH_CALLBACK_ALLOWLIST (repeatable).",
        )
        parser.add_argument(
            "--auth-method",
            choices=["client_secret_post", "client_secret_basic", "none"],
            default="client_secret_post",
            help="Client authentication method at /oauth/token.",
        )

    def handle(self, *args, **options):
        redirect_uris = list(dict.fromkeys(options["redirect_uris"]))
        for uri in redirect_uris:
            if not config.is_allowed_redirect_uri(uri):
                raise CommandError(
                    f"Callback URI is not allowed by MCP_OAUTH_CALLBACK_ALLOWLIST: {uri}"
                )
        auth_method = options["auth_method"]
        client_id = "aemcp_" + secrets.token_urlsafe(18)
        client_secret = ""
        secret_hash = ""
        if auth_method in ("client_secret_post", "client_secret_basic"):
            client_secret = secrets.token_urlsafe(32)
            secret_hash = _sha256_hex(client_secret)
        McpOAuthClient.objects.create(
            client_id=client_id,
            client_name=options["name"][:160],
            is_verified_name=True,
            redirect_uris=redirect_uris,
            token_endpoint_auth_method=auth_method,
            client_secret_hash=secret_hash,
        )
        self.stdout.write(f"client_id={client_id}")
        if client_secret:
            self.stdout.write(f"client_secret={client_secret}")
        self.stdout.write(f"auth_method={auth_method}")
        self.stdout.write(f"redirect_uris={','.join(redirect_uris)}")
