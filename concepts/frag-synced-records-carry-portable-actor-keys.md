---
type: belief
id: frag-synced-records-carry-portable-actor-keys
provenance: ~/.agents users.json audit — 29 session records referencing uids that exist in no registry, traced to SigmaNAS-minted handles crossing the sync boundary
ts: 2026-12-22
---

# Synced records carry portable actor keys, not local uids

A `u_` id is a host-local handle into that host's user plane — minted
lazily, meaningless anywhere else. The workspace session plane syncs
(`<ws>/personas/<persona>/sessions/`), so every `SessionRecord.user`
written on host A arrives on host B as a dangling reference to an
identity that was never registered there. The live store carried ~29
such orphans before this ruling: SigmaNAS sessions, plus synthetic test
rows, all reading as unknown-person.

The portable key already exists and is already in the wire format:
synced `msg:user` datoms carry the channel alias
(`telegram:8315191211`, `discord:530788100738252802`), not a uid. The
ruling: **any record that crosses a host boundary names its actor by
provider subject, member id, or DID — never by `u_…`.** `SessionRecord`
gained `actor` for exactly this; `user` remains the host-local uid,
resolved per host at read time.

Self-healing is designed in, not patched on: a synced record whose
`actor` carries a foreign alias re-binds it to a local uid on first
resolve (`_ensure_user` via `existing_actor`), and DM-session reuse
matches on `actor` as well as `user`, so a session minted on host A is
resumed — not forked — on host B.

Open edge: synthetic/test sessions (`ses_alpha`, `telegram-42`) with uids
in no registry and no recorded alias are unhealable by construction —
the fix prevents recurrence, it cannot resurrect history that never
carried the portable key.
