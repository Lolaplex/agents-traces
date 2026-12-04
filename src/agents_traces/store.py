from __future__ import annotations

import gzip
import json
import os
import shutil
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Generator, Iterable, List, Optional, Sequence, Set

try:
    from agents_workspace import Host, Workspace
except ImportError:
    Host = None  # type: ignore[assignment]
    Workspace = None  # type: ignore[assignment]

from .models import TraceEvent, normalize_epistemic_fields
from .redact import Redactor, default_redactor


def get_default_traces_dir() -> Path:
    """Workspace traces dir (<ws>/traces, AGENTS_TRACES_DIR overrides).

    Multi-workspace resilient: without an explicit workspace binding
    (``AGENTS_WORKSPACE`` / ``AGENTS_WORKSPACE_ROOT``), the host entry
    workspace is resolved deterministically instead of crashing when no
    ``default`` workspace exists or ``default_workspace`` is stale.
    """
    raw = os.environ.get("AGENTS_TRACES_DIR", "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    if Workspace is not None and Host is not None:
        explicit = os.environ.get("AGENTS_WORKSPACE", "").strip() or os.environ.get(
            "AGENTS_WORKSPACE_ROOT", ""
        ).strip()
        if explicit:
            # Fail-closed: an explicit binding must resolve or raise.
            return Workspace.from_env().traces
        host = Host.from_env()
        if Workspace._is_legacy_root(host.dir):
            return host.dir / "traces"
        return host.resolve_entry_workspace().traces
    host_env = os.environ.get("AGENTS_HOST_DIR", "").strip()
    base = Path(host_env).expanduser() if host_env else Path.home() / ".agents"
    return base / "traces"


class TraceStore:
    def __init__(
        self,
        traces_dir: Optional[Path | str] = None,
        *,
        redact: Optional[bool] = None,
        extra_patterns: Optional[Sequence[str]] = None,
        redactor: Optional[Redactor] = None,
    ):
        if traces_dir is not None:
            self.traces_dir = Path(traces_dir).expanduser().resolve()
        else:
            self.traces_dir = get_default_traces_dir()
        self.traces_dir.mkdir(parents=True, exist_ok=True)
        if redactor is not None:
            self.redactor = redactor
        elif redact is None and not extra_patterns:
            self.redactor = default_redactor()
        else:
            self.redactor = Redactor(
                extra_patterns=extra_patterns,
                enabled=redact,
                use_env=redact is not False,
            )

    def get_date_file_path(self, target_date: Optional[date] = None) -> Path:
        """Return the .jsonl file path for a given date (defaults to UTC today)."""
        d = target_date or datetime.now(timezone.utc).date()
        return self.traces_dir / f"{d.strftime('%Y-%m-%d')}.jsonl"

    def append(self, event: TraceEvent) -> None:
        """Append one event to the daily file.

        Secrets are redacted before the line and any content blob are written.
        Strings over the inline cap then spill to content-addressed artifacts.
        Short events take the same single append.
        """
        from .content import spill_overflow

        normalize_epistemic_fields(event)
        self.redactor.redact_event(event)
        spill_overflow(self.traces_dir, event)
        # Extract target date from event timestamp if possible, fallback to today
        target_date: Optional[date] = None
        if event.ts:
            try:
                dt = datetime.fromisoformat(event.ts.replace("Z", "+00:00"))
                target_date = dt.date()
            except Exception:
                pass

        file_path = self.get_date_file_path(target_date)
        line = event.to_json() + "\n"
        with open(file_path, "a", encoding="utf-8") as f:
            f.write(line)

    def append_replicated_events(self, rows: Iterable[dict], *, key_cap: int = 10_000):
        """Append inbound replicated rows through the batch dedupe boundary."""
        from .replication import append_replicated_events

        return append_replicated_events(rows, self, key_cap=key_cap)

    def list_trace_files(
        self,
        days: Optional[int] = None,
        start: Optional[str] = None,
        end: Optional[str] = None,
    ) -> List[Path]:
        """Return sorted jsonl trace files (newest first).

        ``days`` keeps files whose date stem is within the last N UTC days.
        ``start`` and ``end`` are inclusive ``YYYY-MM-DD`` bounds on that stem.
        """
        if not self.traces_dir.exists():
            return []
        
        files = sorted(
            [p for p in self.traces_dir.glob("*.jsonl") if p.is_file()],
            key=lambda p: p.name,
            reverse=True
        )
        if days is not None and days > 0:
            cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
            files = [p for p in files if p.stem >= cutoff]
        if start:
            start_day = start[:10]
            files = [p for p in files if p.stem >= start_day]
        if end:
            end_day = end[:10]
            files = [p for p in files if p.stem <= end_day]
        return files

    def iter_events(
        self,
        files: Optional[Iterable[Path]] = None,
        session_id: Optional[str] = None,
        event_type: Optional[str] = None,
        status: Optional[str] = None,
        only_errors: bool = False,
    ) -> Generator[TraceEvent, None, None]:
        """Stream events generator with zero memory overhead."""
        import json as _json

        target_files = list(files) if files is not None else self.list_trace_files()

        def _needles(val: Optional[str]) -> tuple[str, ...]:
            if not val:
                return ()
            a = _json.dumps(val)
            b = _json.dumps(val, ensure_ascii=False)
            return (a,) if a == b else (a, b)

        sid_needles = tuple(n.encode("utf-8") for n in _needles(session_id))
        type_needles = tuple(n.encode("utf-8") for n in _needles(event_type))
        status_needles = tuple(n.encode("utf-8") for n in _needles(status))
        has_fast_filter = bool(sid_needles or type_needles or status_needles or only_errors)

        def _bytes_match(buf: bytes) -> bool:
            if sid_needles and not any(n in buf for n in sid_needles):
                return False
            if type_needles and not any(n in buf for n in type_needles):
                return False
            if status_needles and not any(n in buf for n in status_needles):
                return False
            if only_errors and b"error" not in buf:
                return False
            return True

        for file_path in target_files:
            if not file_path.exists():
                continue
            if has_fast_filter:
                try:
                    size = file_path.stat().st_size
                except OSError:
                    continue
                if size == 0:
                    continue
                if size <= 32 * 1024 * 1024:
                    raw_blob = file_path.read_bytes()
                    if not _bytes_match(raw_blob):
                        continue
                    raw_lines: Iterable[bytes] = raw_blob.splitlines()
                else:
                    raw_lines = ()
                if raw_lines:
                    for raw_line in raw_lines:
                        if not _bytes_match(raw_line):
                            continue
                        event = TraceEvent.from_json(raw_line.decode("utf-8", errors="replace"))
                        if event is None:
                            continue
                        if session_id and event.session != session_id:
                            continue
                        if event_type and event.type != event_type:
                            continue
                        if status and event.status != status:
                            continue
                        if only_errors and event.type != "error" and event.status != "error" and not event.error:
                            continue
                        yield event
                    continue
            with open(file_path, "rb") as f:
                for raw_line in f:
                    if has_fast_filter and not _bytes_match(raw_line):
                        continue
                    event = TraceEvent.from_json(raw_line.decode("utf-8", errors="replace"))
                    if event is None:
                        continue
                    if session_id and event.session != session_id:
                        continue
                    if event_type and event.type != event_type:
                        continue
                    if status and event.status != status:
                        continue
                    if only_errors and event.type != "error" and event.status != "error" and not event.error:
                        continue
                    yield event

    def get_events_for_session(self, session_id: str) -> List[TraceEvent]:
        """Return all events for a given session, ordered chronologically."""
        events = list(self.iter_events(session_id=session_id))
        events.sort(key=lambda e: e.ts)
        return events

    def get_last_session_id(self) -> Optional[str]:
        """Find the most recent active session ID from the latest traces."""
        for event in self.iter_events():
            if event.session:
                return event.session
        return None

    def find_latest_session(
        self,
        *,
        channel: str = "",
        user: str = "",
        project: str = "",
        alias: str = "",
        conversation: str = "",
        days: int = 90,
        max_idle_hours: float = 0.0,
        exclude_conversation: bool = False,
    ) -> Optional[str]:
        """Resume thread from traces: newest session matching channel/user/project.

        With ``max_idle_hours > 0``, a session whose last event is older than
        that many hours ago is not resumed (caller mints a fresh thread).
        ``exclude_conversation`` is the DM/legacy lookup guard: conversationless
        callers must not inherit a room session merely because the same human
        spoke there most recently.
        """
        last_ts_by_session: dict[str, str] = {}
        for event in self.iter_events(files=self.list_trace_files(days=days)):
            if not event.session:
                continue
            md = event.metadata if isinstance(event.metadata, dict) else {}
            if channel and str(md.get("channel") or "") != channel:
                continue
            if user and str(md.get("user") or "") != str(user):
                continue
            if project and str(md.get("project") or "") != project:
                continue
            if conversation and str(md.get("conversation") or "") != conversation:
                continue
            if exclude_conversation and not conversation and str(md.get("conversation") or ""):
                continue
            if alias:
                ev_alias = str(md.get("alias") or "")
                if ev_alias and ev_alias != alias:
                    continue
            prev = last_ts_by_session.get(event.session, "")
            if event.ts >= prev:
                last_ts_by_session[event.session] = event.ts
        if not last_ts_by_session:
            return None
        sid, last_ts = max(last_ts_by_session.items(), key=lambda item: item[1])
        if max_idle_hours > 0 and last_ts:
            try:
                last_dt = datetime.fromisoformat(str(last_ts).replace("Z", "+00:00"))
                now = datetime.now(timezone.utc)
                idle = (now - last_dt).total_seconds() / 3600.0
                if last_dt.date() != now.date() and idle >= max_idle_hours:
                    return None
            except Exception:
                pass
        return sid

    def get_recent_errors(self, limit: int = 10, session_id: Optional[str] = None) -> List[TraceEvent]:
        """Get the most recent N errors (newest first)."""
        errors: List[TraceEvent] = []
        for event in self.iter_events(session_id=session_id, only_errors=True):
            errors.append(event)
            if len(errors) >= limit:
                break
        return errors

    def list_sessions(self, days: int = 1, limit: int = 50) -> List[dict]:
        """Summarize recent sessions."""
        target_files = self.list_trace_files(days=days)
        sessions_map: dict[str, dict] = {}
        
        for event in self.iter_events(files=target_files):
            sid = event.session
            if not sid:
                continue
            if sid not in sessions_map:
                sessions_map[sid] = {
                    "session": sid,
                    "first_ts": event.ts,
                    "last_ts": event.ts,
                    "event_count": 0,
                    "tool_calls": 0,
                    "errors": 0,
                    "tokens_in": 0,
                    "tokens_out": 0,
                    "cost_usd": 0.0,
                    "model": None,
                }
            s = sessions_map[sid]
            s["event_count"] += 1
            s["first_ts"] = min(s["first_ts"], event.ts)
            s["last_ts"] = max(s["last_ts"], event.ts)
            
            if event.type == "tool_call":
                s["tool_calls"] += 1
            if event.type == "error" or event.status == "error" or event.error:
                s["errors"] += 1
            if event.tokens_in:
                s["tokens_in"] += event.tokens_in
            if event.tokens_out:
                s["tokens_out"] += event.tokens_out
            if event.cost_usd:
                s["cost_usd"] += event.cost_usd
            if event.model and not s["model"]:
                s["model"] = event.model
                
            if len(sessions_map) >= limit * 2:
                # Early stop once we've seen plenty of distinct sessions
                pass

        results = list(sessions_map.values())
        # Sort by last_ts descending
        results.sort(key=lambda x: x["last_ts"], reverse=True)
        return results[:limit]

    def drop_sessions(self, sessions: Set[str]) -> int:
        """Rewrite daily files without these session ids. Used to drop ingested
        twins of live tool logs — not a general mutate path."""
        if not sessions:
            return 0
        dropped = 0
        for path in self.list_trace_files():
            try:
                raw = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            kept: list[str] = []
            changed = False
            for line in raw.splitlines(True):
                if not line.strip():
                    kept.append(line)
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    kept.append(line)
                    continue
                if obj.get("session") in sessions:
                    dropped += 1
                    changed = True
                    continue
                kept.append(line)
            if changed:
                tmp = path.with_suffix(".jsonl.tmp")
                tmp.write_text("".join(kept), encoding="utf-8")
                tmp.replace(path)
        self.prune_unreferenced_content()
        return dropped

    def cleanup_old_traces(self, keep_days: int = 30, compress: bool = False) -> int:
        """Delete or compress trace files older than keep_days. Returns count of affected files."""
        if not self.traces_dir.exists():
            return 0
        cutoff_date = (datetime.now(timezone.utc) - timedelta(days=keep_days)).strftime("%Y-%m-%d")
        count = 0
        
        for p in self.traces_dir.glob("*.jsonl"):
            if p.is_file() and p.stem < cutoff_date:
                if compress:
                    gz_path = p.with_suffix(".jsonl.gz")
                    with open(p, "rb") as f_in, gzip.open(gz_path, "wb") as f_out:
                        shutil.copyfileobj(f_in, f_out)
                    p.unlink()
                else:
                    p.unlink()
                count += 1
        self.prune_unreferenced_content()
        return count

    def prune_unreferenced_content(self) -> int:
        """Drop content artifacts that no remaining trace file names."""
        from .content import prune_unreferenced

        return prune_unreferenced(self.traces_dir)
