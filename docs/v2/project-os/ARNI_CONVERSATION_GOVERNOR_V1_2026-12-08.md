# Arni Conversation Governor V1 — scoped pilot candidate, 2026-12-08

## Purpose and boundaries

Reduce unsolicited interruptions and Telegram message fragmentation, without
new agents, models, personal profiling, scheduler, historical import, topic
creation, permission changes, or cross-topic evidence. Base: the deployed
worker release 271ee3db0cdfd43b6e8467972a132b9f07c1efe8 (PR #173).
The unfinished direct router (#174), media stabilization (#175) and Rich
Message normalization (#176) remain separate. This patch does not change
the old engine's number of paid operations; its own governor/packing is
deterministic and adds no AI call.

## Exact policy

- Off by default. Explicit single group, per-topic configuration. Other
  groups and all legacy behavior unchanged.
- `observe` is the fallback within the chosen group: capture as previously
  authorized, no automatic reply. Reports, materials, gallery use this mode.
- `balanced` is a conservative V1 pilot: explicit open invitation to the
  group only. Mere length, reports, reflections, shares or mentions of a bot
  are not invitations. Wait 12 seconds before claiming an automatic job;
  any newer received message in the exact topic supersedes it before AI
  or publication. Direct requests bypass this delay. No conversational
  quota is added.
- `dialogue` is an explicitly designated room: substantive natural turns
  may be treated as direct requests without the bot's name. Other addressees,
  human replies, acknowledgments, link-only posts and closures stay passive.
  This is a shared room, not a private chat. It does NOT retrieve reports
  from other topics. Existing consent and provenance rules still apply.
- Explicit vocative/mention or reply to this bot routes to direct unless
  a clear closure/decline applies. A clear vocative can ask the bot even
  inside a human reply. Uncertain addressed turns prefer silence.
- Closed turn: no new AI job; cancel unsent parts of the same delivered
  bundle only when the closing reply is bound to the same author/topic.
  No global cancellation, no change to permanent permissions.
- Media extraction remains independently authorized; no unsolicited
  response from derived material. A direct caption or recognized explicit
  spoken address can still request help. The earlier video speech routing
  and transcription defects are NOT fixed by this branch.
- Ordinary direct and automatic answer parts are combined if the exact
  combined text fits 4096 UTF-16 units. Preserve order and source proofs,
  remap experiment links to the combined part; no truncation. Large
  responses retain existing splitting; track/review and controls unchanged.
- Receipts, reasons and aggregate decision logs have no new private fields.
  A concurrent incoming event after the final check cannot retract a
  Telegram send already in flight; this limitation remains.

## Activation variables (illustrative names, never real identifiers in Git)

Both arni-web and arni-worker must use the same verified candidate and values.
`COACH_GOVERNOR_CHAT_ID`: exact negative existing test group ID.
`COACH_GOVERNOR_START_EPOCH`: positive UTC epoch-second cutover boundary,
required with group. Auto reports admitted/created before this boundary
cannot be sent in the governed group. Choose boundary as part of approved
cutover; no replay. Inspect/drain pending legacy direct jobs and outputs
before activation, not via a destructive DB cleanup.
`COACH_GOVERNOR_BALANCED_TOPIC_IDS`: comma-separated allowed chat topics.
`COACH_GOVERNOR_DIALOGUE_TOPIC_IDS`: distinct explicitly designated topics.
All other topics in the exact group observe. Empty group means feature off.
No environment change in this PR.

## Acceptance

- Synthetic two-author intake, exact group/topic, addressed and human reply,
  forum root, text mentions, closure, new question after thanks/refusal,
  media direct/observe, config rejection and compaction.
- PostgreSQL lifecycle: capture independent of job, direct replies from
  both authors, grace and new-receipt cancellation, post-AI send check,
  sibling topic isolation, same-author closure tail and pre-cutover output.
- Exact-SHA isolated Python 3.12/PostgreSQL 16 suite and code review.
- No production merge/deploy or changes to the unrelated staged router patch.
  Before real UAT verify currently live web/worker version, exact scope,
  queue boundary, consistent release/config, rollback and review.
- Proposed UAT: no unsolicited interruptions of human-to-human conversation;
  >=95% ordinary answers single bubble; every permitted direct request a
  response or diagnosed terminal outcome; no repeated response after closure.
  Seven-day observation is a proposed pilot after separate approval, not
  an already achieved product result.

The narrow invitation policy intentionally does not implement autonomous
historical insight suggestions, persistent implicit dialogue sessions in
shared chat, per-person UI modes or cross-topic reading. Those need
evidence of user acceptance and separate scoped decisions. Prefer a
conservative pilot to increasing the same broad length trigger again.
