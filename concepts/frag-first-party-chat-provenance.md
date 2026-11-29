---
type: belief
id: frag-first-party-chat-provenance
provenance: multi-user chat architecture W1 — room identity collapsed into numeric chat ids made actor, delivery target, and epistemic lineage indistinguishable
ts: 2026-11-29
---

Belief: a chat room is not a user, and replication transport is not
epistemic origin. First-party chat traces must carry both distinctions
explicitly or every later projection will invent them incorrectly.

`ConversationRef` names the delivery room (`platform:space:channel[:thread]`).
The actor names who spoke. Sessions may bind to a shared conversation while
each message still binds the real canonical human. A numeric platform id is
only valid inside its platform-scoped conversation key; it is never a global
user or job key.

`origin_class` records epistemic lineage (`first_party`, `foreign_ingest`,
or `derived`). `transport` records how the local row arrived (`local` or
`replicated`). A replicated first-party fact remains first-party; only a
historical import is foreign ingest, and only a read projection is derived.
`sync_scope` stays fail-closed: absent or `none` must never cross hosts.
