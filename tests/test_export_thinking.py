"""Thinking/interrupted/error metadata on exported message turns."""

from pathlib import Path

from agents_traces.chat_events import record_chat_message
from agents_traces.export import render_markdown, session_chat
from agents_traces.store import TraceStore


def _seed(session: str, store: TraceStore, **extra) -> None:
    record_chat_message(
        session, "assistant", "final answer", store=store, metadata_extra=extra or None
    )


def test_thinking_string_in_chat(tmp_path: Path):
    store = TraceStore(tmp_path)
    _seed("ses_t1", store, thinking="Step 1\nStep 2")
    chat = session_chat("ses_t1", store=store)
    turn = chat["turns"][0]
    assert turn["thinking"] == "Step 1\nStep 2"


def test_thinking_list_joined(tmp_path: Path):
    store = TraceStore(tmp_path)
    _seed("ses_t2", store, thinking=["one", "", "two", 42])
    chat = session_chat("ses_t2", store=store)
    assert chat["turns"][0]["thinking"] == "one\n\ntwo"


def test_interrupted_and_error_in_chat(tmp_path: Path):
    store = TraceStore(tmp_path)
    _seed("ses_t3", store, interrupted=True, error="boom")
    chat = session_chat("ses_t3", store=store)
    turn = chat["turns"][0]
    assert turn["interrupted"] is True
    assert turn["error"] == "boom"


def test_markdown_details_block(tmp_path: Path):
    store = TraceStore(tmp_path)
    _seed("ses_t4", store, thinking="Step 1\nStep 2")
    chat = session_chat("ses_t4", store=store)
    md = render_markdown(chat)
    assert "<details>" in md
    assert "<summary>Thinking</summary>" in md
    assert md.index("Step 1\nStep 2") < md.index("final answer")


def test_no_thinking_no_details(tmp_path: Path):
    store = TraceStore(tmp_path)
    _seed("ses_t5", store)
    chat = session_chat("ses_t5", store=store)
    turn = chat["turns"][0]
    assert "thinking" not in turn
    assert "interrupted" not in turn
    assert "error" not in turn
    md = render_markdown(chat)
    assert "<details>" not in md


def test_blank_thinking_omitted(tmp_path: Path):
    store = TraceStore(tmp_path)
    _seed("ses_t6", store, thinking="   ")
    chat = session_chat("ses_t6", store=store)
    assert "thinking" not in chat["turns"][0]
