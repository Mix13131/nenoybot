# Arni Cross-Topic Reports V1 (pilot candidate)

The requested behavior is explicit analysis of one's own report written in
the group's reports topic, with an answer in the discussion topic. No new bot,
Telegram group, credentials, or automatic participation policy.

## Boundary

- The master router switch and its explicit group allowlist must both permit
  the group. A separate cross-topic feature switch defaults off.
- Exactly one configured (group, report source topic, discussion destination
  topic, IANA time zone) mapping. Both topics must be admitted by the normal
  configuration. No reverse, other-author, other-group or private chat access.
- V1 is intentionally limited to explicit direct requests for one's own
  singular report: today's, yesterday's, or latest in the last seven days.
  Today's/yesterday's window uses the request event time and the configured
  group calendar, not delayed processing time. No automatic cross-topic
  lookup, ambiguous short acceptance, plural report comparison or arbitrary
  date range. Local analysis and existing general router paths stay unchanged.
- Text only: newest eligible messages (up to 12 in a day, one for latest).
  No imported history, media contents or forwarded/external content. The
  model must distinguish report facts from ordinary messages. Neither absence
  of data nor a bounded selection is a claim of complete Telegram history.
- Require retention, historical inference and direct group reply permissions
  in both topics. The authenticated request supplies the explicit publication
  request; no additional grants are created. Before activation, notify the
  participants that this narrowly scoped request may use their own reports
  and that the answer is public in the group.
- Source ID, exact text citation, checksum, revision and current permission
  version are validated. Source scope activation cutoff is enforced.
  Never persist cross-topic conclusions as episodes, experiments or assistant
  dialogue memory. A new explicit report request is needed for V1; ordinary
  follow-up without one retains the old same-topic context.
- One paid generation for an explicit report with available evidence. No
  paid call when evidence is unavailable; return a neutral notice instead.
  Technical errors use existing direct request notices. Source/consent
  revocation remains a fail-closed silence, not a bypass.
- Dedicated report_reply outbox kind; source and destination permissions
  locked in order and rechecked through send. Migration 0021 scrubs unsent
  report_reply payloads on source edits/deletion, permission version changes,
  and source topic shutdown. No source body or real group ID in tests or docs.
  Already delivered Telegram messages cannot be retracted by the archive.

## Rollout, separately authorized

1. Confirm the test group and the two topic IDs from Telegram, plus group time
   zone. Do not copy real participant messages or IDs to GitHub.
2. First use the group-scoped router candidate alone (cross-topic switch off).
   Verify exact deployment, RD04/RD07, the five ordinary paths, delivery,
   operation count and actual model quality in the existing test group.
3. Independently review and run the cross-topic candidate with migration 0021
   on an isolated PostgreSQL. Only after approval, prepare the dedicated
   database using the established migration procedure and configure worker:
   COACH_CROSS_TOPIC_REPORTS_ENABLED, COACH_CROSS_TOPIC_REPORT_CHAT_ID,
   COACH_CROSS_TOPIC_REPORT_SOURCE_TOPIC_ID,
   COACH_CROSS_TOPIC_REPORT_DESTINATION_TOPIC_ID,
   COACH_CROSS_TOPIC_REPORT_TIMEZONE. No global access, no changes to other groups.
4. Send a new own-report message in the reports topic and ask about it from the
   discussion topic. Check correct source and author, date, delivery, no
   content leakage, and a neutral notice for unavailable data. Verify actual
   one-call ordinary dialogue remains unaffected.
5. Rollback: switch cross-topic off first and restart worker under the existing
   deployment procedure; any pending report_reply then fails closed. Master
   router off restores the older direct path. No migration down or archive
   mutation needed; the additive triggers only affect report_reply payloads.

No activation, deployment, production migration or live data processing is
authorized by preparation of this candidate. Synthetic tests establish
mechanics, not semantic quality of the actual AI.
