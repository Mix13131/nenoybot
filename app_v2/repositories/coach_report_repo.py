"""Read-only same-author report selection and exact proof reauthorization.

The one-way policy is supplied by the admitted worker, never by AI or a
participant-provided ID. Existing general archive/Personal retrieval is
unchanged. This repository creates no new grants or persistent memory.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from app_v2.domain.coach import SourceProof
from app_v2.domain.coach_reports import CrossTopicReportPolicy, ReportWindow
from app_v2.repositories.source_archive_repo import ArchiveSource, _SOURCE_COLUMNS


_REPORT_ROWS = """FROM source_archive_revisions r
    JOIN source_archive_messages m ON m.chat_id=r.chat_id
      AND m.telegram_message_id=r.telegram_message_id AND m.latest_source_id=r.source_id
    JOIN source_archive_consents c ON c.chat_id=r.chat_id
      AND c.message_thread_id=r.message_thread_id AND c.author_user_id=r.author_user_id
    JOIN source_archive_scopes s ON s.chat_id=r.chat_id AND s.message_thread_id=r.message_thread_id
    WHERE r.chat_id=%s AND r.message_thread_id=%s AND r.author_user_id=%s
      AND s.enabled AND c.retain_source AND c.historical_inference
      AND c.direct_request_group_reply AND NOT m.is_deleted AND r.source_status='active'
      AND r.occurred_at >= GREATEST(s.activated_at,c.retain_since)
      AND NOT r.contains_external_content AND r.source_origin='telegram_update'
      AND r.content_kind IN ('text','rich_message') AND r.body_coverage='full'
      AND r.available_text IS NOT NULL AND r.checksum IS NOT NULL"""


@dataclass(frozen=True)
class ReportSelection:
    sources: tuple[ArchiveSource, ...]
    eligible_count: int


class CoachReportRepository:
    def __init__(self, conn, policy: CrossTopicReportPolicy):
        if not isinstance(policy, CrossTopicReportPolicy):
            raise ValueError('Explicit one-way report policy required')
        self.conn, self.policy = conn, policy

    def _key(self, author: int):
        if type(author) is not int or author <= 0:
            raise ValueError('An authenticated author is required')
        return self.policy.chat_id, self.policy.source_topic_id, author

    def select(self, author: int, window: ReportWindow) -> ReportSelection:
        if not isinstance(window, ReportWindow) or not 1 <= window.limit <= 12 or window.since >= window.until:
            raise ValueError('A bounded report window is required')
        base = _REPORT_ROWS + ' AND r.occurred_at >= %s AND r.occurred_at < %s'
        params = (*self._key(author), window.since, window.until)
        count = self.conn.execute('SELECT COUNT(*) ' + base, params).fetchone()[0]
        rows = self.conn.execute('SELECT ' + _SOURCE_COLUMNS + ' ' + base
            + ' ORDER BY r.occurred_at DESC,r.telegram_message_id DESC LIMIT %s',
            (*params, window.limit)).fetchall()
        return ReportSelection(tuple(ArchiveSource(*row) for row in rows), int(count))

    def lock_author(self, author: int) -> bool:
        # Called inside the destination author lock transaction, before the
        # outbox row lock. Source edits, revocations and scope changes serialize
        # with this lock; hold it through the short Telegram send.
        scope = self.conn.execute(
            "SELECT enabled FROM source_archive_scopes WHERE chat_id=%s AND message_thread_id=%s FOR SHARE",
            self._key(author)[:2]).fetchone()
        if not scope or not scope[0]:
            return False
        row = self.conn.execute(
            "SELECT retain_source,historical_inference,direct_request_group_reply "
            "FROM source_archive_consents WHERE chat_id=%s AND message_thread_id=%s AND author_user_id=%s FOR UPDATE",
            self._key(author)).fetchone()
        return bool(row and all(row))

    def valid(self, author: int, proofs, *, window: ReportWindow | None = None) -> bool:
        if (not proofs or len(proofs) > 12
                or any(not isinstance(p, SourceProof) or not self.policy.is_source_id(p.source_id)
                       or not isinstance(p.checksum, str) or not re.fullmatch(r"[a-f0-9]{64}", p.checksum)
                       or type(p.access_version) is not int or p.access_version <= 0 for p in proofs)
                or len({p.source_id for p in proofs}) != len(proofs)):
            return False
        base = _REPORT_ROWS + ' AND r.source_id=ANY(%s)'
        params = (*self._key(author), [p.source_id for p in proofs])
        if window is not None:
            if len(proofs) > window.limit:
                return False
            base += ' AND r.occurred_at >= %s AND r.occurred_at < %s'
            params += (window.since, window.until)
        rows = self.conn.execute('SELECT r.source_id,r.checksum,c.version ' + base, params).fetchall()
        actual = {row[0]: (row[1], row[2]) for row in rows}
        return all(actual.get(p.source_id) == (p.checksum, p.access_version) for p in proofs)
