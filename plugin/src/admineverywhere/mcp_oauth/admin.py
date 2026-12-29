from django.contrib import admin
from django.utils import timezone

from .models import McpOAuthClient, McpOAuthCode, McpOAuthToken


@admin.action(description="Revoke selected MCP OAuth tokens")
def revoke_tokens(modeladmin, request, queryset):
    queryset.filter(revoked_at__isnull=True).update(revoked_at=timezone.now())


@admin.register(McpOAuthClient)
class McpOAuthClientAdmin(admin.ModelAdmin):
    list_display = ("client_id", "client_name", "is_verified_name", "token_endpoint_auth_method", "last_used_at", "created_at")
    search_fields = ("client_id", "client_name")
    list_filter = ("is_verified_name", "token_endpoint_auth_method")


@admin.register(McpOAuthCode)
class McpOAuthCodeAdmin(admin.ModelAdmin):
    list_display = ("client", "user", "callback_host", "expires_at", "used_at")
    list_filter = ("used_at",)


@admin.register(McpOAuthToken)
class McpOAuthTokenAdmin(admin.ModelAdmin):
    list_display = ("client", "user", "callback_host", "scope", "expires_at", "revoked_at", "last_used_at")
    list_filter = ("revoked_at", "callback_host")
    actions = [revoke_tokens]
