"""
FastMCP Server for agents-trace.
Enables agents to query execution traces, diagnose tool errors, inspect token/cost metrics, and record trace events.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

try:
    # Zero-dep stdlib shim (wave-24): preferred when agents-workspace>=0.3 is present.
    from agents_workspace.mcpserve import MCPServer as FastMCP
except ImportError:  # pragma: no cover - legacy fallback
    from mcp.server.fastmcp import FastMCP

from .models import TraceEvent
from .stats import compute_model_breakdown, compute_stats
from .store import TraceStore, get_default_traces_dir
from .timeline import render_timeline

TRACES_INSTRUCTIONS = (
    "agents-traces — local append-only JSONL execution observability and session diagnostics.\n"
    "- PROACTIVE USAGE: Whenever tool calls fail repeatedly, an agent loop stalls, or the user asks "
    "what broke or happened in the current/last session, ALWAYS call `get_recent_errors`, "
    "`get_last_session_trace`, or `session_snap` / `session_grep`.\n"
    "- A `<ref digest=\"...\">` or `<stdio ... digest=\"...\">` marker is an address, not a summary. "
    "Call `read_content` with the session id and that digest (offset and limit for a window). "
    "Do not invent the omitted text.\n"
    "- Use `get_session_stats` and `get_model_stats` to inspect token consumption, costs, and tool error rates."
)

mcp = FastMCP("agents-traces", instructions=TRACES_INSTRUCTIONS)
try:
    from . import __version__
    from .updates import attach_mcp_update_notice

    attach_mcp_update_notice(mcp, "agents-traces", __version__)
except Exception:
    pass

def _store() -> TraceStore:
    """Fresh store per tool call — the workspace can change between
    invocations; a module-level instance would freeze the import-time
    env forever. Resolution is multi-workspace resilient (see
    ``get_default_traces_dir``), so this never double-crashes."""
    return TraceStore(get_default_traces_dir())


def _in_turn() -> bool:
    """Turn-context detection: harness-confined agent turn in progress."""
    import os

    if os.environ.get("AGENTS_TRACES_ALLOW_HOST_PATHS") == "1":
        return False
    return bool(os.environ.get("AGENTS_PERSONA", "").strip()) or (
        os.environ.get("AGENTS_WORKDIR_LOCK") == "1"
    )


def _within(path, root) -> bool:
    import os

    p = os.path.normcase(str(path))
    r = os.path.normcase(str(root))
    return p == r or p.startswith(r.rstrip(os.sep) + os.sep)


def _confined_path_error(path) -> Optional[str]:
    """Refuse explicit host paths outside the workspace during turns.

    ``None`` means allowed. Denied paths (host secrets, keys, control
    plane) are refused first; anything outside ``allowed_roots(ws)`` +
    ``ws.workdir`` + ``ws.traces`` is refused as an escape.
    """
    import os

    if not _in_turn():
        return None
    try:
        from agents_workspace import Workspace, allowed_roots, denied_paths

        ws = Workspace.from_env()
    except Exception:
        return "path refused during turn: workspace context unavailable"
    resolved = path.expanduser().resolve()
    for denied in denied_paths(ws):
        try:
            d = denied.expanduser().resolve()
        except OSError:
            continue
        if _within(resolved, d):
            return f"path refused during turn: inside denied host path ({denied})"
    roots = []
    try:
        roots.extend(allowed_roots(ws))
    except Exception:
        pass
    roots.extend([ws.workdir, ws.traces])
    for root in roots:
        try:
            r = root.expanduser().resolve()
        except (OSError, AttributeError):
            continue
        if _within(resolved, r):
            return None
    return "path refused during turn: outside allowed workspace roots"


@mcp.tool()
def get_last_session_trace(session_id: Optional[str] = None, limit: int = 40) -> str:
    """
    Get the execution trace and timeline of the current or most recent agent session.

    PROACTIVE USAGE: ALWAYS call this tool when diagnosing why a recent loop stalled or inspecting the timeline of recent tool calls.

    Args:
        session_id: Optional session identifier (e.g. 'ses_abc' or 'trace:ses_abc'). If not provided, inspects the latest active session.
        limit: Max number of recent events to return (default 40).
    """
    store = _store()
    clean_sid = session_id.strip() if session_id else None
    if clean_sid and clean_sid.startswith("trace:"):
        clean_sid = clean_sid[len("trace:") :].strip()
    target_sid = clean_sid or store.get_last_session_id()
    if not target_sid:
        return "No trace sessions recorded yet."

    events = store.get_events_for_session(target_sid)
    if not events:
        return f"No events found for session: {target_sid}"

    if len(events) > limit:
        events = events[-limit:]

    return render_timeline(events, session_id=target_sid)


@mcp.tool()
def get_recent_errors(limit: int = 10, session_id: Optional[str] = None) -> str:
    """
    Query recent tool failures and errors across sessions or in a specific session.

    PROACTIVE USAGE: ALWAYS call this tool immediately when tool calls fail repeatedly or when asked to diagnose recent errors.

    Args:
        limit: Number of recent errors to retrieve (default 10).
        session_id: Optional session ID filter (e.g. 'ses_abc' or 'trace:ses_abc').
    """
    store = _store()
    clean_sid = session_id.strip() if session_id else None
    if clean_sid and clean_sid.startswith("trace:"):
        clean_sid = clean_sid[len("trace:") :].strip()
    errors = store.get_recent_errors(limit=limit, session_id=clean_sid)
    if not errors:
        return "No errors recorded in recent traces. All systems green."

    results = []
    for e in errors:
        item = {
            "ts": e.ts,
            "session": e.session,
            "tool": e.tool,
            "args": e.args,
            "error": e.error,
            "stack": e.stack,
            "status": e.status,
        }
        meta = e.metadata if isinstance(e.metadata, dict) else {}
        for prefix in ("error_", "stack_", "result_", ""):
            flag = f"{prefix}truncated" if prefix else "truncated"
            if not meta.get(flag):
                continue
            item[flag] = True
            for leaf in ("chars", "digest", "sha256"):
                key = f"{prefix}{leaf}" if prefix else leaf
                if key in meta:
                    item[key] = meta[key]
        results.append(item)
    return json.dumps(results, indent=2)


@mcp.tool()
def get_session_stats(days: int = 1) -> str:
    """
    Get aggregated usage statistics (tokens, costs, tool success/error rate, top tools) for recent days.
    
    Args:
        days: Number of days to aggregate (default 1 = today).
    """
    store = _store()
    files = store.list_trace_files(days=days)
    events = store.iter_events(files=files)
    stats = compute_stats(events)
    return json.dumps(stats, indent=2)


@mcp.tool()
def get_model_stats(model: Optional[str] = None, days: int = 7) -> str:
    """
    Get empirical performance metrics, tool failure rates, and detected operational traps broken down by model.
    Enables self-diagnosis and empirical adaptation per model family.
    
    Args:
        model: Optional filter for a specific model (e.g. 'gemini-3.7-flash', 'claude-3.7-sonnet'). If omitted, breaks down all active models.
        days: Number of recent days of trace logs to analyze (default 7).
    """
    store = _store()
    files = store.list_trace_files(days=days)
    events = store.iter_events(files=files)
    breakdown = compute_model_breakdown(events)
    
    if model:
        q = model.strip().lower()
        matched = {m: info for m, info in breakdown.get("models", {}).items() if q in m.lower()}
        return json.dumps({"query": model, "matches": matched}, indent=2)
        
    return json.dumps(breakdown, indent=2)


@mcp.tool()
def record_trace(
    session: str,
    type: str,
    tool: Optional[str] = None,
    args: Optional[Dict[str, Any]] = None,
    status: Optional[str] = None,
    error: Optional[str] = None,
    duration_ms: Optional[float] = None,
    model: Optional[str] = None,
    tokens_in: Optional[int] = None,
    tokens_out: Optional[int] = None,
    cost_usd: Optional[float] = None,
    file: Optional[str] = None,
    lines_added: Optional[int] = None,
    lines_removed: Optional[int] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> str:
    """
    Record an observability trace event into the local daily append-only JSONL log.
    
    Args:
        session: Session identifier (e.g. 's-1234')
        type: Event type ('tool_call', 'llm_call', 'file_edit', 'error', 'session_start', 'session_end', 'custom')
        tool: Name of the executed tool (for tool_call / error)
        args: Tool arguments
        status: 'ok' or 'error'
        error: Error message if failed
        duration_ms: Execution duration in milliseconds
        model: LLM model name
        tokens_in: Input tokens consumed
        tokens_out: Output tokens generated
        cost_usd: Estimated cost in USD
        file: Modified file path
        lines_added: Lines added
        lines_removed: Lines removed
        metadata: Arbitrary additional data
    """
    event = TraceEvent(
        session=session,
        type=type,
        tool=tool,
        args=args,
        status=status,
        error=error,
        duration_ms=duration_ms,
        model=model,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_usd=cost_usd,
        file=file,
        lines_added=lines_added,
        lines_removed=lines_removed,
        metadata=metadata,
    )
    _store().append(event)
    return json.dumps({"status": "recorded", "ts": event.ts, "session": session})


@mcp.tool()
def ingest_traces() -> str:
    """
    Auto-ingest recent IDE transcripts from Antigravity, Claude, Cursor, and Roo-Cline into local daily traces.
    """
    import os

    if _in_turn() and os.environ.get("AGENTS_TRACES_ALLOW_HOST_INGEST") != "1":
        return json.dumps(
            {
                "error": "ingest refused during turn",
                "message": "ingest_traces pulls host-wide IDE transcripts and is "
                "confined outside agent turns; set AGENTS_TRACES_ALLOW_HOST_INGEST=1 "
                "to override.",
            }
        )
    from .ingest import ingest_all_ide_transcripts
    res = ingest_all_ide_transcripts(store=_store())
    return json.dumps(res, indent=2)


@mcp.tool()
def session_snap(limit: int = 20) -> str:
    """Recent user messages from the traces store (live MCP + ingested vendor chats)."""
    from .session_view import session_snap as view_snap
    return view_snap(limit=limit, store=_store())


@mcp.tool()
def session_grep(pattern: str, since: str = "", until: str = "") -> str:
    """Search ingested and live session messages in traces (not markdown memory).

    ``since`` and ``until`` are ISO timestamps or ``YYYY-MM-DD`` (that whole UTC day).
    """
    from .session_view import session_grep as view_grep
    return view_grep(pattern=pattern, since=since, until=until, store=_store())


@mcp.tool()
def read_content(session_id: str, digest: str, offset: int = 0, limit: int = -1) -> str:
    """Fetch retained message or tool text by session and digest.

    Verifies SHA-256 of the stored bytes against ``digest`` (64 hex characters,
    or the 12-character prefix from ``<ref digest="...">``). ``offset`` is a
    character index into the full text. ``limit`` < 0 reads through the end;
    ``limit`` >= 0 returns at most that many characters. The JSON includes
    ``total_chars`` and ``truncated`` so a window is not mistaken for the body.

    Args:
        session_id: Session id (``trace:`` prefix optional).
        digest: Content digest from a ref, record, or SHA-256 of the full text.
        offset: Character offset into the full text (default 0).
        limit: Maximum characters to return. Negative means through the end.
    """
    from .content import ContentError, read_content as read_body

    try:
        piece = read_body(
            session_id,
            digest,
            offset=offset,
            limit=None if limit < 0 else limit,
            store=_store(),
        )
    except ContentError as exc:
        return json.dumps(
            {
                "error": exc.code,
                "message": str(exc),
                "session": session_id,
                "digest": digest,
            }
        )
    except ValueError as exc:
        return json.dumps({"error": "bad_request", "message": str(exc)})
    return json.dumps(piece.to_dict(), ensure_ascii=False)


@mcp.tool()
def export_session(
    session_id: str = "",
    format: str = "markdown",
    include_tools: bool = True,
    include_frames: bool = True,
) -> str:
    """Export one session's chat from traces as Markdown or JSON.

    ``format`` is ``markdown`` (or ``md``) or ``json``. Omit ``session_id``
    for the latest session. A ``trace:`` prefix is stripped. Tool calls and
    compaction frames are included unless the matching flag is false.
    Message and tool bodies are the retained text.
    """
    from .export import ExportError, export_session as export_session_text

    sid = session_id.strip() if session_id else ""
    store = _store()
    if not sid:
        sid = store.get_last_session_id() or ""
    if not sid:
        return json.dumps({"error": "not_found", "message": "no sessions found"})
    try:
        return export_session_text(
            sid,
            store=store,
            fmt=format,
            include_tools=include_tools,
            include_frames=include_frames,
        )
    except ExportError as exc:
        return json.dumps({"error": exc.code, "message": str(exc), "session": sid})


@mcp.tool()
def session_tail(session_id: str = "", limit: int = 10) -> str:
    """Tail recent session messages from traces for one session id or the latest lines."""
    from .session_view import session_tail as view_tail
    return view_tail(session_id=session_id, limit=limit, store=_store())


@mcp.tool()
def session_compact(session_id: str, keep_last: int = 6, content: str = "") -> str:
    """Append a compaction frame covering a session's older events.

    The frame replays ``content`` (or a deterministic skeleton) in place of
    the covered span during assemble; the raw events stay in the store.
    Pass ``content`` to write an LLM-authored summary frame.
    """
    from .frames import compact_session

    frame = compact_session(
        session_id,
        store=_store(),
        keep_last=keep_last,
        content=content,
        source="mcp" if content else "deterministic",
    )
    if frame is None:
        return f"nothing to compact for {session_id}"
    md = frame.metadata or {}
    rng = md.get("summarized_from") or {}
    return (
        f"compacted {rng.get('count')} events "
        f"({rng.get('first_ts')}→{rng.get('last_ts')})"
    )


@mcp.tool()
def trace_seal(session_id: Optional[str] = None, output_path: Optional[str] = None) -> str:
    """
    Cryptographically seal tool invocations of a session into a SHA-256 hash chain.
    Produces a tamper-evident record where modifying any prior call breaks all subsequent digests.

    Args:
        session_id: Optional session identifier (defaults to most recent session).
        output_path: Optional file path to save the sealed JSONL chain.
    """
    from pathlib import Path
    from .audit import GENESIS, events_to_records, links_to_jsonl, seal_records

    store = _store()
    clean_sid = session_id.strip() if session_id else None
    if clean_sid and clean_sid.startswith("trace:"):
        clean_sid = clean_sid[len("trace:") :].strip()
    target_sid = clean_sid or store.get_last_session_id()
    if not target_sid:
        return json.dumps({"error": "No sessions found in traces."})

    events = store.get_events_for_session(target_sid)
    records = events_to_records(events)
    if not records:
        return json.dumps({"error": f"No tool calls found for session '{target_sid}'."})

    links = seal_records(records)
    head_digest = links[-1].digest if links else GENESIS

    res: Dict[str, Any] = {
        "status": "sealed",
        "session": target_sid,
        "total_links": len(links),
        "head_digest": head_digest,
    }

    if output_path:
        p = Path(output_path).expanduser().resolve()
        refused = _confined_path_error(p)
        if refused:
            return json.dumps({"error": "path_refused", "message": refused, "session": target_sid})
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(links_to_jsonl(links), encoding="utf-8")
        res["output_path"] = str(p)

    return json.dumps(res, indent=2)


@mcp.tool()
def trace_verify(path: str) -> str:
    """
    Cryptographically verify the integrity of a sealed SHA-256 hash chain JSONL file.
    Detects any tampering, modification, insertion, deletion, or corrupted previous digest.

    Args:
        path: Path to the sealed JSONL file to verify.
    """
    from pathlib import Path
    from .audit import load_sealed_jsonl, verify_chain

    p = Path(path).expanduser().resolve()
    refused = _confined_path_error(p)
    if refused:
        return json.dumps({"ok": False, "error": "path_refused", "message": refused})
    if not p.is_file():
        return json.dumps({"ok": False, "error": f"File not found: {path}"})

    links = load_sealed_jsonl(p)
    res = verify_chain(links)
    return json.dumps(res.to_dict(), indent=2)


@mcp.tool()
def trace_audit(
    session_id: Optional[str] = None,
    path: Optional[str] = None,
    allowed_tools: Optional[List[str]] = None,
) -> str:
    """
    Audit an agent session or JSONL transcript for reproducibility and integrity issues.
    Detects:
    1. Non-determinism: identical call returning different responses (and divergence point).
    2. Redundant calls: repeated identical call with no intervening state changes.
    3. Permission overreach: calls outside declared allowed tools.

    Args:
        session_id: Optional session identifier to audit (defaults to most recent session).
        path: Optional path to an external JSONL transcript or sealed log.
        allowed_tools: Optional list of permitted tool names to enforce permission boundaries.
    """
    from pathlib import Path
    from .audit import audit_replay, events_to_records, parse_transcript_text

    records = []
    target_session = None

    if path:
        p = Path(path).expanduser().resolve()
        refused = _confined_path_error(p)
        if refused:
            return json.dumps({"error": "path_refused", "message": refused})
        if not p.is_file():
            return json.dumps({"error": f"File not found: {path}"})
        records = parse_transcript_text(p.read_text(encoding="utf-8", errors="replace"))
        target_session = p.name
    else:
        store = _store()
        clean_sid = session_id.strip() if session_id else None
        if clean_sid and clean_sid.startswith("trace:"):
            clean_sid = clean_sid[len("trace:") :].strip()
        target_sid = clean_sid or store.get_last_session_id()
        if not target_sid:
            return json.dumps({"error": "No sessions found in traces."})
        target_session = target_sid
        events = store.get_events_for_session(target_sid)
        records = events_to_records(events)

    if not records:
        return json.dumps({
            "session": target_session,
            "call_count": 0,
            "message": "No tool calls found to audit.",
            "findings": [],
        })

    res = audit_replay(records, allowed_tools=allowed_tools, session=target_session)
    return json.dumps(res.to_dict(), indent=2)
