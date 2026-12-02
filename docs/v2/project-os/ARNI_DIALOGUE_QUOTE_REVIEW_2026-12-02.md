# Arni dialogue quote validation incident — 2026-12-02

## Confirmed production evidence

On release 8f99b38b2838cb10cc6c33b160b75ab08a3817ed:
- 07:38:31 UTC: generation context fit 448844 -> 271536 conservative bound;
  at 07:38:51 the direct request produced source_backed_decision (RESPOND).
- 07:41:32 UTC: generation context fit 465368 -> 198872; at 07:41:40 the direct
  request failed with fact_is_not_an_exact_source_quote.
- The previous context-budget fix works. The exact rejected quotation was
  deliberately not logged; do not claim to know its original text.

The strict exact-source validator is correct to reject a misquote. The defect
is that the generation-review allowlist did not contain this recoverable
output error; a routine follow-up could receive a generic failure notice.

## Bounded change

- Explain in the dialogue prompt that an ordinary reply is not necessarily a
  new analysis task, and an appropriate conversational response need not
  manufacture facts or experiments. Empty facts/hypotheses/refs are permitted
  only where there are no historical assertions requiring evidence.
- Allow the existing single fresh generation_review operation for exact-quote
  mismatch in direct/auto_report, using the existing durable reservation.
- Give explicit corrective instructions: exact substring from sources, no
  assistant statements or memory paraphrases treated as user quotations.
- Log the allowlisted review reason, mode, and event only (no participant IDs
  or private text).
- Keep strict validation of every candidate, privacy and source rechecks,
  context fit, previous phase provenance, operation identity and budget mode.
  Persistent errors still fail closed. No retry loop, no new fallback prose
  bypassing the validator. Assessment and longitudinal review policy unchanged.

## Tests

Six synthetic regression cases (initial wrong quote, valid conversational
review, persistent invalid quote, revoked source, risk flag, large context)
cover the fresh operation and strict publication checks. The old code failed
five of these expectations; the fixed code passes all six.
Local targeted suite: 165 passed, 4 skipped.
Local full v2 suite: 1482 passed, 332 skipped, 0 failed.
Isolated PostgreSQL CI is the next release gate. No production data was used
in synthetic tests and no paid live provider requests were made.

The repair is prepared against the live release, not deployed automatically.
A natural new follow-up in Telegram is required for live acceptance.
