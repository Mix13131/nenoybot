"""Separate coach worker; never consumes the ordinary NeNoi queues."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import time

from app_v2.adapters.coach_telegram import CoachTelegramClient
from app_v2.adapters.postgres import connect
from app_v2.coach_config import CoachConfig, load_coach_config
from app_v2.domain.coach import SourceProof
from app_v2.repositories.coach_budget_repo import CoachBudgetRepository
from app_v2.repositories.coach_media_repo import CoachMediaRepository
from app_v2.repositories.coach_dialogue_repo import CoachDialogueRepository
from app_v2.repositories.coach_repo import CoachRepository, safe_decision_reason
from app_v2.repositories.coach_scope_repo import CoachScopeRepository
from app_v2.repositories.source_archive_repo import ArchivePermissionError, SourceArchiveRepository
from app_v2.services.coach_ai import CoachAI, OpenAIResponsesProvider
from app_v2.services.coach_engine import CoachEngine, CoachRequest
from app_v2.services.coach_media import CoachMediaProcessor, MediaExtractor
from app_v2.services.coach_governor import compact_reply, is_group_invitation, scope_mode


logger = logging.getLogger(__name__)
UNAVAILABLE = (
    "Сейчас разбор недоступен: не удалось выполнить AI-запрос. "
    "Я не делал выводов по твоему сообщению. Разрешённый архив сохраняется независимо от анализа. "
    "Можно вернуться к этому чуть позже."
)
VALIDATION_UNAVAILABLE = (
    "Запрос получил, но сейчас не получилось подготовить разбор по доступным сообщениям."
)
_AI_UNAVAILABLE_REASONS = {
    "CoachAIError", "CoachAIConfigurationError", "CoachBudgetConfigurationError",
    "CoachBudgetExceeded", "CoachOperationAlreadyAttempted",
}
_VALIDATION_NOTICE_REASONS = frozenset({
    "generated_silence", "invalid_output_text", "invalid_response_value_type",
    "source_refs_required", "invalid_source_ref", "unprovided_source_ref",
    "invalid_response_shape", "response_byte_budget_exceeded", "invalid_facts",
    "invalid_claim_flag", "invalid_risk_flags", "invalid_fact",
    "fact_is_not_an_exact_source_quote", "invalid_hypotheses", "invalid_hypothesis",
    "first_time_requires_explicit_self_report", "recurrence_requires_independent_episodes",
    "invalid_search_terms", "invalid_dialogue_action", "invalid_experiments", "invalid_gap",
    "silence_has_no_publication", "response_text_required", "invalid_dialogue_message",
    "invalid_experiment", "unbounded_experiment", "experiment_message_required",
    "experiment_must_be_in_the_linked_message", "known_experiment_must_not_be_reoffered",
    "unsafe_or_unsupported_output", "unsafe_experiment",
    "invalid_web_response",
})


def _log_decision(mode: object, action: object, reason: object) -> None:
    """One bounded outcome counter; no job, person, source or model payload."""
    modes = {"direct", "weekly_review", "track", "auto_report", "index"}
    print(json.dumps({
        "event": "coach_decision", "count": 1,
        "mode": mode if isinstance(mode, str) and mode in modes else "unknown",
        "action": action if isinstance(action, str) and action in {"SILENCE", "RESPOND"} else "unknown",
        "reason": safe_decision_reason(reason),
    }), flush=True)


class CoachWorker:
    def __init__(self, repo: CoachRepository, *, engine, sender, enabled=True, ai_enabled=True, dialogue=None,
                 maintenance_enabled=True, media=None, governor_mode="legacy", governor_start_epoch=None):
        self.repo, self.engine, self.sender = repo, engine, sender
        self.enabled, self.ai_enabled = enabled, ai_enabled
        self.dialogue, self.media = dialogue, media
        self.maintenance_enabled = maintenance_enabled
        self.governor_mode = governor_mode
        self.governor_start_epoch = governor_start_epoch
        self._next_maintenance = 0.0

    def _unavailable_notice(self, job, text=UNAVAILABLE):
        if job.mode not in {"direct", "weekly_review", "track"}:
            return
        try:
            if self.repo.job_is_current(job):
                proofs = ((SourceProof(job.source_id, job.source_checksum, job.consent_version),)
                          if job.source_id else ())
                self.repo.enqueue_output(job, text, kind="notice", source_proofs=proofs)
        except ArchivePermissionError:
            # Removal/withdrawal can complete between the current-job check and
            # enqueue. It cancels this group, not the whole multi-group worker.
            return

    def run_once(self) -> bool:
        self.repo.assert_identity()
        if self.maintenance_enabled and time.monotonic() >= self._next_maintenance:
            self.repo.maintenance()
            self._next_maintenance = time.monotonic() + 60
        output = self.repo.claim_output()
        if output is not None:
            if output.mode != "control" and not self.enabled:
                self.repo.cancel_output(output, reason="feature_disabled")
            elif output.mode == "auto_report" and self.governor_mode != "legacy":
                if self.governor_mode != "balanced" or not output.job_id:
                    self.repo.cancel_output(output, reason="governor_observe")
                else:
                    self.repo.deliver_output(
                        output, self.sender.send,
                        on_sent=self.dialogue.record_sent if self.dialogue else None,
                        publication_guard=lambda: self.repo.invitation_is_current(
                            output.job_id, not_before=self.governor_start_epoch))
            else:
                self.repo.deliver_output(output, self.sender.send,
                                         on_sent=self.dialogue.record_sent if self.dialogue else None)
            return True
        job = (self.repo.claim_job(auto_grace_seconds=12) if self.governor_mode == "balanced"
               else self.repo.claim_job())
        if job is None:
            # Media extraction is independent of the delivery of normal text
            # messages, and never runs on the webhook.
            return bool(self.media is not None and self.enabled and self.ai_enabled
                        and self.media.run_once())
        if not self.enabled or not self.repo.job_is_current(job):
            self.repo.fail_job(job, "feature_disabled_or_permission_changed")
            return True
        if job.mode == "auto_report" and self.governor_mode != "legacy" and (
                self.governor_mode != "balanced" or not is_group_invitation(job.current_text)
                or not self.repo.invitation_is_current(job.id, not_before=self.governor_start_epoch)):
            self.repo.complete_job(job, reason="governor_invitation_superseded")
            _log_decision(job.mode, "SILENCE", "governor_invitation_superseded")
            return True
        if not self.ai_enabled:
            self._unavailable_notice(job)
            self.repo.complete_job(job, reason="ai_disabled")
            _log_decision(job.mode, "SILENCE", "ai_disabled")
            return True
        operation_id = "coach-job:" + job.id
        if job.recovery_attempt:
            operation_id += ":recovery:" + str(job.recovery_attempt)
        request = CoachRequest(
            operation_id=operation_id,
            mode=job.mode, chat_id=job.chat_id, message_thread_id=job.message_thread_id,
            author_user_id=job.author_user_id, current_text=job.current_text,
            source_id=job.source_id, source_checksum=job.source_checksum,
            consent_version=job.consent_version, now=datetime.now(timezone.utc),
            days=job.window_days, public_confirmed=job.public_confirmed,
            current_guard=lambda: self.repo.job_is_current(job),
            originating_job=job,
        )
        try:
            decision = self.engine.process(request)
            if decision.messages and decision.action != "SILENCE":
                kind = "notice" if decision.reason == "no_authorized_evidence" else "reply"
                texts, links = decision.messages, decision.experiment_links
                if self.governor_mode != "legacy" and job.mode in {"direct", "auto_report"}:
                    texts, links = compact_reply(texts, links)
                self.repo.enqueue_outputs(job, texts, source_proofs=decision.dependencies,
                                          kind=kind, experiment_links=links)
            elif (decision.reason in _AI_UNAVAILABLE_REASONS and
                  job.mode in {"direct", "weekly_review", "track"}):
                self._unavailable_notice(job)
            elif decision.action == "SILENCE" and decision.reason in _VALIDATION_NOTICE_REASONS:
                # Privacy/permission/source refusals and unknown reasons are
                # deliberately absent. Automatic and indexing jobs stay quiet.
                self._unavailable_notice(job, VALIDATION_UNAVAILABLE)
            self.repo.complete_job(job, reason=decision.reason)
            _log_decision(job.mode, decision.action, decision.reason)
        except ArchivePermissionError:
            self.repo.fail_job(job, "group_or_permission_changed")
        except Exception as exc:
            # No hidden provider retries. Paid requests have durable reservation
            # identity, so a worker crash cannot silently pay for the same call.
            logger.warning("Coach job unavailable: %s", type(exc).__name__)
            self._unavailable_notice(job)
            self.repo.fail_job(job, "analysis_unavailable")
        return True


def build_worker(conn, config: CoachConfig, topic: int, *, chat_id: int | None = None,
                 sender=None, provider=None) -> CoachWorker:
    chat = config.chat_id if chat_id is None else chat_id
    if not config.permits_scope(chat, topic):
        raise ValueError("The coach worker scope is not permitted by configuration")
    repo = CoachRepository(conn, chat_id=chat, message_thread_id=topic,
                           bot_user_id=config.bot_user_id, transient_ttl_seconds=config.transient_ttl_seconds,
                           allow_group_messages=config.group_mode == "joined_groups")
    repo.assert_identity()
    ai = None
    if config.ai_enabled:
        budget = CoachBudgetRepository(config.database_url)
        ai = CoachAI(budget, provider or OpenAIResponsesProvider(config.openai_api_key), config.ai_config())
    engine = CoachEngine(archive=SourceArchiveRepository(
                             conn, allow_group_messages=config.group_mode == "joined_groups"), state=repo, ai=ai,
                         display_name=config.display_name)
    dialogue = CoachDialogueRepository(conn, chat_id=chat, message_thread_id=topic,
                                       bot_user_id=config.bot_user_id,
                                       transient_ttl_seconds=config.transient_ttl_seconds)
    telegram=sender or CoachTelegramClient(config.telegram_bot_token)
    media=None
    if config.ai_enabled and config.enabled:
        media=CoachMediaProcessor(
            CoachMediaRepository(conn,chat_id=chat,message_thread_id=topic),
            config=config,telegram=telegram,
            extractor=MediaExtractor(config=config,provider=provider or OpenAIResponsesProvider(config.openai_api_key)),
        )
    return CoachWorker(repo, engine=engine, sender=telegram,
                       enabled=config.enabled, ai_enabled=config.ai_enabled,
                       dialogue=dialogue, media=media, governor_mode=scope_mode(config,chat,topic),
                       governor_start_epoch=getattr(config,"governor_start_epoch",None))


class CoachWorkerPool:
    """Discover newly joined groups/topics without restarting the worker process.

    Every turn refreshes membership before touching a cached worker. Existing
    workers are reused and removed groups are evicted. One cleanup clock serves
    the whole bot, even with no active groups. Individual jobs and deliveries
    still recheck membership under their repository locks.
    """

    def __init__(self, conn, config: CoachConfig, *, sender, provider=None):
        self.conn, self.config, self.sender = conn, config, sender
        self.registry = CoachScopeRepository(conn, bot_user_id=config.bot_user_id)
        self.registry.assert_identity()
        self.provider = provider
        if self.provider is None and config.ai_enabled:
            # One provider client and one ledger per bot, shared by every scope.
            self.provider = OpenAIResponsesProvider(config.openai_api_key)
        self.workers: dict[tuple[int, int], CoachWorker] = {}
        self._next_maintenance = 0.0

    def run_once(self) -> bool:
        self.registry.assert_identity()
        if time.monotonic() >= self._next_maintenance:
            self.registry.maintenance(transient_ttl_seconds=self.config.transient_ttl_seconds)
            self._next_maintenance = time.monotonic() + 60
        admitted = {
            scope for scope in self.registry.list_scopes(include_disabled=True)
            if self.config.permits_scope(*scope)
        }
        for scope in self.workers.keys() - admitted:
            del self.workers[scope]
        for chat, topic in sorted(admitted - self.workers.keys()):
            worker = build_worker(
                self.conn, self.config, topic, chat_id=chat,
                sender=self.sender, provider=self.provider,
            )
            worker.maintenance_enabled = False
            self.workers[(chat, topic)] = worker
        worked = False
        for worker in self.workers.values():
            worked = worker.run_once() or worked
        return worked


def main() -> int:
    config = load_coach_config()
    if not all((config.database_url, config.telegram_bot_token, config.scope_configured)):
        raise RuntimeError("Configure the isolated coach before starting its worker")
    sender = CoachTelegramClient(config.telegram_bot_token)
    try:
        with connect(config.database_url, autocommit=True, connect_timeout=5) as conn:
            pool = CoachWorkerPool(conn, config, sender=sender)
            next_statistics = 0.0
            while True:
                if time.monotonic() >= next_statistics:
                    _print_statistics(config)
                    next_statistics = time.monotonic() + 300
                if not pool.run_once():
                    time.sleep(0.5)
    except KeyboardInterrupt:
        return 0
    finally:
        sender.close()


def _print_statistics(config: CoachConfig) -> None:
    """Bounded aggregate telemetry for operator logs, never conversation text."""
    from app_v2.coach_admin import inspect_statistics

    since = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        report = inspect_statistics(config, since=since)
        print(json.dumps({"event": "coach_statistics", **report}, ensure_ascii=False,
                         default=str), flush=True)
    except Exception as exc:
        # Telemetry failure must not cancel message handling or expose DSNs.
        print(json.dumps({"event": "coach_statistics_unavailable",
                          "error_type": type(exc).__name__}), flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
