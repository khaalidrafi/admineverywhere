"""URL patterns for the optional admineverywhere.mcp_oauth Django app.

Mount at root in the host project so RFC 9728 / RFC 8414 discovery lives at
``/.well-known/...``::

    urlpatterns = [
        path("", include("admineverywhere.mcp_oauth.urls")),
        ...
    ]
"""
from django.urls import path

from . import views

urlpatterns = [
    path(".well-known/oauth-protected-resource", views.protected_resource_metadata,
         name="mcp-oauth-protected-resource"),
    path(".well-known/oauth-protected-resource/mcp", views.protected_resource_metadata,
         name="mcp-oauth-protected-resource-mcp"),
    path(".well-known/oauth-authorization-server", views.authorization_server_metadata,
         name="mcp-oauth-authorization-server"),
    path("oauth/register", views.register_client, name="mcp-oauth-register"),
    path("oauth/authorize", views.authorize, name="mcp-oauth-authorize"),
    path("oauth/token", views.token_endpoint, name="mcp-oauth-token"),
    path("oauth/revoke", views.revoke_endpoint, name="mcp-oauth-revoke"),
    path("oauth/connections/", views.connections_view, name="mcp-oauth-connections"),
    path("oauth/connections/<int:pk>/revoke/", views.revoke_connection_view,
         name="mcp-oauth-connection-revoke"),
]
