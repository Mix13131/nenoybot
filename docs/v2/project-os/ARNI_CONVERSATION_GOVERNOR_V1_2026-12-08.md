# Arni Conversation Governor V1 — one room, requests elsewhere (2026-12-08)

## Decision

The owner rejected role switching and unnecessary topic policies. Supersedes
the initial draft fa4e3fe of PR #177. One room for conversation; everywhere
else the bot replies only when asked. No user-facing modes, no group-wide
open-invitation initiative, no grace period or arbitrary text-length rule.
No new agents or paid model stages. Independent review of a19124d found five
issues: incidental bot mentions, human alias identity overriding controls, old
direct queues, closing thanks, and experiment selection after compaction. These
are addressed in the follow-up candidate with exact regression tests.

Base: 271ee3db0cdfd43b6e8467972a132b9f07c1efe8 (PR #173).
The unfinished direct router (#174), media stabilization (#175) and
Rich Message normalization (#176) remain separate.

## Behavior

- Candidate disabled until the single exact room pair is configured.
- The designated room accepts text, short follow-ups, greetings, and supported
  media without a mention. Existing permission and source guards still apply.
  A group member addressing another member or replying to a human is not
  automatically asking Arni. Unknown non-topic reply target is protected.
- Everywhere else (including other admitted groups, even with matching topic
  numbers), only a clear vocative, bot mention with a request, or reply to
  the bot starts ordinary dialogue. Open questions to all people, reports,
  links, reflections and ordinary discussion do not start unsolicited replies.
- Clear closure/decline does not launch a new response. A new request in the
  same message may continue. An author may cancel the unsent tail of their
  own delivered answer by replying with a closing turn. The message and
  author/topic checks remain exact. No permanent permission change from
  ordinary "продолжай" or "стоп"; explicit privacy controls are preserved.
- Archive capture stays independent from response routing. No new access,
  cross-topic or cross-group retrieval. The room is public to its group,
  not a personal confidential conversation. Existing media extraction remains
  subject to its own authorization. Fresh room media is marked direct at
  intake, not retroactively made direct by the worker based on location.
  Existing voice/audio address detection stays available; video speech and
  Rich Message limitations are not repaired by this change.
- Migration 0022 adds one boolean admission marker to existing intake receipts.
  Legacy receipts and old writers default to false. Governed workers reject
  unverified jobs (including direct), outputs and media before AI/send; no
  legacy queue replay. Verified current requests retain all source checks.
- Ordinary direct answer fragments are combined if the exact combined text
  fits 4096 UTF-16 units. Preserve order and dependencies, remap experiment
  links; no truncation. If separate answer parts contain distinct reply-selectable
  experiments, do not combine them. Large responses and historical reviews retain
  existing splitting.
- The Governor is deterministic and adds no AI call. It does not change the
  base Dialogue Engine's existing operation count or provider behavior.

## One-time operator configuration

Both services must use the same verified candidate and values:
- COACH_GOVERNOR_CHAT_ID: exact negative ID of the group containing the room.
- COACH_GOVERNOR_ROOM_TOPIC_ID: exact positive ID of the one room.
Both are required together. An incomplete/obsolete configuration is rejected.
All other admitted chat/topic pairs are request-only. No settings per topic,
per person, or group beyond selecting the one room. No real IDs in Git.
Old draft epoch/balanced/dialogue-list variables must be absent.
Before cutover, inspect empty queues and dedicated database identity. Apply additive
migration 0022 only through approved dedicated coach preparation. The old schema
writer remains compatible (default false). Roll out the new worker first and
verify old worker is stopped before switching web to prevent mixed-version sends;
new worker rejects any legacy receipt during the short transition. Then deploy
matching web and verify both services/config. No replay; direct requests during
transition may need to be resent. Do not apply the unrelated staged router patch.
Do not destructively clear the database. Review exact scope and rollback.
Because request-only applies across all admitted groups when enabled,
activation requires explicit approval of that scope.

## Verification and release

- Synthetic address/closure/short-turn/media tests, exact room tuple and
  other group with the same topic number, rejected legacy variables,
  preserve permission controls and source proofs.
- PostgreSQL tests: two authors, archive independently of routing,
  no open-invitation jobs, room short continuations without consent changes,
  room media without caption, old automatic jobs and outputs cancelled,
  same-author closure tail, joined-groups routing and same topic ID isolation.
- Run isolated exact-SHA CI, obtain independent review, verify live candidate
  and scope before real Telegram UAT. This PR does not create the room,
  change production permissions, deploy, send messages, or import old content.
- Remaining limitations: no cross-topic source retrieval, no full Rich
  Message normalization, no fix to earlier video/transcription bugs; no
  guarantee of real-model response quality from synthetic CI.
