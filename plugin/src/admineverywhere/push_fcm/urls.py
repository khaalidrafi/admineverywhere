from django.urls import path

from . import views

urlpatterns = [
    path("push/register/", views.register_token_view, name="push-fcm-register"),
    path("push/unregister/", views.unregister_token_view, name="push-fcm-unregister"),
]
