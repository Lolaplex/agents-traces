"""Parent-harness trace deduplication for automatic MCP interception."""
from types import SimpleNamespace

import pytest

import agents_traces.interceptor as interceptor
from agents_traces.models import TraceEvent
from agents_traces.store import TraceStore


@pytest.fixture(autouse=True)
def interceptor_isolation(monkeypatch):
    monkeypatch.delenv("AGENTS_TRACES_PARENT_TRACED", raising=False)
    interceptor._stores.clear()
    interceptor._process_sessions.clear()
    yield
    interceptor._stores.clear()
    interceptor._process_sessions.clear()


def _mcp_with_tool(fn):
    tool = SimpleNamespace(fn=fn)
    mcp = SimpleNamespace(
        _tool_manager=SimpleNamespace(_tools={"echo": tool})
    )
    return mcp, tool


@pytest.mark.parametrize("value", ["1", "true", "yes", "on", "TRUE"])
def test_parent_traced_suppresses_interceptor_writes(monkeypatch, tmp_path, value):
    monkeypatch.setenv("AGENTS_TRACES_DIR", str(tmp_path))
    monkeypatch.setenv("AGENTS_TRACES_PARENT_TRACED", value)

    assert not interceptor.is_tracing_enabled()
    interceptor.append_trace(type="tool_call", tool="nested.call", session="ses_parent")
    assert list(tmp_path.glob("*.jsonl")) == []

    def echo():
        return "ok"

    mcp, tool = _mcp_with_tool(echo)
    interceptor.auto_trace_mcp(mcp)
    assert tool.fn is echo


@pytest.mark.parametrize("value", [None, "0"])
def test_parent_traced_unset_or_zero_allows_tracing(monkeypatch, tmp_path, value):
    monkeypatch.setenv("AGENTS_TRACES_DIR", str(tmp_path))
    if value is None:
        monkeypatch.delenv("AGENTS_TRACES_PARENT_TRACED", raising=False)
    else:
        monkeypatch.setenv("AGENTS_TRACES_PARENT_TRACED", value)

    assert interceptor.is_tracing_enabled()
    interceptor.append_trace(type="tool_call", tool="direct.call", session="ses_live")
    assert any(e.tool == "direct.call" for e in TraceStore(tmp_path).iter_events())

    def echo():
        return "ok"

    mcp, tool = _mcp_with_tool(echo)
    interceptor.auto_trace_mcp(mcp)
    assert tool.fn is not echo
    assert tool.fn() == "ok"
    assert any(e.tool == "echo" for e in TraceStore(tmp_path).iter_events())


def test_manual_trace_store_append_is_unaffected(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTS_TRACES_DIR", str(tmp_path))
    monkeypatch.setenv("AGENTS_TRACES_PARENT_TRACED", "1")

    store = TraceStore(tmp_path)
    store.append(TraceEvent(session="ses_manual", type="tool_call", tool="manual.append"))

    assert any(e.tool == "manual.append" for e in store.iter_events())
