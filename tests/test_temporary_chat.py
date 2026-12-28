from types import SimpleNamespace

import pytest

from agents_traces.identity import SessionRecord, SessionStore

temporary = pytest.importorskip("agents_workspace.temporary")


def test_a_temporary_chat_is_found_by_id_but_never_listed(tmp_path):
    ws = SimpleNamespace(id="w", personas=tmp_path / "personas", relay_state=tmp_path / "relay", default_persona="default")
    store = SessionStore(ws)
    for sid in ("ses_normal123", "ses_tmpabc12345"):
        store.put(SessionRecord.from_dict({"id": sid, "user": "u_1"}))
    assert [row.id for row in store.list()] == ["ses_normal123"]
    for persona in ("", "default"):
        assert store.get("ses_tmpabc12345", persona=persona).user == "u_1"
    temporary.close(ws, "ses_tmpabc12345")
    assert store.get("ses_tmpabc12345") is None
    assert store.get("ses_normal123") is not None
