# Arni autonomous-dialogue postmortem — 29 Nov 2026

## Production evidence (UTC)
From Railway Nov 27 06:00 to Nov 29 11:30:
- Both bot services online and healthy; webhook POSTs returned 200.
- 19 structured intake decisions after the 27 Nov rollout, only 2 were routed to `auto_report`. Remaining messages were passive, edits, media/external or non-text; this telemetry is aggregate by route and contains no message bodies.
- Nov 27 17:31:22 `auto_report` → `SILENCE`, reason `model_flagged_sensitive_content`, one paid `assessment` operation that day.
- Nov 28 22:49:47 `auto_report` → `SILENCE`, reason `first_time_requires_explicit_self_report`, two paid model operations that day (assessment + response).
- No additional Telegram send confirmed: total `sent=21` remained unchanged. Archive continued to accumulate source text (98 → 112).
- Nov 29 current day had no billed AI activity at the inspected time.

## Root causes
1. Intake keyword/length rule was too restrictive, even after its previous tuning.
2. A fallible model-produced `risk_flags` signal killed the entire assessment (before a second independent classification).
3. A model-produced unsupported `first_time_claim` metadata flag could invalidate an otherwise useful result and skip publication.
4. Poor route diagnostics made it hard to distinguish passive ingestion from muted AI.

## Changes
- Long substantive standalone utterances (≥55 characters, ≥8 words) can reach AI even without one of the narrow keyword patterns. Human-to-human replies and short social reactions remain private to their conversation.
- A first-time/recurrence metadata flag without evidence is cleared **only if no unsupported public assertion of that kind appears in model text or hypotheses**, or when it occurs during internal extraction. Unsupported visible claims remain refused.
- One *independent paid* `assessment_review` is permitted after a `model_flagged_sensitive_content` classification in an unsolicited report. If the second review confirms the risk, publication stays blocked. Explicit sensitive message screening, consent/source reauthorization and all output safety checks remain.
- One *independent paid* `generation_review` is permitted after an unsupported first-time or recurrence assertion. It must pass the complete original source/reference, risk and output validation. No further retries.
- Intake logs distinguish `passive` from `edit`, `external`, `no_text` without logging message bodies or participant IDs.
- No quotas for ordinary helpful replies, no automatic replay of old reports, no changes to NeNoi services. New calls still pass the durable spending/operation-id ledger with `observe` mode.

## Acceptance
1. Source-backed new report, open question, meaningful standalone multi-sentence message.
2. Ordinary human replies/casual responses don't trigger unwanted coaching.
3. Strict refusal on persistent risk flags, forbidden personal data, privacy revocation or unsupported sources.
4. First-time and recurrent labels that are only erroneous metadata no longer destroy a grounded neutral answer.
5. An unsupported visible first-time/recurrent claim triggers one strict fresh re-generation, not unrestricted output or infinite retries.
6. Unit + real PostgreSQL regression, then Railway `arni-web` and `arni-worker` must both reach SUCCESS on the exact SHA. After rollout, inspect `coach_intake` and `coach_decision` events on naturally occurring messages. User should not need to resend reports.

## Known limitations
- On-demand initiative still needs a new incoming message event; bot is not yet a periodic proactive agent that wakes without Telegram input.
- Private Instagram/video/voice content is not automatically transcribed. Telegram `200` proves delivery to webhook, not that AI read media.
- Statistical and synthetic tests validate safety/mechanics, not that every unsolicited AI contribution will feel appropriate.
