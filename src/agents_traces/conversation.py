"""Canonical room/conversation references shared by chat adapters.

A conversation is the delivery room, independent of the human actor who
spoke. Keys are deterministic, percent-escaped, and safe for JSON metadata:
``platform:space:channel[:thread]``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping
from urllib.parse import quote, unquote


def _seg(value: Any) -> str:
    return quote(str(value or "").strip(), safe="")


def _useg(value: str) -> str:
    return unquote(value or "")


@dataclass(frozen=True)
class ConversationRef:
    platform: str
    space_id: str
    channel_id: str
    thread_id: str = ""

    def key(self) -> str:
        parts = [
            _seg(self.platform.lower()),
            _seg(self.space_id),
            _seg(self.channel_id),
        ]
        if self.thread_id:
            parts.append(_seg(self.thread_id))
        return ":".join(parts)

    def to_dict(self) -> dict[str, str]:
        out = {
            "platform": self.platform.lower(),
            "space_id": str(self.space_id),
            "channel_id": str(self.channel_id),
        }
        if self.thread_id:
            out["thread_id"] = str(self.thread_id)
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ConversationRef":
        return cls(
            platform=str(data.get("platform") or "").strip().lower(),
            space_id=str(data.get("space_id") or data.get("space") or "").strip(),
            channel_id=str(data.get("channel_id") or data.get("channel") or "").strip(),
            thread_id=str(data.get("thread_id") or data.get("thread") or "").strip(),
        )

    @classmethod
    def parse(cls, key: str) -> "ConversationRef":
        parts = [_useg(p) for p in str(key or "").split(":")]
        if len(parts) not in (3, 4) or not all(parts[:3]):
            raise ValueError(f"invalid conversation key: {key!r}")
        return cls(
            platform=parts[0],
            space_id=parts[1],
            channel_id=parts[2],
            thread_id=parts[3] if len(parts) == 4 else "",
        )


def conversation_key(
    value: str | Mapping[str, Any] | ConversationRef | None = None,
    *,
    platform: str = "",
    space_id: str = "",
    channel_id: str = "",
    thread_id: str = "",
) -> str:
    """Canonical key for a room. Returns ``""`` when no room is supplied."""
    if isinstance(value, ConversationRef):
        return value.key()
    if isinstance(value, Mapping):
        ref = ConversationRef.from_dict(value)
        return ref.key() if ref.platform and ref.space_id and ref.channel_id else ""
    if isinstance(value, str) and value.strip():
        return ConversationRef.parse(value.strip()).key()
    ref = ConversationRef(
        platform=platform,
        space_id=space_id,
        channel_id=channel_id,
        thread_id=thread_id,
    )
    if ref.platform and ref.space_id and ref.channel_id:
        return ref.key()
    return ""


def conversation_dict(key: str) -> dict[str, str]:
    """Structured metadata form for a canonical key; empty key → empty dict."""
    if not key:
        return {}
    try:
        return ConversationRef.parse(key).to_dict()
    except ValueError:
        return {"key": key}
