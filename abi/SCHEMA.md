# Event Schema Specification

Every trace event in `<ws>/traces/YYYY-MM-DD.jsonl` is a single JSON object.

## Common Fields

| Field | Type | Required | Description |
|---|---|---|---|
| `ts` | string | Yes | ISO 8601 UTC timestamp (e.g. `"2026-08-20T03:15:22Z"`). |
| `session` | string | Yes | Session identifier. |
| `type` | string | Yes | `tool_call`, `llm_call`, `file_edit`, `error`, `session_start`, `session_end`, `message`, `chat_reaction`, `chat_delivery`, or `custom`. |
| `origin` | string | No | `live` or `ingested`. Omitted on older lines. |
| `origin_class` | string | No | Epistemic lineage: `first_party`, `foreign_ingest`, or `derived`. Absent on older lines; readers interpret absence according to `origin` (`ingested` → `foreign_ingest`, store projections → `derived`, otherwise `first_party`). |
| `producer` | string | No | Component that wrote the fact, e.g. `runner.loop`, `discord-adapter`, or `telegram-adapter`. |
| `transport` | string | No | `local` or `replicated`. Absent means local. Replication preserves `origin_class`; it does not turn first-party facts into imports. |
| `event_id` | string | No | Stable unique event id (`evt_<ULID>`). Identity, not a dedupe key. |
| `natural_key` | string | No | Idempotency key for replayable external facts (platform message/reaction/delivery). |
| `sync_scope` | string | No | `none`, `workspace`, or `room`. Absent means `none` (fail closed; not replicated). |

---

## Event Types & Payloads

### 1. `tool_call`
Recorded whenever the agent invokes a tool or terminal command.
```json
{
  "ts": "2026-08-20T03:15:22Z",
  "session": "s-8f92a",
  "type": "tool_call",
  "tool": "search_docs",
  "args": {"docset": "mcp", "query": "FastMCP"},
  "duration_ms": 12.4,
  "status": "ok",
  "result": "..."
}
```

### 2. `llm_call`
Recorded for inference tokens and estimated cost.
```json
{
  "ts": "2026-08-20T03:15:25Z",
  "session": "s-8f92a",
  "type": "llm_call",
  "model": "gemini-3.7-flash",
  "tokens_in": 1420,
  "tokens_out": 380,
  "cost_usd": 0.00042,
  "duration_ms": 620
}
```

### 3. `file_edit`
Tracks file modifications and diff metrics.
```json
{
  "ts": "2026-08-20T03:15:28Z",
  "session": "s-8f92a",
  "type": "file_edit",
  "file": "src/engine.py",
  "lines_added": 14,
  "lines_removed": 2
}
```

### 4. `error`
Tracks tool execution failures and exceptions.
```json
{
  "ts": "2026-08-20T03:15:30Z",
  "session": "s-8f92a",
  "type": "error",
  "tool": "run_command",
  "error": "UnicodeEncodeError on line 118",
  "stack": "Traceback..."
}
```

### 5. `message`
One chat turn. `metadata.role` is `user`, `assistant`, `system`, or `tool`. `metadata.content` is the text.

```json
{
  "ts": "2026-08-20T03:15:40Z",
  "session": "s-8f92a",
  "type": "message",
  "metadata": {
    "role": "user",
    "content": "hello",
    "digest": "a1b2c3d4e5f6",
    "sha256": "<64 hex>",
    "chars": 5
  }
}
```

`record_message` always stores `digest` (first 12 hex chars of SHA-256), `sha256`, and `chars` for the full text. Older lines may omit them.

Schema-tagged chat messages written by `record_chat_message` remain ordinary `type="message"` events for backward-compatible prompt assembly. They add `metadata.schema="agents-traces.chat/v1"` plus optional structured provenance:

```json
{
  "type": "message",
  "event_id": "evt_01J…",
  "natural_key": "chatmsg:discord:discord%3Ag1%3Ac1:m1",
  "origin_class": "first_party",
  "producer": "discord-adapter",
  "transport": "local",
  "sync_scope": "room",
  "metadata": {
    "schema": "agents-traces.chat/v1",
    "role": "user",
    "content": "hello",
    "conversation": "discord:g1:c1:thread1",
    "conversation_ref": {"platform": "discord", "space_id": "g1", "channel_id": "c1", "thread_id": "thread1"},
    "actor": {
      "kind": "user",
      "provider": "discord",
      "subject": "111",
      "username": "ada.lovelace",
      "display_name": "Ada",
      "server_nick": "Ada",
      "user_id": "u_…",
      "did": "did:web:…"
    },
    "platform": {"platform": "discord", "space_id": "g1", "channel_id": "c1", "thread_id": "thread1", "message_id": "m1"},
    "room_mode": true
  }
}
```

`subject`, `username`, `display_name`, and `server_nick` are distinct claims. None is a canonical identity by itself. `conversation` is the delivery room key (`platform:space:channel[:thread]`), not the actor. Sessions may bind to `(workspace, persona, conversation)` while each message still carries the actual speaking user.

### 6. `chat_reaction`
Feedback-only reaction fact. It must never trigger a model turn and carries no command, approval, or control authority.

```json
{
  "type": "chat_reaction",
  "event_id": "evt_01J…",
  "natural_key": "chatreact:add:discord:…",
  "origin_class": "first_party",
  "sync_scope": "room",
  "metadata": {
    "schema": "agents-traces.chat-reaction/v1",
    "action": "add",
    "emoji": {"key": "👍", "unicode": "👍", "name": "thumbs up"},
    "actor": {"kind": "user", "provider": "discord", "subject": "111", "display_name": "Ada"},
    "target": {"platform_message_id": "m1", "event_id": "evt_01J…"},
    "conversation": "discord:g1:c1"
  }
}
```

Actions are `add`, `remove`, `remove_all`, `remove_emoji`, and `count`. Anonymous aggregate counts use an aggregate actor shape and have zero authority. `natural_key` includes the action so repeated delivery of the same action dedupes, while a later legitimate remove/add transition remains a new fact.

### 7. `chat_delivery`
Durable correlation between one run/session and outbound platform message ids.

```json
{
  "type": "chat_delivery",
  "event_id": "evt_01J…",
  "natural_key": "chatdelivery:discord:…",
  "origin_class": "first_party",
  "sync_scope": "room",
  "metadata": {
    "schema": "agents-traces.chat-delivery/v1",
    "actor": {"kind": "agent", "provider": "klanker", "subject": "default"},
    "platform_message_ids": ["out-1", "out-2"],
    "delivery": {"run_id": "run-1", "part_count": 2},
    "conversation": "discord:g1:c1"
  }
}
```

### 8. `session_start` & `session_end`
Demarcate run boundaries.
```json
{"ts": "2026-08-20T03:15:00Z", "session": "s-8f92a", "type": "session_start", "model": "gemini-3.7-flash"}
{"ts": "2026-08-20T03:15:35Z", "session": "s-8f92a", "type": "session_end"}
```

### 9. Replication envelope
`agents-sync.opdist` v2 carries an `op="events"` envelope of typed first-party rows. The sender filters with `agents_traces.replication.syncable_event`; the receiver restores with `replicated_event` / `append_replicated_event`.

```json
{
  "v": 2,
  "actor": "nodeA",
  "seq": 17,
  "hlc": "2026-08-20T03:15:22Z",
  "op": "events",
  "events": [{"ts": "...", "session": "ses_room", "type": "chat_reaction", "origin_class": "first_party", "sync_scope": "room", "event_id": "evt_01J…"}]
}
```

Fail-closed rules: `sync_scope` must be `workspace` or `room`, `origin_class` must remain `first_party`, and every row needs `event_id` or `natural_key`. Replication sets `transport="replicated"` and never rewrites provenance. The durable receiver dedupes by `event_id`, falling back to `natural_key`.

---

## Retained content

Message text, tool `result`, `error`, and `stack` stay inline while they are at most 20,000 characters. Above that, the JSONL field keeps a 20,000-character prefix and the full UTF-8 body is stored at `content/<sha256[:2]>/<sha256>`.

The matching metadata keys (prefix `result_`, `error_`, or `stack_` for those fields; no prefix for `metadata.content`):

| Key | Meaning |
|---|---|
| `sha256` | SHA-256 hex of the full text |
| `digest` | First 12 hex characters. This is the `<ref digest>` value |
| `chars` | Original length in Unicode code points |
| `truncated` | `true` when the JSONL field is only the prefix |

Prompt previews that do not fit carry the same facts: `<ref digest="…" sha256="…" chars="…" truncated="1"/>`. That marker is an address. It is not a summary of the missing text.

`read_content(session, digest, offset=0, limit=None)` loads the body for that session, checks the digest against the full bytes, then returns the character window. `offset` and `limit` are code-point indexes. A mismatch raises `DigestMismatchError`. Lines written by older versions are still readable: the call returns the text that was actually stored and checks the digest against those bytes. Characters dropped before this layout existed are not recoverable.

---

## Redaction

`TraceStore.append` redacts secrets before it writes the JSONL line or a content blob. Surrounding text stays. The removed value is `[redacted]`. Digests (`sha256`, `digest`, `chars`) are recomputed from the redacted text when those keys are already present and the field was not already truncated.

Built-in coverage:

- Token shapes with a stable vendor prefix (`sk-`, `ghp_`, `github_pat_`, `glpat-`, `xox[baprs]-`, `AKIA`/`ASIA`, `AIza`, `sk_live_`/`sk_test_`, `hf_`, `npm_`, `eyJ` JWTs, PEM private keys, and a few others of the same kind). A fixed-length prefix such as `ghp_` plus 36 letters is removed even with no digit. Variable-length prefixes still require a digit, so `sk-implementation-details` stays.
- `Authorization` and `Proxy-Authorization` values (`Bearer`, `Basic`, `Token`), and a long bare `Bearer` credential.
- `user:password@host` in URLs. The user and host stay.
- Assignments and JSON fields whose key is a secret name: `password`, `passwd`, `passphrase`, `pwd`, `secret`, `token`, `api_key`, `access_token`, `private_key`, `client_secret`, `authorization`, and the same name with a prefix (`x-api-key`, `aws_secret_access_key`). A secret key's value is replaced entirely, including nested fields. `authorization` is only removed when the value looks like a credential, so `authorization: enabled` stays.
- Uppercase environment assignments whose name marks the value secret. A component of `SECRET`, `PASSWORD`, `TOKEN`, `API_KEY`, `ACCESS_KEY`, or `PRIVATE_KEY` counts (`GITHUB_TOKEN`, `OPENAI_API_KEY`, `AWS_SECRET_ACCESS_KEY`), including a short value. `TOKEN_COUNT` and `MAX_TOKENS` do not. A bare `TOKEN` does not. The same words in lowercase follow the key rules above (`api_key=example` stays; `"api_key": "example"` does not).
- An unquoted value that is one ordinary dictionary word is kept, so `password: use a manager` stays. `password: hunter2` and `pwd=abc` are still removed.

Free-text passwords that are not an assignment, header, env value, or known token shape are left as written.

Extra patterns are regular expressions; the whole match is replaced. Pass them to `TraceStore(..., extra_patterns=[...])` or `configure_redaction(extra_patterns=[...])`. `AGENTS_TRACE_REDACT_EXTRA` is a JSON array of strings, read when an event is written. A pattern that does not compile, passed to the store or `configure_redaction`, raises `ValueError` and the message does not include the pattern. Patterns from the environment that do not compile are skipped. A pattern is also skipped, and not logged, when it is longer than 200 characters, nests a quantifier, quantifies an alternation (`(a|aa)+`), repeats an unbounded `.*` or `.+`, or matches the empty string. Extra patterns are applied to the whole text in 8192-character windows that overlap by 4096 characters. A match that reaches a window edge is completed with `pattern.match` on the full text, so a token longer than the overlap is still replaced in full. One span is kept per start. If the `regex` package is installed, each window has a timeout; otherwise the stdlib `re` engine is used and has none. `AGENTS_TRACE_REDACT=0` disables the default redactor. `TraceStore(..., redact=False)` disables it for that store.

Lines already on disk are not rewritten.
