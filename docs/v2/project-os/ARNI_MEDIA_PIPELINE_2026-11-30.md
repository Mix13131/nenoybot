# Arni media understanding stage — 30 Nov 2026

This Draft PR adds source-scoped media processing to existing Coach Stage A.

## Supported inputs
- Voice/audio: Telegram getFile bounded download, gpt-transcribe, original language, billed by duration.
- Photo: bounded JPEG/PNG/WEBP vision analysis in the existing priced Responses gateway.
- Document: PDF (text first, vision for scanned PDF), DOCX, TXT, MD, CSV, JSON, XML with bounded extraction; never execute document content.
- Video/video_note: ffmpeg samples up to 3 still frames and a bounded audio track for transcription (when present). PARTIAL sampling only, never pretend the entire video was reviewed.
- Telegram Bot API file size ceiling 20 MB; stricter per-type bounds. Audio up to 10 minutes; video up to 3 minutes; text PDF at most 10 pages.

## Data and permission model
Webhook does not download or run AI. It archives the original immutable source, then enqueues one media job for the exact group/topic/author/source checksum. Derived text lives in coach_media_jobs.extracted_text. Source selector exposes it only while job completed, original source latest, and author retention/inference allowed.

No raw bytes, file content URLs, bearer tokens, video frames or audio are persisted. Video tempfiles are removed. On author forget or revocation, original archive and derived text/file refs are scrubbed in the same transaction. Edits invalidate old extraction. A media job rechecks permission before and after model calls, and before DB writes. A media reply to a human is not an unsolicited invitation; direct address to Arni is still honored.

Transcription does not prove the original speaker's identity; an author may share another person's recording. Descriptions and document text are data about attachments, NOT proof of personal actions.

## Acceptance
1. CI unit tests and PostgreSQL integration checks with synthetic data.
2. Both arni-web and arni-worker pinned to same reviewed SHA, migration 0020 on Arni DB only.
3. Verify webhook acknowledgement before media extraction; then extraction in isolated worker.
4. Live synthetic voice/photo/document/video (small sample) for quality, failures and language.
5. Verify forget while processing erases derived text and pending outbound answers.
6. Check cost ledger. Daily cap remains observe; no response-count quota.

Limitations: Telegram bots cannot download >20 MB via Bot API. No pre-join media import, no full long-video comprehension, no group-wide personal profiling. The assistant is still event-driven, not scheduled.
