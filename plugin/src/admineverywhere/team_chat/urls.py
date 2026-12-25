from django.urls import path

from . import views

urlpatterns = [
    path("chat/messages/", views.messages_view, name="team-chat-messages"),
    path("chat/settings/", views.settings_view, name="team-chat-settings"),
    path("chat/mapping/", views.mapping_view, name="team-chat-mapping"),
]
