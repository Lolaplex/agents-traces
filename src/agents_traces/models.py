from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

_last_ts = ""
_ULID_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
ORIGIN_CLASSES = frozenset({"first_party", "foreign_ingest", "derived"})
TRANSPORTS = frozenset({"local", "replicated"})
SYNC_SCOPES = frozenset({"none", "workspace", "room"})


def now_utc_iso() -> str:
    """Return current UTC timestamp in ISO 8601 format.

    Monotonic within the process: same-millisecond appends get bumped +1ms so
    event ts stays a unique ordering key (frame provenance is a ts range).
    """
    global _last_ts
    ts = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    if ts <= _last_ts:
        base = datetime.fromisoformat(_last_ts.replace("Z", "+00:00"))
        ts = (base + timedelta(milliseconds=1)).isoformat().replace("+00:00", "Z")
    _last_ts = ts
    return ts


def mint_ulid() -> str:
    """26-char Crockford base32 ULID: 48-bit ms time + 80-bit randomness."""
    t_ms = int(time.time() * 1000)
    rand = int.from_bytes(os.urandom(10), "big")
    value = (t_ms << 80) | rand
    chars = []
    for _ in range(26):
        chars.append(_ULID_ALPHABET[value & 31])
        value >>= 5
    return "".join(reversed(chars))


def mint_event_id() -> str:
    """Stable unique id for one trace event (not a dedupe key)."""
    return "evt_" + mint_ulid()


def infer_origin_class(origin: str | None) -> str:
    """Map legacy transport-shaped origin onto the epistemic event class."""
    if origin == "ingested":
        return "foreign_ingest"
    if origin == "store":
        return "derived"
    return "first_party"


def normalize_epistemic_fields(event: "TraceEvent") -> "TraceEvent":
    """Populate optional provenance fields for newly typed event families.

    Missing values are interpreted fail-closed by readers: local transport,
    first-party live lineage, and sync_scope ``none``. This helper makes those
    values explicit for chat/social events without rewriting historical rows.
    """
    if not event.event_id:
        event.event_id = mint_event_id()
    if not event.origin_class:
        event.origin_class = infer_origin_class(event.origin)
    if not event.transport:
        event.transport = "local"
    if not event.sync_scope:
        event.sync_scope = "none"
    if event.origin_class not in ORIGIN_CLASSES:
        raise ValueError(f"invalid origin_class: {event.origin_class!r}")
    if event.transport not in TRANSPORTS:
        raise ValueError(f"invalid transport: {event.transport!r}")
    if event.sync_scope not in SYNC_SCOPES:
        raise ValueError(f"invalid sync_scope: {event.sync_scope!r}")
    return event


@dataclass
class TraceEvent:
    ts: str = field(default_factory=now_utc_iso)
    session: str = "default"
    type: str = "custom"  # tool_call, llm_call, file_edit, error, session_start, session_end, message, custom
    origin: Optional[str] = None  # live | ingested — provenance of the event

    # Tool call fields
    tool: Optional[str] = None
    args: Optional[Dict[str, Any]] = None
    result: Optional[Any] = None
    duration_ms: Optional[float] = None
    status: Optional[str] = None  # ok, error

    # Error fields
    error: Optional[str] = None
    stack: Optional[str] = None

    # LLM fields
    model: Optional[str] = None
    tokens_in: Optional[int] = None
    tokens_out: Optional[int] = None
    cost_usd: Optional[float] = None

    # File edit fields
    file: Optional[str] = None
    lines_added: Optional[int] = None
    lines_removed: Optional[int] = None

    # First-party epistemic/provenance fields (optional for compatibility).
    # Absence means the fail-closed legacy interpretation: first-party live
    # lineage, local transport, and no replication scope.
    origin_class: Optional[str] = None  # first_party | foreign_ingest | derived
    producer: Optional[str] = None
    transport: Optional[str] = None  # local | replicated
    event_id: Optional[str] = None
    natural_key: Optional[str] = None
    sync_scope: Optional[str] = None  # none | workspace | room

    # Arbitrary metadata
    metadata: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dict, omitting None fields for compact JSONL."""
        data = asdict(self)
        return {k: v for k, v in data.items() if v is not None}

    def to_json(self) -> str:
        """Serialize to a single JSON line without newlines."""
        return json.dumps(self.to_dict(), ensure_ascii=False)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> TraceEvent:
        known_fields = {
            "ts",
            "session",
            "type",
            "origin",
            "tool",
            "args",
            "result",
            "duration_ms",
            "status",
            "error",
            "stack",
            "model",
            "tokens_in",
            "tokens_out",
            "cost_usd",
            "file",
            "lines_added",
            "lines_removed",
            "origin_class",
            "producer",
            "transport",
            "event_id",
            "natural_key",
            "sync_scope",
            "metadata",
        }
        kwargs: Dict[str, Any] = {}
        extra: Dict[str, Any] = {}

        for k, v in data.items():
            if k in known_fields:
                kwargs[k] = v
            else:
                extra[k] = v

        if extra:
            existing_meta = kwargs.get("metadata") or {}
            existing_meta.update(extra)
            kwargs["metadata"] = existing_meta

        return cls(**kwargs)

    @classmethod
    def from_json(cls, line: str) -> Optional[TraceEvent]:
        line = line.strip()
        if not line:
            return None
        try:
            data = json.loads(line)
            if isinstance(data, dict):
                return cls.from_dict(data)
        except Exception:
            return None
        return None
