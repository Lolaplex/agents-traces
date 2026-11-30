import json

from agents_traces.replication import (
    append_replicated_event,
    event_dedupe_key,
    replication_keys_path,
    replicated_event,
    syncable_event,
)
from agents_traces.store import TraceStore


def row(**overrides):
    data = {
        "ts": "2026-01-01T00:00:00Z",
        "session": "ses_room",
        "type": "chat_reaction",
        "origin_class": "first_party",
        "transport": "local",
        "sync_scope": "room",
        "event_id": "evt_1",
        "natural_key": "chatreact:add:discord:room:m1:u1:thumbsup",
        "metadata": {"action": "add"},
    }
    data.update(overrides)
    return data


def test_syncable_event_fails_closed():
    assert syncable_event(row()) is not None
    assert syncable_event(row(sync_scope="none")) is None
    assert syncable_event(row(sync_scope=None)) is None
    assert syncable_event(row(origin_class="foreign_ingest")) is None
    assert syncable_event(row(origin_class="derived")) is None
    assert syncable_event(row(event_id="", natural_key="")) is None


def test_replicated_event_preserves_lineage_and_marks_transport():
    event = replicated_event(row())
    assert event.transport == "replicated"
    assert event.origin_class == "first_party"
    assert event.sync_scope == "room"
    assert event.event_id == "evt_1"


def test_append_replicated_event_is_idempotent(tmp_path):
    store = TraceStore(traces_dir=tmp_path)
    first = append_replicated_event(row(), store)
    assert first is not None
    assert append_replicated_event(row(), store) is None

    rows = []
    for path in store.list_trace_files():
        rows.extend(json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
    assert len(rows) == 1
    assert rows[0]["transport"] == "replicated"

    index = json.loads(replication_keys_path(store).read_text(encoding="utf-8"))
    assert event_dedupe_key(first) in index["keys"]


def test_append_replicated_event_natural_key_fallback(tmp_path):
    store = TraceStore(traces_dir=tmp_path)
    first = append_replicated_event(row(event_id="", natural_key="chatreact:x"), store)
    assert first is not None
    assert append_replicated_event(row(event_id="", natural_key="chatreact:x"), store) is None
