"""Durable per-author media extraction, without storing Telegram file bytes.

All SQL is scoped by group/topic/author and original immutable source checksum.
Metadata is bounded; derived text is scrubbed by the existing source forget path.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import re
from uuid import uuid4

from app_v2.domain.source_archive import ArchiveMessage

_KINDS = frozenset({"voice", "audio", "photo", "document", "video", "video_note"})
_EXT = frozenset({"pending", "processing"})
_MAX_FILE_ID = 2048
_MAX_TEXT = 4000
_MAX_LIFETIME = timedelta(hours=24)


VIDEO_AUDIO_OUTCOMES = frozenset({
    "video_audio_not_extracted", "video_speech_empty",
    "transcription_provider_unavailable", "transcription_budget_unavailable",
    "transcription_usage_outside_bound", "audio_duration_unsupported",
    "unsupported_audio", "media_too_large", "video_transcription_failed",
})


@dataclass(frozen=True)
class MediaTask:
    source_id: str
    checksum: str
    chat_id: int
    message_thread_id: int
    author_user_id: int
    telegram_message_id: int
    telegram_update_id: int
    kind: str
    file_id: str = field(repr=False)
    file_size: int | None = None
    details: dict = field(default_factory=dict, repr=False)
    caption: str | None = field(default=None, repr=False)
    direct: bool = False
    reply_to_human: bool = False
    lease_token: str = field(default="", repr=False)


def _metadata(normalized, kind: str) -> dict:
    message = normalized.message
    item = message.get(kind)
    if kind == "photo":
        photos = message.get("photo")
        item = photos[-1] if isinstance(photos, list) and photos else None
    if not isinstance(item, dict):
        return {}
    result = {}
    for name in ("duration", "width", "height"):
        value = item.get(name)
        if type(value) is int and 0 <= value <= 36000:
            result[name] = value
    mime = item.get("mime_type")
    if isinstance(mime, str) and 0 < len(mime) <= 100 and re.fullmatch(r"[a-zA-Z0-9.+-]+/[a-zA-Z0-9.+-]+", mime):
        result["mime_type"] = mime
    filename = item.get("file_name")
    if isinstance(filename, str) and 0 < len(filename) <= 130 and re.fullmatch(r"[^\x00-\x1f/\\]+", filename):
        result["file_name"] = filename
    thumb = item.get("thumbnail")
    if isinstance(thumb, dict):
        thumb_id = thumb.get("file_id")
        if isinstance(thumb_id, str) and 0 < len(thumb_id) <= _MAX_FILE_ID:
            result["thumbnail_file_id"] = thumb_id
    return result


class CoachMediaRepository:
    def __init__(self, conn, *, chat_id: int, message_thread_id: int):
        self.conn = conn
        self.chat_id, self.message_thread_id = chat_id, message_thread_id

    def enqueue(self, message: ArchiveMessage, *, source_id: str, checksum: str,
                normalized, addressed: bool, reply_to_human: bool) -> bool:
        """Called inside the same transaction as source capture, before ACK."""
        if message.content_kind not in _KINDS or message.is_edited or message.contains_external_content:
            return False
        if (message.chat_id, message.message_thread_id) != (self.chat_id, self.message_thread_id):
            return False
        file_id = message.media_reference.get("file_id")
        if not isinstance(file_id, str) or not 0 < len(file_id) <= _MAX_FILE_ID:
            return False
        if not re.fullmatch("[0-9a-f]{64}", checksum or ""):
            return False
        meta = _metadata(normalized, message.content_kind)
        text = message.available_text
        row = self.conn.execute(
            """INSERT INTO coach_media_jobs (
                source_id,source_checksum,telegram_update_id,chat_id,message_thread_id,
                author_user_id,telegram_message_id,content_kind,file_id,file_size,media_details,
                caption,is_direct,reply_to_human)
               SELECT %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s
               WHERE EXISTS (
                 SELECT 1 FROM source_archive_revisions r
                 JOIN source_archive_messages m USING(chat_id,telegram_message_id)
                 JOIN source_archive_consents c ON c.chat_id=r.chat_id
                   AND c.message_thread_id=r.message_thread_id AND c.author_user_id=r.author_user_id
                 JOIN source_archive_scopes s ON s.chat_id=r.chat_id
                   AND s.message_thread_id=r.message_thread_id
                 WHERE r.source_id=%s AND r.checksum=%s AND r.source_status='active'
                   AND m.latest_source_id=r.source_id AND NOT m.is_deleted
                   AND r.chat_id=%s AND r.message_thread_id=%s AND r.author_user_id=%s
                   AND c.retain_source AND c.historical_inference AND s.enabled
               )
               ON CONFLICT DO NOTHING RETURNING source_id""",
            (source_id,checksum,message.telegram_update_id,self.chat_id,self.message_thread_id,
             message.author_user_id,message.telegram_message_id,message.content_kind,file_id,
             message.media_reference.get("file_size"),json.dumps(meta),text,
             addressed,reply_to_human,
             source_id,checksum,self.chat_id,self.message_thread_id,message.author_user_id),
        ).fetchone()
        return bool(row)

    def cancel_previous(self, message: ArchiveMessage, *, newest_source_id: str | None) -> int:
        """Scrub any older derived media once a newer edit supersedes its source."""
        if newest_source_id is None:
            return 0
        return self.conn.execute(
            """UPDATE coach_media_jobs SET extracted_text=NULL,file_id=NULL,caption=NULL,
                   media_details='{}'::jsonb,status='cancelled',lease_token=NULL,lease_until=NULL,
                   reason='superseded',finished_at=CURRENT_TIMESTAMP
               WHERE chat_id=%s AND message_thread_id=%s AND telegram_message_id=%s
                 AND author_user_id=%s AND source_id<>%s AND status<>'cancelled'""",
            (message.chat_id,message.message_thread_id,message.telegram_message_id,
             message.author_user_id,newest_source_id),
        ).rowcount

    def claim(self) -> MediaTask | None:
        """At most one attempt per source; a crashed paid attempt is not replayed."""
        with self.conn.transaction():
            # Expired/uncertain processing must not execute a second paid request.
            self.conn.execute(
                """UPDATE coach_media_jobs SET status='failed',reason='processing_expired',
                       file_id=NULL,caption=NULL,media_details='{}'::jsonb,lease_token=NULL,
                       lease_until=NULL,finished_at=CURRENT_TIMESTAMP
                   WHERE chat_id=%s AND message_thread_id=%s AND
                     ((status='pending' AND created_at<CURRENT_TIMESTAMP-INTERVAL '24 hours')
                      OR (status='processing' AND lease_until<CURRENT_TIMESTAMP))""",
                (self.chat_id, self.message_thread_id),
            )
            row = self.conn.execute(
                """SELECT source_id,source_checksum,chat_id,message_thread_id,author_user_id,
                          telegram_message_id,telegram_update_id,content_kind,file_id,file_size,
                          media_details,caption,is_direct,reply_to_human
                   FROM coach_media_jobs
                   WHERE chat_id=%s AND message_thread_id=%s AND status='pending'
                     AND created_at>CURRENT_TIMESTAMP-INTERVAL '24 hours'
                   ORDER BY created_at,source_id FOR UPDATE SKIP LOCKED LIMIT 1""",
                (self.chat_id,self.message_thread_id),
            ).fetchone()
            if row is None:
                return None
            token = uuid4().hex
            self.conn.execute(
                """UPDATE coach_media_jobs SET status='processing',lease_token=%s,
                       lease_until=CURRENT_TIMESTAMP+INTERVAL '10 minutes',attempts=attempts+1
                   WHERE source_id=%s AND status='pending'""",
                (token,row[0]),
            )
            return MediaTask(*row, lease_token=token)

    def authorized(self, task: MediaTask) -> bool:
        """Exact original revision, active membership and per-author grant."""
        row = self.conn.execute(
            """SELECT 1 FROM coach_media_jobs j
               JOIN source_archive_revisions r ON r.source_id=j.source_id
               JOIN source_archive_messages m
                 ON m.chat_id=r.chat_id AND m.telegram_message_id=r.telegram_message_id
               JOIN source_archive_consents c ON c.chat_id=r.chat_id
                 AND c.message_thread_id=r.message_thread_id AND c.author_user_id=r.author_user_id
               JOIN source_archive_scopes s ON s.chat_id=r.chat_id
                 AND s.message_thread_id=r.message_thread_id
               LEFT JOIN coach_group_memberships g ON g.chat_id=j.chat_id
               WHERE j.source_id=%s AND j.lease_token=%s AND j.status='processing'
                 AND j.chat_id=%s AND j.message_thread_id=%s AND j.author_user_id=%s
                 AND j.telegram_message_id=%s AND j.source_checksum=%s
                 AND r.checksum=j.source_checksum AND r.source_status='active'
                 AND m.latest_source_id=j.source_id AND NOT m.is_deleted
                 AND c.retain_source AND c.historical_inference AND s.enabled
                 AND COALESCE(g.active,TRUE) AND j.lease_until>CURRENT_TIMESTAMP""",
            (task.source_id,task.lease_token,task.chat_id,task.message_thread_id,
             task.author_user_id,task.telegram_message_id,task.checksum),
        ).fetchone()
        return row is not None

    def finish(self, task: MediaTask, *, text: str, origin: str, mode: str | None = None,
               audio_outcome: str | None = None) -> bool:
        """Save derived text and optionally enqueue a standard source-checked coach job."""
        if origin not in {"speech","vision","document","video","text"}:
            raise ValueError("unknown media extraction origin")
        if not isinstance(text,str) or not text.strip() or len(text)>_MAX_TEXT:
            raise ValueError("bounded nonempty media text required")
        if mode not in {None,"direct","auto_report"}:
            raise ValueError("invalid media coaching mode")
        if audio_outcome is not None and (origin != "video" or audio_outcome not in VIDEO_AUDIO_OUTCOMES):
            raise ValueError("invalid video audio outcome")
        from app_v2.repositories.coach_repo import CoachRepository
        repo = CoachRepository(self.conn, chat_id=task.chat_id,
            message_thread_id=task.message_thread_id, bot_user_id=self._bot_id(),
            allow_group_messages=True)
        with repo.author_lock(task.author_user_id,require_enabled=False):
            if not self.authorized(task):
                self._finish_without_text(task, "cancelled", "source_or_grant_changed")
                return False
            self.conn.execute(
                """UPDATE coach_media_jobs SET extracted_text=%s,extraction_origin=%s,
                      status='completed',file_id=NULL,media_details='{}'::jsonb,
                      caption=NULL,lease_token=NULL,lease_until=NULL,reason=%s,
                      finished_at=CURRENT_TIMESTAMP
                   WHERE source_id=%s AND lease_token=%s AND status='processing'""",
                (text,origin,audio_outcome or "extracted",task.source_id,task.lease_token),
            )
            if mode is not None:
                repo.enqueue_derived_job(task, text, mode=mode)
        return True

    def _bot_id(self) -> int:
        row=self.conn.execute("SELECT bot_user_id FROM coach_runtime_identity WHERE singleton").fetchone()
        if not row:
            raise RuntimeError("coach identity unavailable")
        return row[0]

    def _finish_without_text(self, task: MediaTask, status: str, reason: str):
        if status not in {"failed","cancelled","unsupported"}:
            raise ValueError("unsupported terminal status")
        if not re.fullmatch("[a-z_]{1,50}",reason):
            raise ValueError("invalid failure reason")
        self.conn.execute(
            """UPDATE coach_media_jobs SET status=%s,reason=%s,extracted_text=NULL,
                   file_id=NULL,caption=NULL,media_details='{}'::jsonb,
                   lease_token=NULL,lease_until=NULL,finished_at=CURRENT_TIMESTAMP
               WHERE source_id=%s AND lease_token=%s AND status='processing'""",
            (status,reason,task.source_id,task.lease_token),
        )

    def fail(self, task: MediaTask, reason: str, *, unsupported: bool = False):
        with self.conn.transaction():
            self._finish_without_text(task,"unsupported" if unsupported else "failed",reason)
