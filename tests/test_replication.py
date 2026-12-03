import json

from agents_traces.replication import (
    append_replicated_event,
    append_replicated_events,
    claim_event_keys_batch,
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


def test_syncable_event_rejects_replicated_transport():
    assert syncable_event(row(transport="replicated")) is None


def test_syncable_event_requires_ts_session_type_envelope():
    for field in ("ts", "session", "type"):
        missing = row()
        missing.pop(field)
        assert syncable_event(missing) is None
        assert syncable_event(row(**{field: ""})) is None
        assert syncable_event(row(**{field: "   "})) is None
        assert syncable_event(row(**{field: 123})) is None


def test_syncable_event_scrubs_host_paths_recursively_without_mutating(monkeypatch):
    monkeypatch.setenv("AGENTS_TRACE_REDACT", "0")
    payload = row(
        metadata={
            "content": r"open C:\Users\felix\secret.txt",
            "nested": {
                "paths": [
                    "/Users/felix/macos.txt",
                    "/home/felix/linux.txt",
                    r"c:/Users/felix/windows-forward.txt",
                    r"C:\Users\Felix Kempf\spaced.txt",
                    "/home/linux user/spaced.txt",
                ]
            },
            r"C:\Users\felix\metadata-key": "path-key",
            "count": 3,
        }
    )
    before = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    safe = syncable_event(payload)
    assert safe is not None
    wire = json.dumps(safe, ensure_ascii=False, sort_keys=True)
    lowered_wire = wire.lower()
    assert "felix" not in lowered_wire
    assert "kempf" not in lowered_wire
    assert "linux user" not in lowered_wire
    assert "C:\\Users" not in wire
    assert "c:/Users" not in wire
    assert "/Users/" not in wire
    assert "/home/" not in wire
    assert "~" in wire
    assert safe["metadata"]["count"] == 3
    assert json.dumps(payload, ensure_ascii=False, sort_keys=True) == before


def test_claim_event_keys_batch_writes_once_and_dedupes_across_calls(tmp_path, monkeypatch):
    import agents_traces.replication as replication

    store = TraceStore(traces_dir=tmp_path)
    real_write = replication._write_keys
    writes = 0

    def counting_write(path, data):
        nonlocal writes
        writes += 1
        real_write(path, data)

    monkeypatch.setattr(replication, "_write_keys", counting_write)
    first = claim_event_keys_batch(store, ["event:a", "event:b", "event:a", "", None])
    assert writes == 1
    assert first == {"event:a": True, "event:b": True}

    second = claim_event_keys_batch(store, ["event:a", "event:c"])
    assert writes == 2
    assert second == {"event:a": False, "event:c": True}

    index = json.loads(replication_keys_path(store).read_text(encoding="utf-8"))
    assert set(index["keys"]) == {"event:a", "event:b", "event:c"}
    assert not (tmp_path / ".replication_keys.json.tmp").exists()


def test_append_replicated_events_batch_is_idempotent_and_writes_keys_once(tmp_path, monkeypatch):
    import agents_traces.replication as replication

    store = TraceStore(traces_dir=tmp_path)
    rows = [
        row(event_id="evt_batch_1", natural_key="chatreact:batch1"),
        row(event_id="evt_batch_2", natural_key="chatreact:batch2"),
        row(event_id="evt_batch_1", natural_key="chatreact:batch1"),
    ]
    real_write = replication._write_keys
    writes = 0

    def counting_write(path, data):
        nonlocal writes
        writes += 1
        real_write(path, data)

    monkeypatch.setattr(replication, "_write_keys", counting_write)
    appended = append_replicated_events(rows, store)
    assert len(appended) == 2
    assert writes == 1
    assert append_replicated_events(rows, store) == []

    stored_rows = []
    for path in store.list_trace_files():
        stored_rows.extend(
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )
    assert len(stored_rows) == 2
    assert {item["event_id"] for item in stored_rows} == {"evt_batch_1", "evt_batch_2"}
    assert all(item["transport"] == "replicated" for item in stored_rows)


def test_trace_store_append_replicated_events_uses_batch_api(tmp_path, monkeypatch):
    import agents_traces.replication as replication

    store = TraceStore(traces_dir=tmp_path)
    rows = [row(event_id="evt_store_batch"), row(event_id="evt_store_batch")]
    real_write = replication._write_keys
    writes = 0

    def counting_write(path, data):
        nonlocal writes
        writes += 1
        real_write(path, data)

    monkeypatch.setattr(replication, "_write_keys", counting_write)
    appended = store.append_replicated_events(rows)
    assert len(appended) == 1
    assert writes == 1
