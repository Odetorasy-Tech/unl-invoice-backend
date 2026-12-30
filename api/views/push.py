"""Turn push notifications on or off for this phone or computer, and pick which ones to get."""
import json

from rest_framework import serializers
from rest_framework.decorators import api_view
from rest_framework.response import Response

from api.lib import push
from api.lib.errors import ApiError
from api.lib.validate import parse
from api.models import PushSubscription


def _state(request, endpoint: str = "") -> dict:
    subs = list(PushSubscription.objects.filter(user_id=request.user.id).order_by("-created_at"))
    muted = sorted({m for s in subs for m in (s.muted or [])})
    return {
        "publicKey": push.keys()[0],
        "events": [{"key": k, "label": push.EVENTS[k], "on": k not in muted} for k in push.CHOOSABLE],
        "devices": [{"id": s.id, "device": s.device or "Unknown device", "createdAt": s.created_at,
                     "lastSentAt": s.last_sent_at, "thisDevice": bool(endpoint) and s.endpoint == endpoint}
                    for s in subs],
    }


@api_view(["GET"])
def push_state(request):
    return Response(_state(request, request.query_params.get("endpoint", "")))


class SubscribeBody(serializers.Serializer):
    endpoint = serializers.URLField(max_length=2000)
    p256dh = serializers.CharField(max_length=200)
    auth = serializers.CharField(max_length=100)
    device = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")


@api_view(["POST"])
def push_subscribe(request):
    b = parse(SubscribeBody, request.data)
    if not b["endpoint"].startswith("https://"):
        raise ApiError("This browser gave an address the app can't use for notifications", 400)
    mine = PushSubscription.objects.filter(user_id=request.user.id).first()
    PushSubscription.objects.update_or_create(
        endpoint=b["endpoint"],
        defaults={"user_id": request.user.id, "p256dh": b["p256dh"], "auth": b["auth"], "device": b["device"][:200],
                  "muted": list(mine.muted or []) if mine else []},
    )
    return Response(_state(request, b["endpoint"]), status=201)


class EndpointBody(serializers.Serializer):
    endpoint = serializers.CharField(required=False, allow_blank=True, default="")
    id = serializers.IntegerField(required=False)


@api_view(["POST"])
def push_unsubscribe(request):
    b = parse(EndpointBody, request.data)
    qs = PushSubscription.objects.filter(user_id=request.user.id)
    if b.get("id"):
        qs = qs.filter(id=b["id"])
    elif b["endpoint"]:
        qs = qs.filter(endpoint=b["endpoint"])
    else:
        raise ApiError("Say which device to turn off", 400)
    qs.delete()
    return Response(_state(request, b["endpoint"]))


class EventsBody(serializers.Serializer):
    on = serializers.ListField(child=serializers.ChoiceField(choices=push.CHOOSABLE), allow_empty=True)


@api_view(["PUT"])
def push_events(request):
    on = set(parse(EventsBody, request.data)["on"])
    muted = [k for k in push.CHOOSABLE if k not in on]
    PushSubscription.objects.filter(user_id=request.user.id).update(muted=muted)
    return Response(_state(request, request.query_params.get("endpoint", "")))


@api_view(["POST"])
def push_test(request):
    b = parse(EndpointBody, request.data)
    subs = PushSubscription.objects.filter(user_id=request.user.id)
    if b["endpoint"]:
        subs = subs.filter(endpoint=b["endpoint"])
    subs = list(subs)
    if not subs:
        raise ApiError("Notifications are not on for this device yet", 400)
    payload = json.dumps({"title": "Notifications are working",
                          "body": "You will get alerts here for the things you picked.",
                          "url": "/profile", "tag": "test"})
    sent = sum(1 for s in subs if push.send_one(s, payload))
    if not sent:
        raise ApiError("The browser's push service did not accept it. Turn notifications off and on again.", 502)
    return Response({"sent": sent})


# ---- daily digest (push and/or email), off until the person turns it on


def _digest_json(user_id):
    from api.models import AutomationSettings, UserDigest

    d = UserDigest.objects.filter(user_id=user_id).first()
    a = AutomationSettings.objects.filter(id=1).first()
    return {"byPush": bool(d and d.by_push), "byEmail": bool(d and d.by_email),
            "hour": a.digest_hour if a else 7}


class DigestBody(serializers.Serializer):
    byPush = serializers.BooleanField(required=False)
    byEmail = serializers.BooleanField(required=False)


@api_view(["GET", "PUT"])
def my_digest(request):
    from django.utils import timezone

    from api.models import UserDigest

    if request.method == "PUT":
        b = parse(DigestBody, request.data)
        d, _ = UserDigest.objects.get_or_create(user_id=request.user.id)
        if "byPush" in b:
            d.by_push = b["byPush"]
        if "byEmail" in b:
            d.by_email = b["byEmail"]
        d.updated_at = timezone.now()
        d.save()
    return Response(_digest_json(request.user.id))
