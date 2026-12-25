from django.contrib import admin

from .models import ChatMessage, LarkUserMapping, TeamChatSettings


@admin.register(TeamChatSettings)
class TeamChatSettingsAdmin(admin.ModelAdmin):
    list_display = ("lark_chat_id", "updated_by", "updated_at")


@admin.register(LarkUserMapping)
class LarkUserMappingAdmin(admin.ModelAdmin):
    list_display = ("user", "lark_open_id", "display_name", "updated_at")
    search_fields = ("user__username", "lark_open_id", "display_name")


@admin.register(ChatMessage)
class ChatMessageAdmin(admin.ModelAdmin):
    list_display = ("created_at", "direction", "sender_name", "sender_user", "text")
    list_filter = ("direction", "chat_id")
    search_fields = ("sender_name", "sender_open_id", "text")
