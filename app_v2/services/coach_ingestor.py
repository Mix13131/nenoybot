"""Dedicated coach intake: archive and durable work, no LLM in the webhook.

This path deliberately does not call the general Group/Personal ingestor.
Joined-groups mode discovers ordinary groups and all forum topics from signed
updates; configured mode keeps its explicit allowlist. Third-party nested reply
objects never become a coach job. All accepted work commits before Telegram ACK.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from app_v2.adapters.telegram_rich import rich_routing_message
from app_v2.adapters.telegram_archive import archive_message_from_update
from app_v2.adapters.telegram_webhook import normalize_update
from app_v2.coach_config import CoachConfig
from app_v2.repositories.coach_repo import CoachRepository
from app_v2.repositories.coach_media_repo import CoachMediaRepository
from app_v2.repositories.coach_scope_repo import CoachScopeRepository, membership_from_update
from app_v2.repositories.source_archive_repo import SourceArchiveRepository
from app_v2.services.coach_controls import CoachControls
from app_v2.services.coach_governor import decide_turn, scope_mode


@dataclass(frozen=True)
class CoachIngestResult:
    status: str
    archived: bool = False
    queued: bool = False
    route: str = "none"


def is_coach_addressed(normalized, config: CoachConfig) -> bool:
    message = rich_routing_message(normalized.message)
    text = message.get("text") or message.get("caption") or ""
    if config.bot_username and re.search(r"(?<![\w@])@" + re.escape(config.bot_username) + r"\b", text, re.I):
        return True
    if any(re.match(r"^\s*" + re.escape(alias) + r"(?=$|[\s,:!?.—-])", text, re.I) for alias in config.aliases):
        return True
    reply = message.get("reply_to_message")
    if isinstance(reply, dict):
        author = reply.get("from")
        if isinstance(author, dict) and config.bot_user_id and author.get("id") == config.bot_user_id:
            return True
    return False



_REPORT_HEADING = re.compile(
    r"(?im)(?:^|\n)\s*(?:[^\w\n]{0,6}\s*)?"
    r"(?:отч[её]т\b|вечерний\s+разбор\b|"
    r"(?:\d+\s*[.)]\s*)?что\s+(?:сделал|сделала|буду|получилось|мог|могла)\b|"
    r"(?:\d+\s*[.)]\s*)?(?:план\s+на\s+завтра|итоги\s+дня|инсайт(?:ы|\s+дня)?))"
)
_REFLECTION = re.compile(
    r"\b(?:я\s+(?:сегодня\s+)?(?:понял(?:а)?|заметил(?:а)?|осознал(?:а)?|"
    r"решил(?:а)?|попробовал(?:а)?|добился|сделал(?:а)?|почувствовал(?:а)?)|"
    r"мне\s+удалось|"
    r"сегодня\s+(?:удалось|получилось)|"
    r"для\s+меня\s+(?:важно|оказалось))\b", re.I
)
_URL = re.compile(r"https?://\S+", re.I)
_OPEN_QUESTION = re.compile(
    r"\b(?:как|почему|зачем|что делать|как быть|что посоветуете|"
    r"подскажите|есть идеи|кто знает|в ч[её]м|каким образом)\b", re.I
)
_PERSONAL_PROBLEM = re.compile(
    r"\b(?:не получается|не могу|не успеваю|не вышло|"
    r"застрял(?:а|и)?|затрудняюсь|трудно|сложно|проблема|ошибка|"
    r"откладываю|переношу|снова перен[её]с|"
    r"сорвал(?:а|и)? срок|нужен совет)\b", re.I
)
_SELF_CONTEXT = re.compile(
    r"\b(?:я|мы|мне|нам|у меня|у нас|сегодня|вчера)\b", re.I
)
_CASUAL_ACK = re.compile(
    r"(?:да|нет|ага|угу|ок(?:ей)?|понятно|спасибо|согласен(?:а)?|"
    r"круто|класс|хорошо|договорились|слышал(?:а)?|видел(?:а)?)"
    r"[!?.\s🙂👍❤️]*", re.I
)


def _reply_to_another_person(normalized, config: CoachConfig) -> bool:
    """Do not insert an unsolicited assistant turn into a human-to-human reply."""
    reply = normalized.message.get("reply_to_message")
    if not isinstance(reply, dict):
        return False
    # Telegram forum topics may implicitly link every top-level report to the
    # topic's service-root message, even when a human created that topic.
    # That is not a reply in the participants' conversation.
    if (normalized.message.get("is_topic_message") is True
            and reply.get("message_id") == normalized.message.get("message_thread_id")):
        return False
    author = reply.get("from")
    if not isinstance(author, dict):
        return False  # Service topic root is not a human reply.
    identity = author.get("id")
    return (type(identity) is int and identity > 0
            and identity != config.bot_user_id and author.get("is_bot") is not True)


def unsolicited_coaching_candidate(normalized, config: CoachConfig) -> bool:
    """Admit substantial signals, not merely long, formally titled reports.

    This is a cheap admission gate, not a message quota or compulsory reply.
    The AI still decides whether its participation adds value. All other
    permitted messages are archived regardless of this decision.
    """
    routing = rich_routing_message(normalized.message)
    text = routing.get("text") or routing.get("caption") or ""
    if not isinstance(text, str) or not text.strip():
        return False
    if _reply_to_another_person(normalized, config):
        return False
    text = text.strip()
    if _CASUAL_ACK.fullmatch(text):
        return False
    if _REPORT_HEADING.search(text):
        return True
    # An URL share does not invite the coach to interrupt someone else's
    # conversation. Direct calls still get public web research.
    if _URL.search(text):
        return False
    # Substantive open questions are invitations to contribute, even if the
    # group did not mention the bot by name.
    if len(text) >= 45 and "?" in text and _OPEN_QUESTION.search(text):
        return True
    # A genuine personal observation, progress update or obstacle does not
    # require 240+ characters or an explicit heading.
    if len(text) >= 48 and _SELF_CONTEXT.search(text):
        if _REFLECTION.search(text) or _PERSONAL_PROBLEM.search(text):
            return True
    # A separate human may raise a meaningful concern without using a
    # first-person pronoun or report heading. Let AI judge the substance
    # rather than refusing to analyse all ordinary multi-sentence messages.
    if len(text) >= 55 and len(text.split()) >= 8:
        return True
    return False


def ingest_coach_update(update: dict[str, Any], *, conn, config: CoachConfig) -> CoachIngestResult:
    if not isinstance(update, dict):
        return CoachIngestResult("ignored")
    joined_groups = config.group_mode == "joined_groups"
    if "my_chat_member" in update:
        membership = membership_from_update(update, bot_user_id=config.bot_user_id)
        if membership is None or (not joined_groups and membership.chat_id != config.chat_id):
            return CoachIngestResult("ignored")
        registry = CoachScopeRepository(conn, bot_user_id=config.bot_user_id)
        applied = registry.apply_membership(membership)
        return CoachIngestResult("membership_updated" if applied else "duplicate")
    try:
        normalized = normalize_update(update, bot_username=config.bot_username,
                                      bot_user_id=str(config.bot_user_id) if config.bot_user_id else None, include_rich=True)
        message = archive_message_from_update(normalized, allow_group_messages=joined_groups) if normalized is not None else None
    except (KeyError, TypeError, ValueError, OverflowError):
        return CoachIngestResult("ignored")
    if message is None or not config.permits_scope(message.chat_id, message.message_thread_id):
        return CoachIngestResult("ignored")
    repo = CoachRepository(conn, chat_id=message.chat_id, message_thread_id=message.message_thread_id,
                           bot_user_id=config.bot_user_id, transient_ttl_seconds=config.transient_ttl_seconds,
                           allow_group_messages=joined_groups)
    archive = SourceArchiveRepository(conn, allow_group_messages=joined_groups)
    registry = CoachScopeRepository(conn, bot_user_id=config.bot_user_id)
    with conn.transaction():
        repo.assert_identity()
        if joined_groups and config.enabled:
            if not registry.ensure_scope(message):
                return CoachIngestResult("inactive_group")
        elif not registry.permits_received_message(message):
            return CoachIngestResult("inactive_group")
        if joined_groups and not config.enabled and not conn.execute(
            "SELECT 1 FROM source_archive_scopes WHERE chat_id=%s AND message_thread_id=%s",
            (message.chat_id, message.message_thread_id),
        ).fetchone():
            return CoachIngestResult("disabled")
        governor_mode = scope_mode(config, message.chat_id, message.message_thread_id)
        if not repo.claim_ingest(message.telegram_update_id, governed=governor_mode != "legacy"):
            return CoachIngestResult("duplicate")
        scope_enabled = repo.scope_enabled()
        if config.enabled and scope_enabled:
            # The configured group's policy is the default. This is an explicit
            # system policy record, never a fabricated personal opt-in.
            repo.bootstrap_group_default(normalized)
        # Any received edit invalidates ephemeral direct responses even when
        # long-lived archival is off; unrelated unconsented text is not stored.
        if message.is_edited:
            repo.invalidate_message(message)
        # Capture also applies to permitted ordinary messages and commands. It
        # precedes the control/analysis decisions; a subsequent forget in this
        # same transaction removes the command together with the user's archive.
        captured = archive.capture(normalized) if config.enabled else None
        archived = captured is not None and captured.status in {"archived", "duplicate"}
        if message.content_kind == "rich_message" and message.body_coverage != "full":
            # Keep captured captions, but never execute controls or direct
            # requests reconstructed from an incomplete rich body.
            return CoachIngestResult("accepted", archived=archived,
                                     route="rich_partial" if message.available_text else "rich_unavailable")
        turn = (decide_turn(rich_routing_message(normalized.message), config, governor_mode,
                            media=message.content_kind in {"voice","audio","photo","document","video","video_note"})
                if governor_mode != "legacy" else None)
        addressed = turn.addressed if turn is not None else is_coach_addressed(normalized, config)
        if (not message.is_edited and not message.contains_external_content
                and not (turn is not None and turn.protected and not turn.addressed)):
            control = CoachControls(repo, archive_policy=config.archive_policy,
                                    bot_username=config.bot_username, aliases=config.aliases,
                                    governor_mode=governor_mode).handle(
                                        normalized, addressed=addressed,
                                        room_direct=bool(turn and turn.reason == "governor_room"))
            if control.handled:
                if control.reply_text:
                    repo.enqueue_control_output(normalized, control.reply_text, disclosure=control.disclosure)
                queued = False
                if control.job_mode and config.enabled and scope_enabled:
                    queued = repo.enqueue_job(
                        normalized, mode=control.job_mode,
                        source_id=captured.source_id if captured else None,
                        window_days=getattr(control, "window_days", 7),
                        public_confirmed=getattr(control, "public_confirmed", False),
                    ) is not None
                return CoachIngestResult("accepted", archived=archived, queued=queued,
                                         route=control.job_mode or "control")
        if not config.enabled or not scope_enabled:
            return CoachIngestResult("disabled")
        if (turn is not None and turn.reason == "governor_closed"
                and not message.is_edited and not message.contains_external_content):
            repo.cancel_conversation_tail(message)
            return CoachIngestResult("accepted", archived=archived, route=turn.reason)
        # Persist media work only after the authenticated archival receipt.
        # This is intentionally separate from normal text analysis: it must
        # not issue a coach reply about an attachment before inspecting bytes.
        if (message.content_kind in {"voice","audio","photo","document","video","video_note"}
                and not message.is_edited and not message.contains_external_content
                and captured is not None and captured.status in {"archived","duplicate"}
                and captured.source_id and captured.checksum):
            enqueued=CoachMediaRepository(
                conn,chat_id=message.chat_id,message_thread_id=message.message_thread_id
            ).enqueue(message,source_id=captured.source_id,checksum=captured.checksum,
                      normalized=normalized,addressed=(turn.route == "direct" if turn is not None else addressed),
                      reply_to_human=(turn.protected if turn is not None
                                      else _reply_to_another_person(normalized,config)))
            return CoachIngestResult("accepted",archived=archived,queued=enqueued,
                                     route="media" if enqueued else "media_ignored")
        if message.is_edited or message.contains_external_content or not message.available_text:
            reason = ("edit" if message.is_edited
                      else "external" if message.contains_external_content else "no_text")
            return CoachIngestResult("accepted", archived=archived, route=reason)
        permissions = repo.permissions(message.author_user_id)
        mode = None
        if turn is not None:
            if turn.route == "direct" and permissions.direct_request_group_reply:
                mode = "direct"
            # Capture remains independent; passive messages need no paid analysis.
        elif is_coach_addressed(normalized, config):
            if permissions.direct_request_group_reply:
                mode = "direct"
        elif unsolicited_coaching_candidate(normalized, config):
            if permissions.auto_report_analysis and permissions.unsolicited_group_reply:
                mode = "auto_report"
            elif (permissions.retain_source and permissions.historical_inference
                  and permissions.track_status == "active"):
                mode = "index"
        # Disabled AI must never prevent capture. Work remains in a short-lived
        # durable queue; the worker explains unavailability for direct requests.
        queued = mode is not None and repo.enqueue_job(normalized, mode=mode, source_id=captured.source_id) is not None
        return CoachIngestResult("accepted", archived=archived, queued=queued,
                                 route=mode or (turn.reason if turn is not None else "passive"))
