# Arni incoming Rich Messages — issue #176

Base: production candidate a16be4b4 (Conversation Governor), not legacy main.
Contract: Telegram Bot API 10.5, RichText and RichBlock (22 Nov 2026).
No deployment, real payloads, permissions changes, live provider, history import
or database schema changes. The generic non-coach routing adapter stays unchanged
by default. The shared archive projection is deterministic and independent of AI.

- Heading, paragraph, footer, pre, nested formatted text, lists, tables, details,
  custom emoji alternative text, math, link labels and mention identity.
- Preserve block order, labels, cell boundaries, raw Telegram identity and
  revision. Full coverage means captured textual projection only, not rendering.
  Temporary routing view uses UTF-16 mention offsets; original update unchanged.
- Partial coverage for known embedded media/buttons; capture available captions
  without downloading bytes or using actions. No direct/control queue for partial.
- Unknown/malformed/oversized input returns unavailable, never a truncated command.
  Bound 32 nested levels, 8192 visited nodes and 65536 UTF-16 units.
- Quotations and credits retain the existing external-source guard; never
  evidence of the participant's own facts. Unknown payloads do not get inferred
  by arbitrary field traversal. No changes to opt-out, replay or source guards.
- Existing historical Desktop export has a different schema and is unchanged.

Verification: 265 focused synthetic unit checks, including original archive,
governor, controls and admission tests; 2 added synthetic PostgreSQL 16
integration checks (two distinct authors and exact source proofs; partial,
external and unsupported bodies remain passive). Full regression gate required
before rollout. All data generated for tests; actual live Telegram payload
and provider behavior still require group acceptance.

After deployment test a new ordinary and rich report in the existing reports
topic. Compare archived text, topic, coverage and author, then ask for analysis.
Cross-topic retrieval is a separate task, not granted by this change.
Previously discarded rich bodies cannot be reconstructed from their checksums.

