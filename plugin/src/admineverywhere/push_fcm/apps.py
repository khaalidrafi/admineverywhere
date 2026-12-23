from django.apps import AppConfig


class PushFcmConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "admineverywhere.push_fcm"
    verbose_name = "Push Notifications (FCM V1 only)"
