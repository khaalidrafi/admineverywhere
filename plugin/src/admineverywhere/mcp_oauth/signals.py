"""Automatic token revocation on user security state changes (D6).

Revokes all OAuth tokens and unused auth codes whenever a user changes their
password, is deactivated, or loses ``is_staff`` status.
"""
from django.contrib.auth import get_user_model
from django.db.models.signals import pre_save

from .models import revoke_user_tokens

_connected = False


def _on_user_pre_save(sender, instance, **kwargs):
    if not instance.pk:
        return
    try:
        prev = sender.objects.only("password", "is_active", "is_staff").get(pk=instance.pk)
    except sender.DoesNotExist:
        return
    changed = (
        prev.password != instance.password
        or (prev.is_active and not instance.is_active)
        or (prev.is_staff and not instance.is_staff)
    )
    if changed:
        revoke_user_tokens(instance)


def connect():
    global _connected
    if _connected:
        return
    User = get_user_model()
    pre_save.connect(_on_user_pre_save, sender=User, dispatch_uid="mcp_oauth_user_revoke")
    _connected = True
