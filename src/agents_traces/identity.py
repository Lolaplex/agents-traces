"""Person vs thread vs channel handle.

An alias is how a device names you (`telegram:5712`, `repl:local`).
A user is the person those aliases resolve to (stable `u_…` until DID binds).
A session is a conversation thread (`ses_…`) — **resume from traces**, not identity.

Human profile (name, work, prefs) lives in the workspace memory `USER.md`.
Crypto identity lives on the host in `<host>/keys/` (`did:key`, agents-keys).
This file is alias bindings only (`<host>/users.json`, resolved per call).
"""

from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .conversation import conversation_key
from .models import mint_ulid

try:
    from agents_workspace import Workspace
except ImportError:
    Workspace = None  # type: ignore[assignment]

try:
    from agents_workspace import temporary as _temporary
except ImportError:  # an older agents-workspace has no temporary chats
    _temporary = None  # type: ignore[assignment]

_ID_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
# A session may name its kind first: ``routine:<name>``, ``routine:ask:<id>``.
_SESSION_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*(?::[A-Za-z0-9_-]+)*$")


def _valid_id(raw: str, kind: str) -> str:
    """Ids become file names under the workspace: no separators, no dots."""
    v = (raw or "").strip()
    if not (_SESSION_OK if kind == "session" else _ID_OK).match(v):
        raise ValueError(f"invalid {kind} id: {raw!r}")
    return v


def _host_dir_fallback() -> Path:
    raw = os.environ.get("AGENTS_HOST_DIR", "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return (Path.home() / ".agents").resolve()


class _StandaloneWorkspace:
    """Minimal workspace view used when agents-workspace is absent."""

    def __init__(self, ws_dir: Path, host_dir: Path) -> None:
        self.id = ""
        self.default_persona = "default"
        self.dir = ws_dir
        self.personas = ws_dir / "personas"
        self.identity = host_dir / "users.json"

    @classmethod
    def from_env(cls) -> "_StandaloneWorkspace":
        host_dir = _host_dir_fallback()
        raw_root = os.environ.get("AGENTS_WORKSPACE_ROOT", "").strip()
        ws_id = os.environ.get("AGENTS_WORKSPACE", "").strip()
        if raw_root:
            ws_dir = Path(raw_root).expanduser().resolve()
        elif ws_id:
            ws_dir = host_dir / "workspaces" / ws_id
        else:
            ws_dir = host_dir
        return cls(ws_dir, host_dir)


def _current_workspace(workspace: "Workspace | None" = None):
    if workspace is not None:
        return workspace
    if Workspace is not None:
        return Workspace.from_env()
    return _StandaloneWorkspace.from_env()


def default_identity_path(workspace: "Workspace | None" = None) -> Path:
    if workspace is not None:
        return workspace.identity
    try:
        from agents_workspace import Host

        return Host.from_env().users_file(os.environ)
    except ImportError:
        raw = os.environ.get("AGENTS_USERS_FILE", "").strip()
        if raw:
            return Path(raw).expanduser().resolve()
        legacy = os.environ.get("AGENTS_IDENTITY_PATH", "").strip()
        if legacy:
            import warnings

            warnings.warn(
                "AGENTS_IDENTITY_PATH is deprecated; use AGENTS_USERS_FILE",
                DeprecationWarning,
                stacklevel=2,
            )
            return Path(legacy).expanduser().resolve()
        return _host_dir_fallback() / "users.json"


def __getattr__(name: str):
    if name == "DEFAULT_PATH":
        # Compatibility: resolved per access, never frozen at import.
        return default_identity_path()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def alias_id(channel: str, user: str | int) -> str:
    """Channel-scoped handle. Not a session id."""
    ch = (channel or "local").strip().lower().replace(" ", "-")
    uid = str(user).strip()
    if not ch:
        raise ValueError("channel is required")
    if not uid:
        raise ValueError("user provenance is required")
    return f"{ch}:{uid}"


def legacy_session_id(channel: str, user: str | int) -> str:
    """Pre-identity session key (`telegram-42`). Still valid if that trace exists."""
    ch = (channel or "local").strip().lower().replace(" ", "-")
    uid = str(user).strip()
    if not uid:
        raise ValueError("user provenance is required")
    return f"{ch}-{uid}"


def mint_session_id() -> str:
    """``ses_<ULID>``: kind prefix plus sortable ULID body (D-session-id)."""
    return "ses_" + mint_ulid()


def mint_user_id() -> str:
    return "u_" + uuid.uuid4().hex[:12]


def today_utc() -> str:
    return date.today().isoformat()


@dataclass
class UserRecord:
    id: str
    aliases: list[str] = field(default_factory=list)
    did: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"id": self.id, "aliases": list(self.aliases)}
        if self.did:
            out["did"] = self.did
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "UserRecord":
        aliases = data.get("aliases") or []
        if not isinstance(aliases, list):
            aliases = []
        return cls(
            id=str(data["id"]),
            aliases=[str(a) for a in aliases],
            did=str(data.get("did") or ""),
        )


@dataclass
class SessionRecord:
    """A conversation thread keyed by workspace + user/conversation + persona.

    Sessions live under ``<ws>/personas/<persona>/sessions/<id>.json`` and
    are created only via API/CLI resolve paths - never implicitly by reads.
    """
    id: str
    user: str
    start_date: str
    workspace: str = ""
    persona: str = ""
    channel: str = ""
    conversation: str = ""
    workdir: str = ""
    created_at: str = ""
    last_active: str = ""
    prev_session: str = ""
    goal: str = ""
    status: str = ""
    result: str = ""
    # Portable actor key (channel alias like `telegram:123`, member id,
    # or DID) — the form that survives a host boundary. `user` stays the
    # host-local uid; synced readers resolve `actor` -> local uid.
    actor: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = {
            "id": self.id,
            "user": self.user,
            "start_date": self.start_date,
            "created_at": self.created_at,
        }
        for key in ("workspace", "persona", "channel", "conversation", "workdir",
                    "last_active", "prev_session",
                    "goal", "status", "result", "actor"):
            value = getattr(self, key)
            if value:
                d[key] = value
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SessionRecord":
        return cls(
            id=str(data["id"]),
            user=str(data.get("user") or ""),
            start_date=str(data.get("start_date") or today_utc()),
            workspace=str(data.get("workspace") or ""),
            persona=str(data.get("persona") or ""),
            channel=str(data.get("channel") or ""),
            conversation=str(data.get("conversation") or ""),
            workdir=str(data.get("workdir") or ""),
            created_at=str(data.get("created_at") or ""),
            last_active=str(data.get("last_active") or ""),
            prev_session=str(data.get("prev_session") or ""),
            goal=str(data.get("goal") or ""),
            status=str(data.get("status") or ""),
            result=str(data.get("result") or ""),
            actor=str(data.get("actor") or ""),
        )


@dataclass
class Resolved:
    user: UserRecord
    session: SessionRecord
    alias: str
    legacy: bool = False


class SessionStore:
    """Session records under ``<ws>/personas/<persona>/sessions/<id>.json``.

    Keyed by (workspace, persona, user). Legacy sessions land on the
    workspace's first persona (`default`) - the first created, not a
    privileged one.
    """

    def __init__(self, workspace: "Workspace | None" = None):
        self.ws = _current_workspace(workspace)

    def _dir(self, persona: str) -> Path:
        return self.ws.personas / _valid_id(persona, "persona") / "sessions"

    def _path(self, persona: str, session_id: str) -> Path:
        sid = _valid_id(session_id, "session")
        if _temporary is not None and _temporary.is_temporary(sid):
            # Kept with the rest of the chat, so closing it removes this too.
            return _temporary.folder(self.ws, sid) / f"record-{_valid_id(persona, 'persona')}.json"
        # Windows allows no colon in a file name; no id contains a tilde.
        return self._dir(persona) / (sid.replace(":", "~") + ".json")

    def put(self, rec: SessionRecord, persona: str = "") -> SessionRecord:
        p = persona or rec.persona or self.ws.default_persona or "default"
        rec.persona = p
        rec.workspace = rec.workspace or self.ws.id
        path = self._path(p, rec.id)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec.to_dict(), indent=2) + "\n",
                       encoding="utf-8")
        os.replace(tmp, path)
        return rec

    def get(self, session_id: str, persona: str = "") -> Optional[SessionRecord]:
        # an id that cannot be stored simply does not exist
        if not _SESSION_OK.match(session_id or ""):
            return None
        personas = [persona] if persona else self._personas_of(session_id)
        for p in personas:
            try:
                path = self._path(p, session_id)
            except ValueError:
                continue
            if path.is_file():
                try:
                    return SessionRecord.from_dict(
                        json.loads(path.read_text(encoding="utf-8")))
                except (OSError, json.JSONDecodeError):
                    continue
        return None

    def _personas_of(self, session_id: str) -> list[str]:
        if _temporary is not None and _temporary.is_temporary(session_id):
            root = _temporary.folder(self.ws, session_id)
            return sorted(path.stem[len("record-"):] for path in root.glob("record-*.json"))
        return self._persona_ids()

    def _persona_ids(self) -> list[str]:
        root = self.ws.personas
        if not root.is_dir():
            return []
        return sorted(e.name for e in root.iterdir()
                      if e.is_dir() and _ID_OK.match(e.name)
                      and (e / "sessions").is_dir())

    def delete(self, session_id: str, persona: str = "") -> bool:
        if not _SESSION_OK.match(session_id or ""):
            return False
        personas = [persona] if persona else self._personas_of(session_id)
        for p in personas:
            try:
                path = self._path(p, session_id)
            except ValueError:
                continue
            if path.is_file():
                path.unlink()
                return True
        return False

    def list(self, persona: str = "", user: str = "") -> list[SessionRecord]:
        out: list[SessionRecord] = []
        for p in ([persona] if persona else self._persona_ids()):
            d = self._dir(p)
            if not d.is_dir():
                continue
            for f in sorted(d.glob("*.json")):
                try:
                    rec = SessionRecord.from_dict(
                        json.loads(f.read_text(encoding="utf-8")))
                except (OSError, json.JSONDecodeError):
                    continue
                if user and rec.user != user:
                    continue
                out.append(rec)
        return out


def resolve_persona(explicit: str = "", workspace: "Workspace | None" = None) -> str:
    """Persona for a new session: explicit > AGENTS_PERSONA > ws default."""
    pick = (explicit or "").strip() or os.environ.get("AGENTS_PERSONA", "").strip()
    if pick:
        return pick
    ws = _current_workspace(workspace)
    return ws.default_persona or "default"


class IdentityStore:
    def __init__(
        self,
        path: Path | str | None = None,
        workspace: "Workspace | None" = None,
    ):
        if workspace is not None:
            self.ws = workspace
        elif Workspace is not None:
            self.ws = Workspace.from_env()
        else:
            self.ws = None
        self.ws_id = self.ws.id if self.ws is not None else ""
        self.path = Path(path) if path else default_identity_path(self.ws)
        self._users: dict[str, UserRecord] = {}
        self._loaded = False

    def load(self) -> None:
        self._loaded = True
        self._users = {}
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(data, dict):
            return
        users = data.get("users") or {}
        if not isinstance(users, dict):
            return
        legacy_rows: list[tuple[str, dict[str, Any]]] = []
        for key, row in users.items():
            if not isinstance(row, dict):
                continue
            raw_id = str(row.get("id") or "").strip()
            has_aliases = isinstance(row.get("aliases"), list)
            if raw_id and _ID_OK.match(raw_id):
                rec = UserRecord.from_dict({**row, "id": raw_id})
                self._users[rec.id] = rec
            elif str(key).startswith("u_") and _ID_OK.match(str(key)) and has_aliases:
                rec = UserRecord.from_dict({**row, "id": str(key)})
                self._users[rec.id] = rec
            else:
                legacy_rows.append((str(key), row))
        for key, row in legacy_rows:
            raw_id = str(row.get("id") or "").strip()
            alias = raw_id or key
            raw_aliases = row.get("aliases") if isinstance(row.get("aliases"), list) else []
            aliases = [str(a) for a in raw_aliases if a]
            if alias and alias not in aliases:
                aliases.insert(0, alias)
            did = str(row.get("did") or "")
            existing = self.find_by_alias(alias) if alias else None
            if existing is not None:
                for a in aliases:
                    if a not in existing.aliases:
                        existing.aliases.append(a)
                if did and not existing.did:
                    existing.did = did
                continue
            uid = mint_user_id()
            while uid in self._users or uid in users:
                uid = mint_user_id()
            self._users[uid] = UserRecord(id=uid, aliases=aliases, did=did)

    def _ensure(self) -> None:
        if not self._loaded:
            self.load()

    def save(self) -> None:
        self._ensure()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"users": {u.id: u.to_dict() for u in self._users.values()}}
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)

    def find_by_alias(self, alias: str) -> Optional[UserRecord]:
        self._ensure()
        for user in self._users.values():
            if alias in user.aliases:
                return user
        return None

    def get_user(self, user_id: str) -> Optional[UserRecord]:
        self._ensure()
        return self._users.get(user_id)

    def bind_alias(self, user_id: str, alias: str) -> UserRecord:
        """Give ``alias`` to this person. An alias names one person, so it is
        taken from anyone who had it before."""
        self._ensure()
        user = self._users.get(user_id)
        if user is None:
            raise KeyError(user_id)
        if not alias:
            return user
        others = [u for u in self._users.values() if u is not user and alias in u.aliases]
        for other in others:
            other.aliases.remove(alias)
        if alias not in user.aliases:
            user.aliases.append(alias)
        elif not others:
            return user
        self.save()
        return user

    def _mint_session(self, user: UserRecord, *, persona: str = "",
                      channel: str = "", conversation: str = "",
                      workdir: str = "", actor: str = "") -> SessionRecord:
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        return SessionRecord(
            id=mint_session_id(),
            user=user.id,
            start_date=today_utc(),
            workspace=self.ws_id,
            persona=persona,
            channel=channel,
            conversation=conversation,
            workdir=workdir,
            created_at=now,
            last_active=now,
            actor=actor,
        )

    def _ensure_user(self, *, alias: str, user_id: str = "", did: str = "") -> UserRecord:
        self._ensure()
        if user_id:
            user = self._users.get(user_id)
            if user is None:
                user = UserRecord(id=user_id, aliases=[alias] if alias else [], did=did)
                self._users[user.id] = user
            elif alias and alias not in user.aliases:
                user.aliases.append(alias)
            if did and not user.did:
                user.did = did
            return user
        if alias:
            found = self.find_by_alias(alias)
            if found:
                if did and not found.did:
                    found.did = did
                return found
        uid = mint_user_id()
        user = UserRecord(id=uid, aliases=[alias] if alias else [], did=did)
        self._users[uid] = user
        return user

    def _session_from_traces(
        self,
        *,
        channel: str,
        user: str | int,
        project: str,
        alias: str,
        conversation: str = "",
        trace_lookup: Optional[Callable[..., Optional[str]]] = None,
        max_idle_hours: float = 0.0,
    ) -> Optional[SessionRecord]:
        if trace_lookup is None:
            try:
                from .store import TraceStore

                trace_lookup = TraceStore().find_latest_session
            except ImportError:
                return None
        try:
            sid = trace_lookup(
                channel=channel,
                user=str(user),
                project=project,
                alias=alias,
                conversation=conversation,
                max_idle_hours=max_idle_hours,
                exclude_conversation=not bool(conversation),
            )
        except TypeError:
            sid = trace_lookup(
                channel=channel, user=str(user), project=project, alias=alias
            )
        if not sid and not conversation:
            # Empty local traces on this host: resume via the synced
            # msg:* projection in <ws>/store.db (no-op when unavailable).
            try:
                from .storemsgs import find_latest_session

                traces_dir = getattr(self.ws, "traces", None)
                if traces_dir is None and getattr(self.ws, "dir", None):
                    traces_dir = Path(self.ws.dir) / "traces"
                sid = find_latest_session(
                    user=str(user), alias=alias,
                    max_idle_hours=max_idle_hours,
                    traces_dir=traces_dir)
            except Exception:
                sid = None
        if not sid:
            return None
        return SessionRecord(id=sid, user="", start_date=today_utc(), created_at="",
                             actor=alias)

    def _record_rollover(self, session_id: str, prev_session: str) -> None:
        """Persist the rollover link as a trace event (best effort)."""
        try:
            from .models import TraceEvent
            from .store import TraceStore

            TraceStore().append(
                TraceEvent(
                    session=session_id,
                    type="rollover",
                    metadata={"prev_session": prev_session},
                )
            )
        except Exception:
            pass

    def _user_id_from_traces(self, session_id: str, *, days: Optional[int] = None) -> str:
        try:
            from .store import TraceStore

            store = TraceStore()
            files = store.list_trace_files(days=days) if days is not None else None
            for event in store.iter_events(files=files, session_id=session_id):
                md = event.metadata if isinstance(event.metadata, dict) else {}
                uid = md.get("user_id")
                if uid:
                    return str(uid)
        except ImportError:
            pass
        return ""

    def resolve(
        self,
        *,
        channel: str = "",
        user: str | int = "",
        user_id: str = "",
        session: str = "",
        persona: str = "",
        workdir: str = "",
        new_session: bool = False,
        project: str = "",
        conversation: str = "",
        legacy_exists: Optional[Callable[[str], bool]] = None,
        max_idle_hours: float = 4.0,
        trace_lookup: Optional[Callable[..., Optional[str]]] = None,
    ) -> Resolved:
        """Map channel handle (+ optional session) onto one person + thread.

        A ``conversation`` key is a durable-room claim: room sessions never
        roll over on idle — every participant resolves the same record —
        because a room's context is shared, not per-interaction. ``/new``
        remains the only rollover (`new_session` mints a replacement bound
        to the same conversation key)."""
        alias = alias_id(channel, user) if (channel and str(user).strip()) else ""
        conversation = conversation_key(conversation)
        if conversation:
            max_idle_hours = 0.0
        if not alias and not user_id and not session:
            raise ValueError("channel+user, user_id, or session is required")

        self._ensure()
        sessions = SessionStore(self.ws)
        persona_id = _valid_id(resolve_persona(persona, self.ws), "persona")

        if session and session.lower() not in ("new", "new_session"):
            session = _valid_id(session, "session")
            existing = sessions.get(session)
            known_alias_user = self.find_by_alias(alias) if alias else None
            existing_actor = (
                str(getattr(existing, "actor", "") or "")
                if existing is not None else ""
            )
            if user_id or (existing is not None and (existing.user or existing_actor)):
                trace_uid = ""
            elif known_alias_user is not None:
                trace_uid = self._user_id_from_traces(session, days=30)
            else:
                trace_uid = self._user_id_from_traces(session)
            users_before = len(self._users)
            person = self._ensure_user(
                # A synced record's `actor` alias self-heals here: it binds to
                # the locally-minted uid instead of dangling as a foreign u_.
                alias=alias or existing_actor,
                user_id=user_id or (existing.user if existing is not None else "") or trace_uid,
            )
            users_dirty = len(self._users) != users_before or not self.path.exists()
            rec = existing or SessionRecord(
                id=session,
                user=person.id,
                actor=alias,
                start_date=today_utc(),
                workspace=self.ws_id,
                # an unknown session lands on the first persona: it was the
                # first created, not a privileged default
                persona=persona_id,
                channel=channel,
                conversation=conversation,
                workdir=workdir,
                created_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            )
            if existing and conversation and not rec.conversation:
                rec.conversation = conversation
                sessions.put(rec)
            if existing and alias and not rec.actor:
                rec.actor = alias
                sessions.put(rec)
            if not existing:
                sessions.put(rec)
            if alias and alias not in person.aliases:
                person.aliases.append(alias)
                users_dirty = True
            if users_dirty:
                self.save()
            return Resolved(
                user=person,
                session=rec,
                alias=alias,
                legacy=not rec.id.startswith("ses_"),
            )

        person = self._ensure_user(alias=alias, user_id=user_id)

        if new_session or session.lower() in ("new", "new_session"):
            rec = sessions.put(
                self._mint_session(person, persona=persona_id,
                                   channel=channel, conversation=conversation,
                                   workdir=workdir, actor=alias))
            self.save()
            return Resolved(user=person, session=rec, alias=alias)

        traced = self._session_from_traces(
            channel=channel,
            user="" if conversation else user,
            project=project,
            alias="" if conversation else alias,
            conversation=conversation,
            trace_lookup=trace_lookup,
            max_idle_hours=max_idle_hours,
        )
        if traced is not None:
            if not traced.user:
                traced.user = person.id
            if not traced.actor:
                traced.actor = alias
            existing = sessions.get(traced.id)
            if existing:
                traced = existing
                if alias and not traced.actor:
                    traced.actor = alias
                    if _ID_OK.match(traced.id):
                        sessions.put(traced)
            else:
                traced.workspace = self.ws_id
                traced.persona = persona_id
                traced.channel = channel
                # traced ids come from ingest too — persist only storable ones
                if _ID_OK.match(traced.id):
                    sessions.put(traced)
            if conversation and not traced.conversation:
                traced.conversation = conversation
                if _ID_OK.match(traced.id):
                    sessions.put(traced)
            self.save()
            return Resolved(
                user=person,
                session=traced,
                alias=alias,
                legacy=not traced.id.startswith("ses_"),
            )

        # Not resumed: either nothing traced yet, or the traced session was
        # stale. If it was stale, link the fresh mint to it — the rollover is
        # recorded as a trace event so context continuity survives without a
        # session store.
        stale = (
            self._session_from_traces(
                channel=channel,
                user="" if conversation else user,
                project=project,
                alias="" if conversation else alias,
                conversation=conversation,
                trace_lookup=trace_lookup,
                max_idle_hours=0.0,
            )
            if max_idle_hours > 0
            else None
        )
        if stale is not None:
            rec = self._mint_session(person, persona=persona_id,
                                     channel=channel, conversation=conversation,
                                     workdir=workdir, actor=alias)
            rec.prev_session = stale.id
            self._record_rollover(rec.id, stale.id)
            sessions.put(rec)
            self.save()
            return Resolved(user=person, session=rec, alias=alias)

        # One active session per (workspace, user, persona) in DM mode. In
        # room mode the conversation is the shared key, so a second human
        # must find the same record instead of forking a private session.
        stored = sessions.list(persona=persona_id)
        if conversation:
            stored = [r for r in stored if r.conversation == conversation]
        else:
            # Match on the local uid or the portable actor key — a session
            # synced from another host carries a foreign `user` but the same
            # `actor` alias.
            stored = [r for r in stored
                      if not r.conversation
                      and (r.user == person.id or (alias and r.actor == alias))]
        if stored:
            rec = max(stored,
                      key=lambda r: (r.last_active or r.created_at, r.id))
            self.save()
            return Resolved(user=person, session=rec, alias=alias,
                            legacy=not rec.id.startswith("ses_"))

        if not conversation and alias and channel and str(user).strip():
            old = legacy_session_id(channel, user)
            exists = bool(legacy_exists(old)) if legacy_exists is not None else False
            if exists:
                # legacy channel-user thread migrates onto the first persona
                rec = SessionRecord(
                    id=old, user=person.id, start_date=today_utc(),
                    workspace=self.ws_id, persona=persona_id,
                    channel=channel, workdir=workdir, created_at="",
                    actor=alias)
                sessions.put(rec)
                self.save()
                return Resolved(user=person, session=rec, alias=alias, legacy=True)

        rec = sessions.put(
            self._mint_session(person, persona=persona_id,
                               channel=channel, conversation=conversation,
                               workdir=workdir, actor=alias))
        self.save()
        return Resolved(user=person, session=rec, alias=alias)


def session_has_events(session: str, store: Any | None = None) -> bool:
    """True if traces already contain this session id (legacy telegram-N keys)."""
    try:
        from .store import TraceStore
    except ImportError:
        return False
    target = store or TraceStore()
    for event in target.iter_events(session_id=session):
        return True
    return False
