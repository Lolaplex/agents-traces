"""Typed first-party chat event helpers.

The durable log keeps complete provenance. Prompt projection is deliberately
separate and sanitizes these fields before anything reaches a model.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional
from urllib.parse import quote

from .assemble import record_message
from .conversation import conversation_dict, conversation_key
from .models import TraceEvent, normalize_epistemic_fields
from .store import TraceStore

CHAT_SCHEMA = "agents-traces.chat/v1"
REACTION_SCHEMA = "agents-traces.chat-reaction/v1"
DELIVERY_SCHEMA = "agents-traces.chat-delivery/v1"


def _part(value: Any) -> str:
    return quote(str(value or "").strip(), safe="")


def normalize_actor(
    actor: Mapping[str, Any] | None = None,
    *,
    kind: str = "",
    provider: str = "",
    subject: str = "",
    username: str = "",
    display_name: str = "",
    server_nick: str = "",
    user_id: str = "",
    did: str = "",
) -> dict[str, str]:
    """Normalize actor attribution without conflating identity fields."""
    src = dict(actor or {})
    out = {
        "kind": str(kind or src.get("kind") or "").strip(),
        "provider": str(provider or src.get("provider") or "").strip().lower(),
        "subject": str(subject or src.get("subject") or "").strip(),
        "username": str(username or src.get("username") or "").strip(),
        "display_name": str(display_name or src.get("display_name") or "").strip(),
        "server_nick": str(server_nick or src.get("server_nick") or "").strip(),
        "user_id": str(user_id or src.get("user_id") or "").strip(),
        "did": str(did or src.get("did") or "").strip(),
    }
    return {k: v for k, v in out.items() if v}


def actor_stable_key(actor: Mapping[str, Any] | None) -> str:
    a = normalize_actor(actor)
    if a.get("user_id"):
        return "u:" + a["user_id"]
    if a.get("did"):
        return "did:" + a["did"]
    if a.get("provider") and a.get("subject"):
        return a["provider"] + ":" + a["subject"]
    return a.get("kind") or "unknown"


def _conversation_parts(
    conversation: str | Mapping[str, Any] | None,
    platform: str,
    space_id: str,
    channel_id: str,
    thread_id: str,
) -> tuple[str, dict[str, str]]:
    key = conversation_key(
        conversation,
        platform=platform,
        space_id=space_id,
        channel_id=channel_id,
        thread_id=thread_id,
    )
    return key, conversation_dict(key)


def record_chat_message(
    session: str,
    role: str,
    content: str,
    *,
    store: Optional[TraceStore] = None,
    actor: Mapping[str, Any] | None = None,
    conversation: str | Mapping[str, Any] | None = None,
    platform: str = "",
    space_id: str = "",
    channel_id: str = "",
    thread_id: str = "",
    platform_message_id: str = "",
    delivery_kind: str = "",
    reply_to: str = "",
    room_mode: bool = False,
    channel: str = "",
    user: str = "",
    user_id: str = "",
    project: str = "",
    workspace: str = "",
    persona: str = "",
    binary_refs: Optional[list[dict[str, str]]] = None,
    origin: str = "live",
    producer: str = "",
    sync_scope: str = "none",
    natural_key: str = "",
    ts: str = "",
    metadata_extra: Mapping[str, Any] | None = None,
) -> TraceEvent:
    """Append a schema-tagged chat turn while preserving legacy readers."""
    conv, conv_dict = _conversation_parts(conversation, platform, space_id, channel_id, thread_id)
    actor_dict = normalize_actor(actor)
    if actor_dict and not actor_dict.get("kind"):
        actor_dict["kind"] = "user" if str(role).lower() == "user" else "agent"
    platform_meta = {
        k: v
        for k, v in {
            "platform": (platform or channel).lower(),
            "space_id": space_id,
            "channel_id": channel_id,
            "thread_id": thread_id,
            "message_id": str(platform_message_id or ""),
        }.items()
        if v
    }
    if not natural_key and platform_meta.get("platform") and conv and platform_meta.get("message_id"):
        natural_key = "chatmsg:{}:{}:{}".format(
            _part(platform_meta["platform"]), _part(conv), _part(platform_meta["message_id"])
        )
    extra: dict[str, Any] = {**(metadata_extra or {}), "schema": CHAT_SCHEMA}
    if conv:
        extra["conversation"] = conv
        extra["conversation_ref"] = conv_dict
    if actor_dict:
        extra["actor"] = actor_dict
    if platform_meta:
        extra["platform"] = platform_meta
    if delivery_kind:
        extra["delivery_kind"] = delivery_kind
    if reply_to:
        extra["reply_to"] = str(reply_to)
    if room_mode:
        extra["room_mode"] = True
    return record_message(
        session,
        role,
        content,
        store=store,
        channel=channel or platform,
        user=user or (
            str(actor_dict.get("subject") or "")
            if actor_dict.get("kind") in {"user", "human", "member"}
            else ""
        ),
        user_id=user_id or str(actor_dict.get("user_id") or ""),
        project=project,
        workspace=workspace,
        persona=persona,
        binary_refs=binary_refs,
        origin=origin,
        metadata_extra=extra,
        producer=producer,
        sync_scope=sync_scope,
        natural_key=natural_key,
        ts=ts,
    )


def normalize_emoji(emoji: str | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(emoji, Mapping):
        name = str(emoji.get("name") or "").strip()
        custom_id = str(emoji.get("id") or "").strip()
        unicode = str(emoji.get("unicode") or "").strip()
        animated = bool(emoji.get("animated") or False)
    else:
        raw = str(emoji or "").strip()
        name = raw.strip(":")
        custom_id = ""
        unicode = raw if raw and not (raw.startswith(":") and raw.endswith(":")) else ""
        animated = False
    key = custom_id or unicode or name
    out: dict[str, Any] = {"key": key}
    if name:
        out["name"] = name
    if custom_id:
        out["id"] = custom_id
    if unicode:
        out["unicode"] = unicode
    if animated:
        out["animated"] = True
    return out


def record_chat_reaction(
    session: str,
    *,
    store: Optional[TraceStore] = None,
    action: str,
    emoji: str | Mapping[str, Any],
    actor: Mapping[str, Any] | None = None,
    target_message_id: str = "",
    target_event_id: str = "",
    conversation: str | Mapping[str, Any] | None = None,
    platform: str = "",
    space_id: str = "",
    channel_id: str = "",
    thread_id: str = "",
    count: int | None = None,
    origin: str = "live",
    producer: str = "",
    sync_scope: str = "none",
    natural_key: str = "",
    metadata_extra: Optional[dict[str, Any]] = None,
) -> TraceEvent:
    """Append feedback-only reaction facts. They have no control authority."""
    act = str(action or "").strip().lower()
    if act not in {"add", "remove", "remove_all", "remove_emoji", "count"}:
        raise ValueError(f"unsupported reaction action: {action!r}")
    conv, conv_dict = _conversation_parts(conversation, platform, space_id, channel_id, thread_id)
    actor_dict = normalize_actor(actor)
    emoji_dict = normalize_emoji(emoji)
    if not emoji_dict.get("key"):
        raise ValueError("reaction emoji is required")
    target_message_id = str(target_message_id or "").strip()
    actor_key = actor_stable_key(actor_dict) if actor_dict else "anonymous_aggregate"
    if not natural_key:
        natural_key = "chatreact:{}:{}:{}:{}:{}:{}".format(
            _part(act),
            _part((platform or "").lower()),
            _part(conv),
            _part(target_message_id or target_event_id),
            _part(actor_key),
            _part(str(emoji_dict["key"])),
        )
    metadata: dict[str, Any] = {
        "schema": REACTION_SCHEMA,
        "action": act,
        "emoji": emoji_dict,
        "actor": actor_dict,
        "target": {
            k: v
            for k, v in {
                "platform_message_id": target_message_id,
                "event_id": target_event_id,
            }.items()
            if v
        },
    }
    if conv:
        metadata["conversation"] = conv
        metadata["conversation_ref"] = conv_dict
    platform_meta = {
        k: v
        for k, v in {
            "platform": platform.lower(),
            "space_id": space_id,
            "channel_id": channel_id,
            "thread_id": thread_id,
        }.items()
        if v
    }
    if platform_meta:
        metadata["platform"] = platform_meta
    if count is not None:
        metadata["count"] = int(count)
    if metadata_extra:
        metadata.update(metadata_extra)
    event = TraceEvent(
        session=session,
        type="chat_reaction",
        origin=origin,
        producer=producer or None,
        natural_key=natural_key or None,
        sync_scope=sync_scope or None,
        metadata=metadata,
    )
    normalize_epistemic_fields(event)
    (store or TraceStore()).append(event)
    return event


def record_chat_delivery(
    session: str,
    *,
    store: Optional[TraceStore] = None,
    actor: Mapping[str, Any] | None = None,
    conversation: str | Mapping[str, Any] | None = None,
    platform: str = "",
    space_id: str = "",
    channel_id: str = "",
    thread_id: str = "",
    platform_message_ids: Optional[list[str]] = None,
    run_id: str = "",
    approval_id: str = "",
    part_count: int = 0,
    origin: str = "live",
    producer: str = "",
    sync_scope: str = "none",
    metadata_extra: Optional[dict[str, Any]] = None,
) -> TraceEvent:
    """Correlate durable outbound platform message ids with one run/session."""
    conv, conv_dict = _conversation_parts(conversation, platform, space_id, channel_id, thread_id)
    ids = [str(x) for x in (platform_message_ids or []) if str(x).strip()]
    first_id = ids[0] if ids else ""
    natural_key = ""
    if platform and conv and first_id:
        natural_key = "chatdelivery:{}:{}:{}".format(_part(platform.lower()), _part(conv), _part(first_id))
    metadata: dict[str, Any] = {
        "schema": DELIVERY_SCHEMA,
        "actor": normalize_actor(actor),
        "platform_message_ids": ids,
        "delivery": {
            k: v
            for k, v in {
                "run_id": run_id,
                "approval_id": approval_id,
                "part_count": int(part_count or len(ids)),
            }.items()
            if v not in ("", 0)
        },
    }
    if conv:
        metadata["conversation"] = conv
        metadata["conversation_ref"] = conv_dict
    platform_meta = {
        k: v
        for k, v in {
            "platform": platform.lower(),
            "space_id": space_id,
            "channel_id": channel_id,
            "thread_id": thread_id,
        }.items()
        if v
    }
    if platform_meta:
        metadata["platform"] = platform_meta
    if metadata_extra:
        metadata.update(metadata_extra)
    event = TraceEvent(
        session=session,
        type="chat_delivery",
        origin=origin,
        producer=producer or None,
        natural_key=natural_key or None,
        sync_scope=sync_scope or None,
        metadata=metadata,
    )
    normalize_epistemic_fields(event)
    (store or TraceStore()).append(event)
    return event
