-- Only opt-in report_reply outbox payloads may depend on another topic.
-- Erase them when a source or grant becomes invalid, before any future send.
-- Ordinary jobs, replies, archive/consent and assistant memory are unchanged.
CREATE FUNCTION coach_report_source_changed() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.latest_source_id IS NOT NULL AND NEW.latest_source_id IS DISTINCT FROM OLD.latest_source_id THEN
        UPDATE coaching_outputs o SET status='cancelled',text=NULL,source_proofs='[]'::jsonb,
            request_checksum=NULL,source_id=NULL,lease_token=NULL,lease_until=NULL
        WHERE o.chat_id=OLD.chat_id AND o.author_user_id=OLD.author_user_id
          AND o.message_thread_id<>OLD.message_thread_id AND o.kind='report_reply'
          AND o.status IN ('pending','sending')
          AND o.source_proofs @> jsonb_build_array(jsonb_build_object('source_id',OLD.latest_source_id));
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER coach_report_source_invalidation AFTER UPDATE ON source_archive_messages
    FOR EACH ROW EXECUTE FUNCTION coach_report_source_changed();

CREATE FUNCTION coach_report_consent_changed() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.version IS DISTINCT FROM OLD.version THEN
        UPDATE coaching_outputs o SET status='cancelled',text=NULL,source_proofs='[]'::jsonb,
            request_checksum=NULL,source_id=NULL,lease_token=NULL,lease_until=NULL
        WHERE o.chat_id=NEW.chat_id AND o.author_user_id=NEW.author_user_id
          AND o.message_thread_id<>NEW.message_thread_id AND o.kind='report_reply'
          AND o.status IN ('pending','sending')
          AND EXISTS (SELECT 1 FROM source_archive_revisions r
            WHERE r.chat_id=NEW.chat_id AND r.message_thread_id=NEW.message_thread_id
              AND r.author_user_id=NEW.author_user_id
              AND o.source_proofs @> jsonb_build_array(jsonb_build_object('source_id',r.source_id)));
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER coach_report_consent_invalidation AFTER UPDATE ON source_archive_consents
    FOR EACH ROW EXECUTE FUNCTION coach_report_consent_changed();

CREATE FUNCTION coach_report_scope_changed() RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.enabled AND NOT NEW.enabled THEN
        UPDATE coaching_outputs o SET status='cancelled',text=NULL,source_proofs='[]'::jsonb,
            request_checksum=NULL,source_id=NULL,lease_token=NULL,lease_until=NULL
        WHERE o.chat_id=NEW.chat_id AND o.message_thread_id<>NEW.message_thread_id
          AND o.kind='report_reply' AND o.status IN ('pending','sending')
          AND EXISTS (SELECT 1 FROM source_archive_revisions r
            WHERE r.chat_id=NEW.chat_id AND r.message_thread_id=NEW.message_thread_id
              AND r.author_user_id=o.author_user_id
              AND o.source_proofs @> jsonb_build_array(jsonb_build_object('source_id',r.source_id)));
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER coach_report_scope_invalidation AFTER UPDATE ON source_archive_scopes
    FOR EACH ROW EXECUTE FUNCTION coach_report_scope_changed();
