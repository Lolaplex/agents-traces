---
type: belief
id: frag-replication-identity-is-event-not-envelope
provenance: multi-user chat architecture W5 — transport-level (actor, seq) dedupe cannot survive a crash between durable ingest and ack, and envelope retries must not multiply facts
ts: 2026-11-29
---

Belief: replication dedupe identity is the event's own `event_id`
(falling back to `natural_key`), never the transport envelope's
`(actor, seq)`. The envelope key collapses redelivery on the wire; only
the durable event key survives a crash between ingest and ack.

The receiver claims the event key in a small atomic index before
appending and releases it only if the append itself fails — so a
redelivered, re-broadcast, or crash-repeated row lands exactly once.
Validation is fail-closed in both directions: senders ship only
`origin_class="first_party"` rows with `sync_scope` in
`("workspace", "room")`; receivers restore `transport="replicated"`
without ever rewriting epistemic lineage.
