# Arni context-budget incident — 2026-12-02

## Incident and confidence

Production worker (base `5ddf9ac60ce5bbb0700e5c6dfb266af53fedb961`) reported
`CoachAIConfigurationError` on two direct requests at 20:19 and 20:20 UTC on
2026-12-01. The ledger recorded a settled, valid-JSON assessment before each
failure (5,940 and 6,167 input tokens respectively), without a generation
operation. The original rejected payload was not retained, so its exact size
cannot be reconstructed from those observations alone.

A synthetic Russian-language case using the actual gateway, engine, source
selection ceiling and configured input bound reproduced the same error on the
unmodified base. No live provider or real participant content was used.

## Bounded fix

- Keep the existing conservative serialized-UTF-8 input accounting bound,
  priced-model configuration, reservation and reconciliation checks unchanged.
  This is a conservative upper bound, not an actual provider token count.
- Size the fully serialized candidate locally, before reserving or calling AI.
  On a size error only, remove lower-priority authorized historical evidence
  until the original bound fits; retain the current direct request. Remove
  dependent memory cards and dialogue turns along with their source.
- For a longitudinal review, prefer in-window sources and preserve time
  endpoints as long as possible. Update selection coverage and disclose trimming.
- Reauthorize the sources actually used across all paid phases. Earlier-phase
  evidence stays in final provenance even if omitted in a subsequent phase.
  Validate model references and exact quotes against the evidence of that phase.
- Preserve duplicate-experiment checks, final publication guards, archive,
  observe mode, operation identity, and existing safety refusals.
- Emit bounded numeric context-fit/rejection diagnostics (no bodies, participant
  IDs, credentials, or source identifiers). No hidden provider retry.

Synthetic reproduction with max input 272000: the compact generation candidate
had an upper bound of 358512, 28 sources and 4 dialogue turns; fitted candidate
271212, 19 sources and 4 dialogue turns. Both simulated paid phases completed.

## Validation

- Before fix: new regression failed with `CoachAIConfigurationError` (expected).
- After fix: 9 new tests; full available `tests_v2` suite 1476 passed, 332 skipped,
  0 failed on Python 3.12.13.
- `python -c 'import app_v2'`, py_compile changed runtime modules,
  and `git diff --check` passed.
- PostgreSQL integration tests were not run against a live test database:
  no isolated test database or local Docker daemon was available. No production
  database was used for tests. The draft must not be interpreted as a full
  integration or deployment approval.
- The production branch remains unchanged. No database migration or Railway
  configuration change is included.

## Release gate

Run the PostgreSQL suite in an isolated synthetic test environment, then approve
the exact candidate SHA for the normal Arni rollout. Validate the worker on a
new, authorized long-context request and inspect the bounded context-fit and
decision events plus the settled assessment/generation ledger. Do not replay old
participant messages automatically.
