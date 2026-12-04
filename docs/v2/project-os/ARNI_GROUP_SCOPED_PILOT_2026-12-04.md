# Arni group-scoped direct router pilot

Base: f227a75d960cd2e7abd5941b8fd5bf1156899d8b. Existing Telegram test group
is the intended pilot, not a new bot or separate Telegram environment.

- Master COACH_DIRECT_ROUTER_ENABLED defaults to 0.
- COACH_DIRECT_ROUTER_CHAT_IDS is an explicit negative-ID allowlist; empty
  means no group is enabled even if the master switch is on.
- The worker decides per admitted (group, topic); admission, existing
  joined_groups policy, other groups and automatic modes are unchanged.
- IDs must be obtained from the confirmed test group, never guessed or
  committed. No real group data is used in repository tests.
- Rollback: set master switch to 0; the old direct path resumes after a
  normal controlled worker restart. Do not edit bot membership or archive.
- Before a live pilot: verify the exact group, intended current deployment,
  independent review, participant awareness, and explicit rollout decision.
  Observe route, operations, source failures, latency and delivery without
  copying participant text to GitHub. Stop on permission/source regression.
