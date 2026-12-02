-- Isolated, source-bound media processing for the Arni bot.
-- Raw bytes and Telegram token URLs are NEVER written to the database.
-- One immutable Telegram revision has one media-processing attempt.
CREATE TABLE coach_media_jobs (
    source_id TEXT PRIMARY KEY,
    source_checksum TEXT NOT NULL CHECK (source_checksum ~ '^[0-9a-f]{64}$'),
    telegram_update_id BIGINT NOT NULL UNIQUE,
    chat_id BIGINT NOT NULL CHECK (chat_id < 0),
    message_thread_id BIGINT NOT NULL CHECK (message_thread_id > 0),
    author_user_id BIGINT NOT NULL CHECK (author_user_id > 0),
    telegram_message_id BIGINT NOT NULL CHECK (telegram_message_id > 0),
    content_kind TEXT NOT NULL CHECK (content_kind IN ('voice','audio','photo','document','video','video_note')),
    file_id TEXT,
    file_size BIGINT CHECK (file_size IS NULL OR file_size >= 0),
    media_details JSONB NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(media_details) = 'object'),
    caption TEXT,
    is_direct BOOLEAN NOT NULL DEFAULT FALSE,
    reply_to_human BOOLEAN NOT NULL DEFAULT FALSE,
    extracted_text TEXT,
    extraction_origin TEXT CHECK (extraction_origin IS NULL OR
        extraction_origin IN ('speech','vision','document','video','text')),
    status TEXT NOT NULL DEFAULT 'pending' CHECK
        (status IN ('pending','processing','completed','cancelled','failed','unsupported')),
    reason TEXT,
    lease_token TEXT,
    lease_until TIMESTAMPTZ,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TIMESTAMPTZ,
    FOREIGN KEY (chat_id,message_thread_id,author_user_id)
        REFERENCES source_archive_consents(chat_id,message_thread_id,author_user_id)
);
CREATE INDEX idx_coach_media_ready ON coach_media_jobs(chat_id,message_thread_id,status,created_at);

-- Media extraction is a derived *view* of the original immutable source.
-- Edits, group removal, permission withdrawal and forget invalidate this row.
-- Nobody may edit source_archive_revisions checksum or original available_text
-- to make the bot falsely treat a generated description as a Telegram quote.
