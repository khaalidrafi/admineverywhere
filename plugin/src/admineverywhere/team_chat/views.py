"""HTTP API for the optional team_chat Lark group bridge."""
from __future__ import annotations

import json

from django.contrib.auth import get_user_model
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from admineverywhere.views import _resolve_user

from . import lark_client
from .models import ChatMessage, LarkUserMapping, TeamChatSettings


def _serialize_message(msg: ChatMessage) -> dict:
    return {
        "id": msg.pk,
        "chat_id": msg.chat_id,
        "lark_message_id": msg.lark_message_id,
        "sender_user_id": msg.sender_user_id,
        "sender_open_id": msg.sender_open_id,
        "sender_name": msg.sender_name,
        "direction": msg.direction,
        "text": msg.text,
        "created_at": msg.created_at.isoformat(),
    }


def _require_staff(request):
    user, failure = _resolve_user(request)
    if failure:
        return None, JsonResponse({"errors": failure[1]}, status=failure[0])
    if not user.is_active or not user.is_staff:
        return None, JsonResponse({"errors": ["staff access required"]}, status=403)
    return user, None


@csrf_exempt
def messages_view(request, lark_factory=None, on_message_notify=None):
    """GET: list messages (optional ?sync=1, throttled). POST: send via Lark bot."""
    user, err = _require_staff(request)
    if err is not None:
        return err

    chat_id = lark_client.configured_chat_id()

    if request.method == "GET":
        synced = False
        if request.GET.get("sync") == "1" and chat_id:
            client = lark_factory() if callable(lark_factory) else lark_client.LarkClient()
            try:
                result = lark_client.sync_incoming_messages(
                    chat_id=chat_id,
                    client=client,
                    on_new_message=on_message_notify,
                    respect_cooldown=True,
                )
                synced = result is not None
            except RuntimeError as exc:
                return JsonResponse({"errors": [str(exc)]}, status=502)

        qs = ChatMessage.objects.all()
        if chat_id:
            qs = qs.filter(chat_id=chat_id)
        after_id = request.GET.get("after_id")
        if after_id and after_id.isdigit():
            qs = qs.filter(pk__gt=int(after_id))
        try:
            limit = max(1, min(int(request.GET.get("limit", 100)), 200))
        except ValueError:
            limit = 100
        rows = list(qs.order_by("created_at", "id")[:limit])
        next_poll = lark_client.next_poll_after_seconds(chat_id) if chat_id else 60
        return JsonResponse({
            "results": [_serialize_message(r) for r in rows],
            "synced": synced,
            "next_poll_after_seconds": next_poll,
        })

    if request.method == "POST":
        if not chat_id:
            return JsonResponse({"errors": ["LARK_CHAT_ID is not configured"]}, status=503)
        try:
            payload = json.loads(request.body or b"{}")
        except (ValueError, UnicodeDecodeError):
            return JsonResponse({"errors": ["invalid JSON body"]}, status=400)
        text = str(payload.get("text") or "").strip()
        if not text:
            return JsonResponse({"errors": ["text is required"]}, status=400)

        sender_name = lark_client.staff_display_name(user)
        # Lark POST /open-apis/im/v1/messages accepts tenant_access_token only,
        # so attach the staff sender's name to the bot message body.
        formatted = f"{sender_name}: {text}"
        client = lark_factory() if callable(lark_factory) else lark_client.LarkClient()
        try:
            resp = client.send_group_message(chat_id, formatted)
        except lark_client.LarkRateLimitError as exc:
            return JsonResponse({"errors": [str(exc)]}, status=429)
        except RuntimeError as exc:
            return JsonResponse({"errors": [str(exc)]}, status=502)
        lark_msg_id = str((resp.get("data") or {}).get("message_id") or "").strip() or None
        mapping = LarkUserMapping.objects.filter(user=user).first()
        msg = ChatMessage.objects.create(
            chat_id=chat_id,
            lark_message_id=lark_msg_id,
            sender_user=user,
            sender_open_id=mapping.lark_open_id if mapping else "",
            sender_name=sender_name,
            direction=ChatMessage.DIRECTION_OUT,
            text=text,
            created_at=timezone.now(),
        )
        if callable(on_message_notify):
            on_message_notify(msg)
        return JsonResponse(_serialize_message(msg), status=201)

    return JsonResponse({"errors": [f"method {request.method} not allowed"]}, status=405)


@csrf_exempt
def settings_view(request, lark_factory=None):
    """GET: read active Lark chat group. PUT: superuser sets or clears DB override."""
    user, err = _require_staff(request)
    if err is not None:
        return err

    if request.method == "GET":
        row = TeamChatSettings.objects.filter(pk=1).first()
        body = {
            "lark_chat_id": lark_client.configured_chat_id(),
            "source": lark_client.configured_chat_source(),
            "can_edit": bool(user.is_superuser),
            "updated_at": row.updated_at.isoformat() if row else None,
        }
        if request.GET.get("list_chats") == "1":
            if not user.is_superuser:
                return JsonResponse({"errors": ["only superusers may list Lark chats"]}, status=403)
            client = lark_factory() if callable(lark_factory) else lark_client.LarkClient()
            try:
                resp = client.list_chats()
            except lark_client.LarkRateLimitError as exc:
                return JsonResponse({"errors": [str(exc)]}, status=429)
            except RuntimeError as exc:
                return JsonResponse({"errors": [str(exc)]}, status=502)
            items = (resp.get("data") or {}).get("items") or []
            body["chats"] = [
                {
                    "chat_id": str(item.get("chat_id") or "").strip(),
                    "name": str(item.get("name") or "").strip(),
                }
                for item in items
                if str(item.get("chat_id") or "").strip()
            ]
        return JsonResponse(body)

    if request.method == "PUT":
        if not user.is_superuser:
            return JsonResponse({"errors": ["only superusers may change the team chat group"]}, status=403)
        try:
            payload = json.loads(request.body or b"{}")
        except (ValueError, UnicodeDecodeError):
            return JsonResponse({"errors": ["invalid JSON body"]}, status=400)
        chat_id = str(payload.get("lark_chat_id") or "").strip()
        if chat_id:
            if not chat_id.startswith("oc_"):
                return JsonResponse({"errors": ["lark_chat_id must start with 'oc_'"]}, status=400)
            if len(chat_id) > 128 or any(ch.isspace() for ch in chat_id):
                return JsonResponse({"errors": ["invalid lark_chat_id format"]}, status=400)
        row, _ = TeamChatSettings.objects.update_or_create(
            pk=1,
            defaults={"lark_chat_id": chat_id, "updated_by": user},
        )
        return JsonResponse({
            "lark_chat_id": lark_client.configured_chat_id(),
            "source": lark_client.configured_chat_source(),
            "can_edit": True,
            "updated_at": row.updated_at.isoformat(),
        })

    return JsonResponse({"errors": [f"method {request.method} not allowed"]}, status=405)


@csrf_exempt
def mapping_view(request):
    """GET/PUT staff user <-> Lark open_id (ou_...) mapping."""
    user, err = _require_staff(request)
    if err is not None:
        return err

    User = get_user_model()
    target = user
    if request.method == "GET":
        uid = request.GET.get("user_id")
        if uid and uid.isdigit() and user.is_superuser:
            target = User.objects.filter(pk=int(uid)).first() or user
        m = LarkUserMapping.objects.filter(user=target).first()
        return JsonResponse({
            "user_id": target.pk,
            "username": target.username,
            "lark_open_id": m.lark_open_id if m else "",
            "display_name": m.display_name if m else "",
        })

    if request.method == "PUT":
        try:
            payload = json.loads(request.body or b"{}")
        except (ValueError, UnicodeDecodeError):
            return JsonResponse({"errors": ["invalid JSON body"]}, status=400)
        uid = payload.get("user_id")
        if uid is not None and str(uid) != str(user.pk):
            if not user.is_superuser:
                return JsonResponse({"errors": ["only superusers may map other users"]}, status=403)
            found = User.objects.filter(pk=uid).first()
            if found is None:
                return JsonResponse({"errors": ["user not found"]}, status=404)
            target = found
        open_id = str(payload.get("lark_open_id") or "").strip()
        if not open_id.startswith("ou_"):
            return JsonResponse({"errors": ["lark_open_id must start with 'ou_'"]}, status=400)
        display_name = str(payload.get("display_name") or "").strip()[:120]
        m, _ = LarkUserMapping.objects.update_or_create(
            user=target,
            defaults={"lark_open_id": open_id, "display_name": display_name},
        )
        return JsonResponse({
            "user_id": target.pk,
            "username": target.username,
            "lark_open_id": m.lark_open_id,
            "display_name": m.display_name,
        })

    return JsonResponse({"errors": [f"method {request.method} not allowed"]}, status=405)
