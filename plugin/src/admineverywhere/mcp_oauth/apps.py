from django.apps import AppConfig


class McpOAuthConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "admineverywhere.mcp_oauth"
    verbose_name = "MCP OAuth 2.1"

    def ready(self):
        from . import signals  # noqa: F401
        signals.connect()
