from django.urls import path

from . import views

urlpatterns = [
    path("chat/messages/", views.messages_view, name="team-chat-messages"),
    path("chat/mapping/", views.mapping_view, name="team-chat-mapping"),
]
