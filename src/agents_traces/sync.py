"""
Sync agents-traces always-on rules, skills, and MCP server configuration across all installed IDEs.
Supports Cursor, Antigravity IDE, Claude Code, Claude Desktop, Zed (context_servers), Codex, VS Code (Cline/Roo-Code), Windsurf.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path
from typing import List

SKILLS = ["trace-inspect", "trace-stats"]

MARKER = "<!-- agents-traces-sync -->"
MARKER_END = "<!-- /agents-traces-sync -->"
RULE_FILENAME = "agents-traces.mdc"

ALWAYS_ON_BODY = """# Execution Observability (`agents-traces`)

- **Self-Diagnosis on Errors**: When tool calls fail repeatedly, a loop stalls, or the user asks what happened in the current/last session, PROACTIVELY call MCP `agents-traces` (`get_recent_errors`, `get_last_session_trace`, `session_snap`, `session_grep`, `session_tail`). A `<ref digest="...">` marker is an address: call `read_content(session_id, digest)` for the full text. Do not invent the omitted part.
- **Token & Model Telemetry**: Use `get_session_stats` and `get_model_stats` for empirical token/cost/failure-rate metrics across sessions."""


def _host_dir_fallback() -> Path:
    raw = os.environ.get("AGENTS_HOST_DIR", "").strip()
    return Path(raw).expanduser() if raw else Path.home() / ".agents"


def _host_dir() -> Path:
    try:
        from agents_workspace import Host

        return Host.from_env().dir
    except ImportError:
        return _host_dir_fallback()


def _workspace_dir() -> Path:
    try:
        from agents_workspace import Workspace

        return Workspace.from_env().dir
    except ImportError:
        return _host_dir_fallback()


def splice_region(existing: str, begin: str, end: str, inner: str) -> str:
    """Replace or append a closed marked region. Text outside the markers stays."""
    payload = inner.strip("\n")
    block = f"{begin}\n{payload}\n{end}"
    text = existing or ""
    if begin in text and end in text:
        pre, rest = text.split(begin, 1)
        _, post = rest.split(end, 1)
        return pre + block + post
    if begin in text:
        pre, _rest = text.split(begin, 1)
        return (pre.rstrip() + "\n\n" if pre.strip() else "") + block + "\n"
    if not text.strip():
        return block + "\n"
    return text.rstrip() + "\n\n" + block + "\n"


def splice_traces_inject(existing: str, inner: str = ALWAYS_ON_BODY) -> str:
    return splice_region(existing or "", MARKER, MARKER_END, inner)


def rule_text() -> str:
    return (
        "---\n"
        "description: Local JSONL execution observability and error self-diagnosis (agents-traces). Always apply.\n"
        "alwaysApply: true\n"
        "---\n\n"
        f"{MARKER}\n\n"
        f"{ALWAYS_ON_BODY.strip()}\n\n"
        f"{MARKER_END}\n"
    )


def _bind_or_copy(dest: Path, src: Path) -> str:
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        if dest.exists() and dest.resolve() == src.resolve():
            return str(dest)
    except OSError:
        pass
    if dest.exists() or dest.is_symlink():
        try:
            dest.unlink()
        except OSError:
            pass
    rel = os.path.relpath(str(src), start=str(dest.parent))
    try:
        os.symlink(rel, str(dest))
        return str(dest)
    except OSError:
        pass
    try:
        os.link(str(src), str(dest))
        return str(dest)
    except OSError:
        shutil.copy2(str(src), str(dest))
        return str(dest)


def zed_config_dir() -> Path:
    home = Path.home()
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA") or str(home / "AppData" / "Roaming")
        return Path(appdata) / "Zed"
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "Zed"
    return home / ".config" / "zed"


def sync_host_rules() -> List[str]:
    """Write <ws>/rules/agents-traces.mdc and bind into Cursor, Gemini, Windsurf rules."""
    home = Path.home()
    agents_rules = _workspace_dir() / "rules"
    agents_rules.mkdir(parents=True, exist_ok=True)
    canonical = agents_rules / RULE_FILENAME
    canonical.write_text(rule_text(), encoding="utf-8")
    written = [str(canonical)]

    host_rule_dirs = [
        home / ".cursor" / "rules",
        home / ".gemini" / "config" / "rules",
        home / ".codeium" / "windsurf" / "rules",
    ]
    for rdir in host_rule_dirs:
        rdir.mkdir(parents=True, exist_ok=True)
        written.append(_bind_or_copy(rdir / RULE_FILENAME, canonical))
    return written


def _upsert_agents_md(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    old = ""
    if path.exists() and not path.is_symlink():
        try:
            old = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            old = ""
    elif path.is_symlink():
        try:
            old = path.read_text(encoding="utf-8", errors="replace")
            path.unlink()
        except OSError:
            old = ""
    path.write_text(splice_traces_inject(old, ALWAYS_ON_BODY), encoding="utf-8")
    return str(path)


def sync_always_on_files() -> List[str]:
    """Splice <!-- agents-traces-sync --> block into host AGENTS.md / CLAUDE.md files."""
    home = Path.home()
    host_root = _host_dir()
    targets = [
        host_root / "AGENTS.md",
        home / ".gemini" / "config" / "AGENTS.md",
        zed_config_dir() / "AGENTS.md",
        home / ".claude" / "AGENTS.md",
    ]
    written: List[str] = []
    for target in targets:
        written.append(_upsert_agents_md(target))

    for pair_dir in (host_root, home / ".claude"):
        agents_md = pair_dir / "AGENTS.md"
        claude_md = pair_dir / "CLAUDE.md"
        if claude_md.exists() and not claude_md.is_symlink():
            try:
                c_text = claude_md.read_text(encoding="utf-8", errors="replace")
                a_text = agents_md.read_text(encoding="utf-8", errors="replace")
                if c_text != a_text:
                    written.append(_upsert_agents_md(claude_md))
                    continue
            except OSError:
                pass
        written.append(_bind_or_copy(claude_md, agents_md))
    return written


def merge_agent_mcp() -> List[str]:
    """Register the agents-traces server in all installed agent apps via agents_workspace."""
    try:
        from agents_workspace.apps import set_connected
    except ImportError:
        return ["FAIL agents-traces: agents_workspace is needed to register the MCP server in agent apps"]
    try:
        rows = set_connected("all", True, ("agents-traces",))
    except KeyError:
        return []
    results: List[str] = []
    for row in rows:
        name = row.get("name") or row.get("id") or "unknown"
        if row.get("error"):
            results.append(f"FAIL {name}: {row['error']}")
        else:
            results.append(f"OK {name}")
    return results


def get_skill_source(skill_name: str) -> Path:
    """Find skill directory in bundled package or development tree."""
    dev_path = Path(__file__).resolve().parents[2] / "skills" / skill_name
    if dev_path.exists():
        return dev_path
    bundled_path = Path(__file__).resolve().parent / "bundled" / "skills" / skill_name
    if bundled_path.exists():
        return bundled_path
    raise FileNotFoundError(f"Skill '{skill_name}' not found.")


def sync_skills() -> List[str]:
    """Copy skills to ~/.gemini/config/skills/, <ws>/skills/, ~/.cursor/skills/, and ~/.claude/skills/."""
    home = Path.home()
    targets = [
        home / ".gemini" / "config" / "skills",
        _workspace_dir() / "skills",
        home / ".cursor" / "skills",
        home / ".claude" / "skills",
    ]
    synced = []
    for skill in SKILLS:
        try:
            src = get_skill_source(skill)
        except FileNotFoundError:
            continue

        for target_base in targets:
            dest = target_base / skill
            dest.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src / "SKILL.md", dest / "SKILL.md")
            synced.append(str(dest / "SKILL.md"))
    return synced


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync agents-traces rules, skills, and MCP server config.")
    parser.add_argument("--init", action="store_true", help="Auto-configure rules, skills, and MCP server in all installed IDEs")
    parser.parse_args(argv)

    rules_synced = sync_host_rules()
    always_on_synced = sync_always_on_files()
    print(f"Synced {len(rules_synced)} always-apply rules and {len(always_on_synced)} global instruction files.")

    skills_synced = sync_skills()
    print(f"Synced {len(skills_synced)} skill files:")
    for s in skills_synced:
        print(f" * {s}")

    mcp_results = merge_agent_mcp()
    print(f"\nConfigured MCP servers across {len(mcp_results)} host configs:")
    for r in mcp_results:
        print(f" * {r}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
