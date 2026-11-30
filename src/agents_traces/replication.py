"""Fail-closed replication boundary for first-party trace events.

The canonical event log stays local. This module decides which rows may
cross a replication wire, restores replicated rows without changing their
epistemic lineage, and keeps a small durable dedupe index so a crash between
ingest and transport acknowledgement cannot multiply facts.
"""

from __future__ import annotations

import json
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Mapping

from .models import TraceEvent, normalize_epistemic_fields
from .store import TraceStore

_LOCK = threading.Lock()
_LOCK_STALE_SEC = 30.0
_DEFAULT_KEY_CAP = 10_000
SYNCABLE_SCOPES = ("workspace", "room")


def replication_keys_path(store: TraceStore) -> Path:
    return store.traces_dir / ".replication_keys.json"


def syncable_event(event: Mapping[str, Any] | TraceEvent | None) -> dict[str, Any] | None:
    """Return the wire-safe row for a first-party syncable event, else None.

    `sync_scope="none"` is the default and never crosses the wire. Foreign
    ingests and derived projections never masquerade as first-party facts.
    """
    if event is None:
        return None
    row = event.to_dict() if isinstance(event, TraceEvent) else dict(event)
    if not isinstance(row, dict):
        return None
    if row.get("origin_class") != "first_party":
        return None
    if row.get("sync_scope") not in SYNCABLE_SCOPES:
        return None
    if not str(row.get("event_id") or "").strip() and not str(row.get("natural_key") or "").strip():
        return None
    return row


def replicated_event(row: Mapping[str, Any]) -> TraceEvent:
    """Validate and normalize one inbound replicated row."""
    data = dict(row or {})
    session = str(data.get("session") or "").strip()
    event_type = str(data.get("type") or "").strip()
    ts = str(data.get("ts") or "").strip()
    if not session or not event_type or not ts:
        raise ValueError("replicated trace event requires ts/session/type")
    if data.get("origin_class") != "first_party":
        raise ValueError("replicated trace events must remain first_party")
    if data.get("sync_scope") not in SYNCABLE_SCOPES:
        raise ValueError(f"replicated sync_scope must be one of {SYNCABLE_SCOPES}")
    if not str(data.get("event_id") or "").strip() and not str(data.get("natural_key") or "").strip():
        raise ValueError("replicated trace event requires event_id or natural_key")
    data["transport"] = "replicated"
    data["origin_class"] = "first_party"
    event = TraceEvent.from_dict(data)
    return normalize_epistemic_fields(event)


def event_dedupe_key(event: Mapping[str, Any] | TraceEvent) -> str:
    row = event.to_dict() if isinstance(event, TraceEvent) else dict(event or {})
    event_id = str(row.get("event_id") or "").strip()
    if event_id:
        return f"event:{event_id}"
    natural_key = str(row.get("natural_key") or "").strip()
    return f"natural:{natural_key}" if natural_key else ""


@contextmanager
def _file_lock(path: Path) -> Iterator[None]:
    lock_path = path.with_suffix(path.suffix + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    acquired = False
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            acquired = True
            break
        except FileExistsError:
            try:
                if time.time() - lock_path.stat().st_mtime > _LOCK_STALE_SEC:
                    lock_path.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            time.sleep(0.01)
    if not acquired:
        raise TimeoutError(f"timed out waiting for {lock_path}")
    try:
        yield
    finally:
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass


def _load_keys(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = None
    if not isinstance(data, dict):
        return {"version": 1, "keys": {}}
    keys = data.get("keys")
    if not isinstance(keys, dict):
        keys = {}
        data["keys"] = keys
    data.setdefault("version", 1)
    return data


def _prune_keys(keys: dict[str, Any], cap: int) -> None:
    if len(keys) <= cap:
        return

    def created(item: tuple[str, Any]) -> float:
        row = item[1]
        try:
            return float((row or {}).get("created_at") or 0)
        except (TypeError, ValueError):
            return 0.0

    keep = {key for key, _row in sorted(keys.items(), key=created)[-cap:]}
    for key in list(keys):
        if key not in keep:
            keys.pop(key, None)


def _write_keys(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def claim_event_key(store: TraceStore, key: str, *, cap: int = _DEFAULT_KEY_CAP) -> bool:
    """Atomically reserve one replication identity. False means already seen."""
    clean = str(key or "").strip()
    if not clean:
        return False
    path = replication_keys_path(store)
    now = time.time()
    with _LOCK:
        with _file_lock(path):
            data = _load_keys(path)
            keys = data["keys"]
            if clean in keys:
                return False
            keys[clean] = {"created_at": now}
            _prune_keys(keys, max(1, int(cap)))
            _write_keys(path, data)
    return True


def release_event_key(store: TraceStore, key: str) -> None:
    clean = str(key or "").strip()
    if not clean:
        return
    path = replication_keys_path(store)
    with _LOCK:
        with _file_lock(path):
            data = _load_keys(path)
            if clean in data["keys"]:
                data["keys"].pop(clean, None)
                _write_keys(path, data)


def append_replicated_event(
    row: Mapping[str, Any],
    store: TraceStore | None = None,
    *,
    key_cap: int = _DEFAULT_KEY_CAP,
) -> TraceEvent | None:
    """Append one replicated row idempotently. None means already present."""
    target = store or TraceStore()
    key = event_dedupe_key(row)
    event = replicated_event(row)
    if not key or not claim_event_key(target, key, cap=key_cap):
        return None
    try:
        target.append(event)
    except Exception:
        release_event_key(target, key)
        raise
    return event
