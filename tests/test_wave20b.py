"""Wave 20B: multi-workspace standalone crash fix + turn path confinement."""
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import agents_traces.mcp_server as mcp_server
from agents_traces.store import TraceStore, get_default_traces_dir
from agents_workspace import Host

BASE_ENV = {
    k: v
    for k, v in os.environ.items()
    if not k.startswith("AGENTS_")
}


def _host(tmp: Path) -> Path:
    host = tmp / "host"
    host.mkdir()
    return host


def _env(host: Path, extra: dict | None = None) -> dict:
    env = dict(BASE_ENV)
    env["AGENTS_HOST_DIR"] = str(host)
    if extra:
        env.update(extra)
    return env


def _make_multi_workspace_host(host: Path, ids=("wa", "wb"), stale="ghost") -> None:
    """Multi-workspace host: no 'default', stale default_workspace config."""
    with patch.dict(os.environ, _env(host), clear=True):
        h = Host.from_env()
        for ws_id in ids:
            h.create(ws_id)
        agents_json = host / "agents.json"
        data = {}
        if agents_json.is_file():
            data = json.loads(agents_json.read_text(encoding="utf-8"))
        data["default_workspace"] = stale
        agents_json.write_text(json.dumps(data), encoding="utf-8")


def test_default_traces_dir_multi_workspace_no_default():
    with tempfile.TemporaryDirectory() as tmp:
        host = _host(Path(tmp))
        _make_multi_workspace_host(host)
        with patch.dict(os.environ, _env(host), clear=True):
            d = get_default_traces_dir()
            assert d.parent.name in ("wa", "wb")
            # deterministic: lexicographically first workspace
            assert d == host / "workspaces" / "wa" / "traces"
            # TraceStore() bare construction must not crash either
            store = TraceStore()
            assert store.traces_dir == d


def test_default_traces_dir_stale_default_workspace_config():
    with tempfile.TemporaryDirectory() as tmp:
        host = _host(Path(tmp))
        _make_multi_workspace_host(host, ids=("zz",), stale="does-not-exist")
        with patch.dict(os.environ, _env(host), clear=True):
            d = get_default_traces_dir()
            assert d == host / "workspaces" / "zz" / "traces"


def test_explicit_traces_dir_wins_on_multi_workspace_host():
    with tempfile.TemporaryDirectory() as tmp:
        host = _host(Path(tmp))
        _make_multi_workspace_host(host)
        custom = Path(tmp) / "custom-traces"
        env = _env(host, {"AGENTS_TRACES_DIR": str(custom)})
        with patch.dict(os.environ, env, clear=True):
            assert get_default_traces_dir() == custom.resolve()
            store = TraceStore()
            assert store.traces_dir == custom.resolve()


def test_explicit_workspace_binding_still_resolves():
    with tempfile.TemporaryDirectory() as tmp:
        host = _host(Path(tmp))
        _make_multi_workspace_host(host)
        env = _env(host, {"AGENTS_WORKSPACE": "wb"})
        with patch.dict(os.environ, env, clear=True):
            assert get_default_traces_dir() == host / "workspaces" / "wb" / "traces"


def test_mcp_store_resolves_on_multi_workspace_host():
    with tempfile.TemporaryDirectory() as tmp:
        host = _host(Path(tmp))
        _make_multi_workspace_host(host)
        with patch.dict(os.environ, _env(host), clear=True):
            store = mcp_server._store()
            assert store.traces_dir.parent.name == "wa"


def _turn_env(host: Path, ws_id: str = "wa") -> dict:
    return _env(host, {"AGENTS_WORKSPACE": ws_id, "AGENTS_PERSONA": "tester"})


def test_turn_blocks_seal_output_outside_roots():
    with tempfile.TemporaryDirectory() as tmp:
        host = _host(Path(tmp))
        _make_multi_workspace_host(host)
        outside = Path(tmp) / "escape" / "sealed.jsonl"
        with patch.dict(os.environ, _turn_env(host), clear=True):
            assert mcp_server._in_turn()
            # seed a tool call so sealing reaches the output_path check
            mcp_server.record_trace(session="s-turn", type="tool_call", tool="t")
            res = json.loads(mcp_server.trace_seal(session_id="s-turn", output_path=str(outside)))
            assert res["error"] == "path_refused"
            assert not outside.exists()


def test_turn_allows_seal_output_inside_workdir():
    with tempfile.TemporaryDirectory() as tmp:
        host = _host(Path(tmp))
        _make_multi_workspace_host(host)
        with patch.dict(os.environ, _turn_env(host), clear=True):
            mcp_server.record_trace(session="s-turn2", type="tool_call", tool="t")
            inside = host / "workspaces" / "wa" / "out" / "sealed.jsonl"
            res = json.loads(mcp_server.trace_seal(session_id="s-turn2", output_path=str(inside)))
            assert res["status"] == "sealed"
            assert inside.is_file()


def test_turn_blocks_verify_and_audit_outside_paths():
    with tempfile.TemporaryDirectory() as tmp:
        host = _host(Path(tmp))
        _make_multi_workspace_host(host)
        outside = Path(tmp) / "elsewhere.jsonl"
        outside.write_text("{}\n", encoding="utf-8")
        with patch.dict(os.environ, _turn_env(host), clear=True):
            vres = json.loads(mcp_server.trace_verify(str(outside)))
            assert vres["error"] == "path_refused"
            ares = json.loads(mcp_server.trace_audit(path=str(outside)))
            assert ares["error"] == "path_refused"


def test_turn_blocks_host_denied_paths():
    with tempfile.TemporaryDirectory() as tmp:
        host = _host(Path(tmp))
        _make_multi_workspace_host(host)
        secretish = host / "secrets" / "leak.jsonl"
        secretish.parent.mkdir(parents=True, exist_ok=True)
        secretish.write_text("{}\n", encoding="utf-8")
        with patch.dict(os.environ, _turn_env(host), clear=True):
            vres = json.loads(mcp_server.trace_verify(str(secretish)))
            assert vres["error"] == "path_refused"
            assert "denied" in vres["message"]


def test_turn_blocks_ingest():
    with tempfile.TemporaryDirectory() as tmp:
        host = _host(Path(tmp))
        _make_multi_workspace_host(host)
        with patch.dict(os.environ, _turn_env(host), clear=True):
            res = json.loads(mcp_server.ingest_traces())
            assert res["error"] == "ingest refused during turn"


def test_turn_ingest_override_allows():
    with tempfile.TemporaryDirectory() as tmp:
        host = _host(Path(tmp))
        _make_multi_workspace_host(host)
        env = _turn_env(host)
        env["AGENTS_TRACES_ALLOW_HOST_INGEST"] = "1"
        with patch.dict(os.environ, env, clear=True), \
                patch("agents_traces.ingest.ingest_all_ide_transcripts", return_value={"ingested": 0}):
            res = json.loads(mcp_server.ingest_traces())
            assert "error" not in res
            assert res == {"ingested": 0}


def test_allow_host_paths_override_disables_confinement():
    with tempfile.TemporaryDirectory() as tmp:
        host = _host(Path(tmp))
        _make_multi_workspace_host(host)
        env = _turn_env(host)
        env["AGENTS_TRACES_ALLOW_HOST_PATHS"] = "1"
        with patch.dict(os.environ, env, clear=True):
            assert not mcp_server._in_turn()
            outside = Path(tmp) / "free.jsonl"
            outside.write_text("{}\n", encoding="utf-8")
            ares = json.loads(mcp_server.trace_audit(path=str(outside)))
            assert ares.get("error") != "path_refused"


def test_no_turn_means_no_confinement():
    with tempfile.TemporaryDirectory() as tmp:
        host = _host(Path(tmp))
        _make_multi_workspace_host(host)
        with patch.dict(os.environ, _env(host), clear=True), \
                patch("agents_traces.ingest.ingest_all_ide_transcripts", return_value={"ingested": 0}):
            assert not mcp_server._in_turn()
            res = json.loads(mcp_server.ingest_traces())
            assert "error" not in res
            assert res == {"ingested": 0}


def test_workdir_lock_alone_triggers_turn():
    with tempfile.TemporaryDirectory() as tmp:
        host = _host(Path(tmp))
        _make_multi_workspace_host(host)
        env = _env(host, {"AGENTS_WORKSPACE": "wa", "AGENTS_WORKDIR_LOCK": "1"})
        with patch.dict(os.environ, env, clear=True):
            assert mcp_server._in_turn()
