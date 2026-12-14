"""Strip secrets before a trace line or content blob is written.

The built-in credential engine is the canonical implementation in
``agents_workspace.redact``. This module is the trace adapter: it owns the
``AGENTS_TRACE_REDACT`` / ``AGENTS_TRACE_REDACT_EXTRA`` environment policy,
trace-event recursion, and digest resynchronization after a payload changes.

Extra patterns are regular expressions. Each match is replaced in full.
The whole text is scanned in 8192-character windows that overlap by 4096.
A match that reaches a window edge, or runs past that overlap, is completed
with ``pattern.match`` on the full text so the real end is kept. There is
no maximum replaced length. One span is kept per start. Patterns that nest
quantifiers, quantify an alternation (``(a|aa)+``), repeat an unbounded
dot, match the empty string, or are longer than 200 characters are skipped
and not logged. If the third-party ``regex`` module is installed, each
window and each completion has a timeout. ``re`` is the fallback and has
no timeout. ``AGENTS_TRACE_REDACT=0`` turns the default redactor off.
``AGENTS_TRACE_REDACT_EXTRA`` is a JSON array of pattern strings.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Optional, Sequence

from agents_workspace.redact import REDACTED, Redaction, Redactor as _WorkspaceRedactor

from .content import content_sha256
from .models import TraceEvent

__all__ = [
    "REDACTED",
    "Redaction",
    "Redactor",
    "configure_redaction",
    "default_redactor",
]

_MAX_EXTRA_PATTERN = 200
# Windows only locate match starts. Overlap is how far the next window
# reaches back; a match that hits the window edge is completed on the full text.
_EXTRA_CHUNK = 8192
_EXTRA_OVERLAP = 4096
_REGEX_TIMEOUT = 0.05

try:
    import regex as _regex_mod
except ImportError:  # optional; stdlib re has no timeout
    _regex_mod = None

_ENV_DISABLE = frozenset({"0", "false", "no", "off", "disabled"})


def _env_enabled() -> bool:
    raw = os.environ.get("AGENTS_TRACE_REDACT", "").strip().lower()
    return raw not in _ENV_DISABLE


def _parse_env_patterns(raw: str) -> list[str]:
    text = (raw or "").strip()
    if not text:
        return []
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(
            "AGENTS_TRACE_REDACT_EXTRA must be a JSON array of strings"
        ) from exc
    if not isinstance(data, list) or not all(isinstance(item, str) for item in data):
        raise ValueError("AGENTS_TRACE_REDACT_EXTRA must be a JSON array of strings")
    return data


def _uses_regex(pattern: Any) -> bool:
    return _regex_mod is not None and isinstance(pattern, _regex_mod.Pattern)


def _unsafe_quantifiers(source: str) -> bool:
    """Nested quantifiers, quantified alternation, or repeated unbounded dots.

    ``(a+)+`` is nested. ``(a|aa)+`` is one quantifier over an alternation,
    the same rule as agents-memory: stdlib ``re`` has no match deadline.
    ``.*a.*`` is two unbounded dots.
    """
    group_has_quant: list[bool] = []
    group_has_alt: list[bool] = []
    prev_has_quant = False
    prev_has_alt = False
    prev_is_atom = False
    prev_is_dot = False
    unbounded_dots = 0
    i = 0
    n = len(source)

    def _atom() -> None:
        nonlocal prev_has_quant, prev_has_alt, prev_is_atom, prev_is_dot
        prev_has_quant = False
        prev_has_alt = False
        prev_is_atom = True
        prev_is_dot = False

    def _quantifier(*, unbounded_dot: bool) -> bool:
        nonlocal prev_has_quant, prev_has_alt, prev_is_atom, prev_is_dot, unbounded_dots
        if prev_has_alt or prev_has_quant or not prev_is_atom:
            return True
        if unbounded_dot:
            unbounded_dots += 1
            if unbounded_dots > 1:
                return True
        prev_has_quant = True
        prev_has_alt = False
        prev_is_atom = True
        prev_is_dot = False
        if group_has_quant:
            group_has_quant[-1] = True
        return False

    while i < n:
        ch = source[i]
        if ch == "\\":
            i += 2 if i + 1 < n else 1
            _atom()
            continue
        if ch == "[":
            i += 1
            if i < n and source[i] == "^":
                i += 1
            if i < n and source[i] == "]":
                i += 1
            while i < n and source[i] != "]":
                if source[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                i += 1
            if i < n:
                i += 1
            _atom()
            continue
        if ch == "|":
            if group_has_alt:
                group_has_alt[-1] = True
            prev_has_quant = False
            prev_has_alt = False
            prev_is_atom = False
            prev_is_dot = False
            i += 1
            continue
        if ch == "(":
            group_has_quant.append(False)
            group_has_alt.append(False)
            prev_has_quant = False
            prev_has_alt = False
            prev_is_atom = False
            prev_is_dot = False
            i += 1
            if i < n and source[i] == "?":
                i += 1
                if i + 1 < n and source[i] == "P" and source[i + 1] == "<":
                    i += 2
                    while i < n and source[i] != ">":
                        i += 1
                    if i < n:
                        i += 1
                else:
                    while i < n and source[i] not in ":)":
                        i += 1
                    if i < n and source[i] == ":":
                        i += 1
            continue
        if ch == ")":
            inner_quant = group_has_quant.pop() if group_has_quant else False
            inner_alt = group_has_alt.pop() if group_has_alt else False
            prev_has_quant = inner_quant
            prev_has_alt = inner_alt
            prev_is_atom = True
            prev_is_dot = False
            i += 1
            continue
        if ch == "{":
            end = source.find("}", i + 1)
            body = source[i + 1 : end] if end != -1 else ""
            if end != -1 and re.fullmatch(r"\d+(,\d*)?", body):
                unbounded_dot = prev_is_dot and "," in body and body.split(",", 1)[1] == ""
                if _quantifier(unbounded_dot=unbounded_dot):
                    return True
                i = end + 1
                continue
        if ch in "*+?":
            if ch == "?" and not prev_is_atom:
                i += 1
                continue
            if _quantifier(unbounded_dot=ch in "*+" and prev_is_dot):
                return True
            i += 1
            continue
        if ch == ".":
            prev_has_quant = False
            prev_has_alt = False
            prev_is_atom = True
            prev_is_dot = True
            i += 1
            continue
        _atom()
        i += 1
    return False


def _reject_extra(source: str) -> bool:
    """True when an extra pattern must not run. The pattern text is not logged."""
    if len(source) > _MAX_EXTRA_PATTERN:
        return True
    return _unsafe_quantifiers(source)


def _matches_empty(pattern: Any) -> bool:
    try:
        if _uses_regex(pattern):
            found = pattern.search("", timeout=_REGEX_TIMEOUT)
        else:
            found = pattern.search("")
    except TimeoutError:
        return True
    except Exception:
        return True
    return found is not None


def _compile_one(pattern: str, *, strict: bool) -> Any:
    """Compile one extra pattern.

    Unsafe patterns are skipped. A pattern that does not compile raises
    ``ValueError`` when ``strict`` is set (the message does not include the
    pattern) and is skipped otherwise. Nothing is printed.
    """
    if not isinstance(pattern, str) or pattern == "":
        if strict:
            raise ValueError("redaction pattern must be a non-empty string")
        return None
    if _reject_extra(pattern):
        return None
    try:
        compiled = _regex_mod.compile(pattern) if _regex_mod is not None else re.compile(pattern)
    except re.error as exc:
        if strict:
            raise ValueError("invalid redaction pattern") from exc
        return None
    except Exception:
        if strict:
            raise ValueError("invalid redaction pattern") from None
        return None
    if _matches_empty(compiled):
        return None
    return compiled


def _compile_list(patterns: Sequence[str], *, strict: bool) -> tuple[Any, ...]:
    compiled: list[Any] = []
    for pattern in patterns:
        item = _compile_one(pattern, strict=strict)
        if item is not None:
            compiled.append(item)
    return tuple(compiled)


def _is_timeout(exc: BaseException) -> bool:
    return isinstance(exc, TimeoutError) or type(exc).__name__ == "TimeoutError"


def _finditer(pattern: Any, text: str) -> Any:
    if _uses_regex(pattern):
        return pattern.finditer(text, timeout=_REGEX_TIMEOUT)
    return pattern.finditer(text)


def _match_at(pattern: Any, text: str, pos: int) -> Any:
    """Match ``pattern`` anchored at ``pos`` in the full string."""
    if _uses_regex(pattern):
        return pattern.match(text, pos, timeout=_REGEX_TIMEOUT)
    return pattern.match(text, pos)


def _merge_spans(spans: dict[int, int]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for span_start, span_end in sorted(spans.items()):
        if span_end <= span_start:
            continue
        if merged and span_start < merged[-1][1]:
            if span_end > merged[-1][1]:
                merged[-1] = (merged[-1][0], span_end)
            continue
        merged.append((span_start, span_end))
    return merged


def _apply_merged(text: str, merged: list[tuple[int, int]], replacement: str) -> str:
    parts: list[str] = []
    prev = 0
    for span_start, span_end in merged:
        parts.append(text[prev:span_start])
        parts.append(replacement)
        prev = span_end
    parts.append(text[prev:])
    return "".join(parts)


def _scan_extra(pattern: Any, text: str) -> list[tuple[int, int]]:
    """Locate one extra pattern with bounded windows and full-text completion."""
    if not text:
        return []
    step = _EXTRA_CHUNK - _EXTRA_OVERLAP
    if step < 1:
        step = 1
    found: dict[int, int] = {}
    n = len(text)
    win = 0
    max_end = 0
    timed_out = False
    while win < n:
        end = min(n, win + _EXTRA_CHUNK)
        next_win = win + step
        covered_max_end = next_win
        chunk = text[win:end]
        try:
            iterable = _finditer(pattern, chunk)
            if iterable is None:
                raise TimeoutError("redaction pattern timed out")
            matches = list(iterable)
        except Exception as exc:
            if _is_timeout(exc):
                previous = found.get(win)
                if previous is None or n > previous:
                    found[win] = n
                break
            raise
        for match in matches:
            if match.end() <= match.start():
                continue
            abs_start = win + match.start()
            abs_end = win + match.end()
            if abs_start < max_end:
                continue
            touches_end = end < n and match.end() == len(chunk)
            too_long = (match.end() - match.start()) > _EXTRA_OVERLAP
            if touches_end or too_long:
                try:
                    full = _match_at(pattern, text, abs_start)
                except Exception as exc:
                    if not _is_timeout(exc):
                        raise
                    previous = found.get(abs_start)
                    if previous is None or n > previous:
                        found[abs_start] = n
                    timed_out = True
                    break
                if full is not None and full.end() > abs_start:
                    abs_end = full.end()
                elif touches_end:
                    continue
            previous = found.get(abs_start)
            if previous is None or abs_end > previous:
                found[abs_start] = abs_end
            if abs_end > max_end:
                max_end = abs_end
            if abs_start <= covered_max_end and abs_end > covered_max_end:
                covered_max_end = abs_end
        if timed_out or end == n:
            break
        win = max(next_win, covered_max_end)
    return _merge_spans(found)


def _sub_extra_count(pattern: Any, text: str, replacement: str) -> tuple[str, int]:
    merged = _scan_extra(pattern, text)
    if not merged:
        return text, 0
    return _apply_merged(text, merged, replacement), len(merged)


def _sub_extra(pattern: Any, text: str, replacement: str) -> str:
    """Replace every match of one extra pattern. Nothing past a window is left raw."""
    return _sub_extra_count(pattern, text, replacement)[0]


def _sync_hash(meta: dict[str, Any], prefix: str, before: Any, after: Any) -> None:
    if not isinstance(before, str) or not isinstance(after, str) or before == after:
        return
    flag = f"{prefix}truncated" if prefix else "truncated"
    if meta.get(flag):
        return
    sha = content_sha256(after)
    sha_key = f"{prefix}sha256" if prefix else "sha256"
    digest_key = f"{prefix}digest" if prefix else "digest"
    chars_key = f"{prefix}chars" if prefix else "chars"
    if sha_key in meta:
        meta[sha_key] = sha
    if digest_key in meta:
        meta[digest_key] = sha[:12]
    if chars_key in meta:
        meta[chars_key] = len(after)


class Redactor:
    """Trace redaction adapter around the canonical workspace engine."""

    def __init__(
        self,
        extra_patterns: Optional[Sequence[str]] = None,
        *,
        enabled: Optional[bool] = None,
        use_env: bool = True,
        replacement: str = REDACTED,
    ) -> None:
        if not replacement:
            raise ValueError("replacement must be non-empty")
        self.replacement = replacement
        self._enabled = enabled
        self.use_env = use_env
        self._env_raw: Optional[str] = None
        self._env_compiled: tuple[Any, ...] = ()
        self._core = _WorkspaceRedactor((), enabled=True, replacement=replacement)
        self._extra = _compile_list(extra_patterns or (), strict=True)

    def is_enabled(self) -> bool:
        if self._enabled is not None:
            return bool(self._enabled)
        if self.use_env:
            return _env_enabled()
        return True

    def set_extra_patterns(self, patterns: Sequence[str]) -> None:
        self._extra = _compile_list(patterns, strict=True)

    def _compiled_extras(self) -> tuple[Any, ...]:
        if not self.use_env:
            return self._extra
        raw = os.environ.get("AGENTS_TRACE_REDACT_EXTRA", "")
        if raw == self._env_raw:
            return self._env_compiled + self._extra
        compiled = _compile_list(_parse_env_patterns(raw), strict=False)
        self._env_raw = raw
        self._env_compiled = compiled
        return compiled + self._extra

    def _core_redactor(self) -> _WorkspaceRedactor:
        if self._core.replacement != self.replacement:
            self._core.replacement = self.replacement
        return self._core

    def _apply_extras(self, text: str, extras: tuple[Any, ...]) -> tuple[str, int]:
        out = text
        count = 0
        for pattern in extras:
            out, n = _sub_extra_count(pattern, out, self.replacement)
            count += n
        return out, count

    def _apply_extras_obj(self, value: Any, extras: tuple[Any, ...]) -> tuple[Any, int]:
        if isinstance(value, dict):
            out: dict[Any, Any] = {}
            count = 0
            for raw_key, raw_val in value.items():
                if isinstance(raw_key, str):
                    stored_key, key_count = self._apply_extras(raw_key, extras)
                    count += key_count
                else:
                    stored_key = raw_key
                stored_val, val_count = self._apply_extras_obj(raw_val, extras)
                count += val_count
                out[stored_key] = stored_val
            return out, count
        if isinstance(value, list):
            children = [self._apply_extras_obj(item, extras) for item in value]
            return [item for item, _ in children], sum(n for _, n in children)
        if isinstance(value, tuple):
            children = [self._apply_extras_obj(item, extras) for item in value]
            return tuple(item for item, _ in children), sum(n for _, n in children)
        if isinstance(value, str):
            return self._apply_extras(value, extras)
        return value, 0

    def redact(self, text: str) -> Redaction:
        """Redact one string and return the canonical counted result."""
        if not isinstance(text, str):
            raise TypeError("redact expects str")
        if not self.is_enabled() or not text:
            return Redaction(text, 0)
        if text == self.replacement:
            return Redaction(text, 0)
        core = self._core_redactor().redact(text)
        extras = self._compiled_extras()
        if not extras:
            return core
        out, count = self._apply_extras(core.text, extras)
        return Redaction(out, core.count + count)

    def redact_text(self, text: str) -> str:
        if not self.is_enabled() or not isinstance(text, str) or text == "":
            return text
        return self.redact(text).text

    def redact_obj_counted(self, value: Any, *, key: Optional[str] = None, force: bool = False) -> tuple[Any, int]:
        if not self.is_enabled():
            return value, 0
        out, count = self._core_redactor().redact_obj_counted(value, key=key, force=force)
        extras = self._compiled_extras()
        if not extras:
            return out, count
        out, extra_count = self._apply_extras_obj(out, extras)
        return out, count + extra_count

    def redact_obj(self, value: Any, *, key: Optional[str] = None, force: bool = False) -> Any:
        return self.redact_obj_counted(value, key=key, force=force)[0]

    def redact_event(self, event: TraceEvent) -> None:
        """Mutate ``event`` in place. Caller-owned dicts are copied, not edited."""
        if not self.is_enabled():
            return
        meta = event.metadata if isinstance(event.metadata, dict) else None
        before_content = meta.get("content") if meta else None
        before_prompt = meta.get("prompt") if meta else None
        before_result = event.result
        before_error = event.error
        before_stack = event.stack

        if isinstance(event.session, str):
            event.session = self.redact_text(event.session)
        if isinstance(event.tool, str):
            event.tool = self.redact_text(event.tool)
        if isinstance(event.file, str):
            event.file = self.redact_text(event.file)
        if isinstance(event.model, str):
            event.model = self.redact_text(event.model)
        event.args = self.redact_obj(event.args)
        event.result = self.redact_obj(event.result)
        event.error = self.redact_text(event.error) if isinstance(event.error, str) else event.error
        event.stack = self.redact_text(event.stack) if isinstance(event.stack, str) else event.stack
        event.metadata = self.redact_obj(event.metadata)

        meta = event.metadata if isinstance(event.metadata, dict) else None
        if meta is None:
            return
        if isinstance(before_content, str):
            _sync_hash(meta, "", before_content, meta.get("content"))
        elif isinstance(before_prompt, str) and "content" not in meta:
            _sync_hash(meta, "", before_prompt, meta.get("prompt"))
        if isinstance(before_result, str):
            _sync_hash(meta, "result_", before_result, event.result if isinstance(event.result, str) else None)
        if isinstance(before_error, str):
            _sync_hash(meta, "error_", before_error, event.error if isinstance(event.error, str) else None)
        if isinstance(before_stack, str):
            _sync_hash(meta, "stack_", before_stack, event.stack if isinstance(event.stack, str) else None)


_default: Optional[Redactor] = None


def default_redactor() -> Redactor:
    """Process-wide redactor. Created on first use so env is visible."""
    global _default
    if _default is None:
        _default = Redactor(use_env=True, enabled=None)
    return _default


def configure_redaction(
    *,
    enabled: Optional[bool] = None,
    extra_patterns: Optional[Sequence[str]] = None,
    replacement: Optional[str] = None,
    follow_env: bool = False,
) -> Redactor:
    """Update the process-wide redactor used by stores that do not pass their own.

    ``extra_patterns`` replaces configured extras. Environment extras from
    ``AGENTS_TRACE_REDACT_EXTRA`` still apply on top. ``follow_env=True``
    clears an ``enabled`` pin so ``AGENTS_TRACE_REDACT`` decides again.
    """
    redactor = default_redactor()
    if follow_env:
        redactor._enabled = None
    elif enabled is not None:
        redactor._enabled = enabled
    if extra_patterns is not None:
        redactor.set_extra_patterns(extra_patterns)
    if replacement is not None:
        if not replacement:
            raise ValueError("replacement must be non-empty")
        redactor.replacement = replacement
    return redactor
