"""Device push token registration endpoints (staff-only DRF token auth)."""
from __future__ import annotations

import json

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt

from admineverywhere.views import _resolve_user

from .models import DevicePushToken


@csrf_exempt
def register_token_view(request):
    if request.method != "POST":
        return JsonResponse({"errors": [f"method {request.method} not allowed"]}, status=405)
    user, failure = _resolve_user(request)
    if failure:
        return JsonResponse({"errors": failure[1]}, status=failure[0])
    try:
        payload = json.loads(request.body or b"{}")
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"errors": ["invalid JSON body"]}, status=400)
    token = str(payload.get("token") or "").strip()
    if not token:
        return JsonResponse({"errors": ["token is required"]}, status=400)
    platform = str(payload.get("platform") or "android").strip()[:24]
    device_label = str(payload.get("device_label") or "").strip()[:120]
    row, _ = DevicePushToken.objects.update_or_create(
        token=token,
        defaults={
            "user": user,
            "platform": platform,
            "device_label": device_label,
            "is_active": True,
        },
    )
    return JsonResponse({"id": row.pk, "platform": row.platform, "is_active": row.is_active}, status=201)


@csrf_exempt
def unregister_token_view(request):
    if request.method != "POST":
        return JsonResponse({"errors": [f"method {request.method} not allowed"]}, status=405)
    user, failure = _resolve_user(request)
    if failure:
        return JsonResponse({"errors": failure[1]}, status=failure[0])
    try:
        payload = json.loads(request.body or b"{}")
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"errors": ["invalid JSON body"]}, status=400)
    token = str(payload.get("token") or "").strip()
    if not token:
        return JsonResponse({"errors": ["token is required"]}, status=400)
    updated = DevicePushToken.objects.filter(user=user, token=token).update(is_active=False)
    return JsonResponse({"deactivated": updated})
