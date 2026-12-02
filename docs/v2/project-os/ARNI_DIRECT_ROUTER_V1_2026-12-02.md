# Arni direct dialogue router V1 — 2026-12-02

## Objective and boundary

Production PR #173 fixed one recoverable generation validation error, but
ordinary direct replies still used assessment + full historical retrieval +
generation. For a short real follow-up on 2026-12-02 the ledger showed 22,685
input tokens across two operations. The architecture must choose work according
to semantic intent instead of forcing the entire analytical pipeline.

This stage changes direct text requests only. Existing explicit reports,
automatic reports, indexing, track/weekly reviews and public web search
keep their existing paths. No webhook LLM, queue migration, new database,
model change, message quota, spending cap or replay.

## Flow

1. Archive, consent, membership, job and source guards remain unchanged.
2. Public web requests stay on the existing isolated web path.
3. Explicit report/history-analysis requests bypass the router and keep the
   established two phases.
4. Other direct requests get a single structured first pass with the current
   message and compact, authorized recent dialogue. DIALOGUE includes a
   complete ordinary response. ANALYSIS includes validated assessment and
   search terms; it is reused for full archive retrieval and generation, so
   normal escalation is still two calls, not three.
5. The ordinary route cannot create new derived facts, behavioral hypotheses
   or experiments. Recent assistant text is not a user fact; prior assistant
   source proofs remain local dependencies even when their full text is not
   retransmitted to the model. The context byte budget applies to recent
   additions, not the archive or number of user messages.
6. Structural/reference errors on an allowlist can fall back to the existing
   assessment; privacy/risk/provider failures cannot. The monetary ledger
   and final guarded outbox remain the only delivery path.

COACH_DIRECT_ROUTER_ENABLED=0 is the default and rollback switch. Do not
activate until explicit rollout approval. V1 keeps direct-response semantics
rather than changing when the bot may enter a group conversation.

## Verification

18 new synthetic tests cover one-operation dialogue, semantic escalation,
explicit analysis, compact source proofs, revocation after AI, no fabricated
refs, bounded fallback, risk/transport failures, transient input, switch
and unchanged existing modes. The real gateway is exercised with a fake
provider and ledger double. Local v2 suite: 1500 passed, 332 skipped,
0 failed. PostgreSQL CI remains a release gate; synthetic tests do not
establish live classification quality.

## Acceptance and measurement

- Before enabling: full isolated PostgreSQL suite, inspect live-provider
  classification on synthetic ordinary replies, ambiguous follow-ups and
  explicit analysis; no participant data.
- Pilot: compare actual direct_route versus historical analysis, input/output
  usage, latency, success, corrective fallbacks, and meaningful human feedback.
  Targets, not measured promises: one paid operation for ordinary dialogue;
  two for ordinary deep analysis; zero wrong-source deliveries.
- Observe missed/incorrect analysis intents and unnecessary escalations.
  Keep archive and opt-out semantics independent. Roll back via flag on
  confirmed regression. Keep automatic participation and longitudinal
  analysis unchanged until separately evaluated.
