"""Deterministic, scoped conversational admission. No LLM, memory or data access."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Literal

GovernorMode = Literal["legacy", "observe", "balanced", "dialogue"]
_ROUTE = Literal["passive", "direct", "auto_report"]

_USERNAME = re.compile(r"(?<![\w@])@([A-Za-z0-9_]{5,32})(?![A-Za-z0-9_])")
_ASK = re.compile(
    r"(?i)^(?:помоги(?:те)?|подскажи(?:те)?|объясни(?:те)?|расскажи(?:те)?|"
    r"сравни|разбери|проанализируй|посоветуй|найди|покажи|прочитай|"
    r"можешь|можете|давай|как\b|почему\b|что\b|зачем\b|где\b|когда\b|"
    r"не\s+(?:надо|нужно|комментируй|отвечай|запоминай)|пока\b|стоп\b|"
    r"продолжай\b|забудь\b|спасибо\b|привет\b)"
)
_GROUP_INVITE = re.compile(
    r"(?i)^(?:\s*[^\w\n]{0,5}\s*)?"
    r"(?:(?:ребята|друзья|коллеги|всем)\s*[,!:—-]?\s*(?:подскажите|помогите|"
    r"есть\s+идеи|как\s+лучше|что\s+посоветуете)|"
    r"(?:может\s+)?кто[- ]нибудь\s+(?:может\s+)?(?:помо[гчж]|подскаж|знает|посовет)|"
    r"есть\s+у\s+кого[- ](?:нибудь|то)\s+(?:идеи|совет|опыт))"
)
_CLOSURE = re.compile(
    r"(?i)^(?:спасибо(?:\s+большое)?|благодарю|понятно|ясно|ок(?:ей)?|"
    r"договорились|принял(?:а)?|всё\s+понятно|доброй\s+ночи|спокойной\s+ночи|"
    r"на\s+сегодня\s+вс[её]|пока\s+вс[её]|вопрос\s+(?:уже\s+)?реш[её]н|"
    r"(?:пока\s+)?не\s+(?:надо|нужно)|нет\s*[, ]*спасибо)"
    r"(?:[\s,!?.—:…]*(?:спасибо|благодарю|вс[её]\s+(?:понятно|отлично)|"
    r"вопрос\s+(?:уже\s+)?реш[её]н|пока\s+не\s+надо|не\s+надо|"
    r"не\s+нужно|договорились|доброй\s+ночи))*[\s,!?.—…🙂👍🙏❤️]*$"
)
_SOCIAL = re.compile(r"(?i)^(?:привет|доброе\s+утро|добрый\s+(?:день|вечер)|"
                     r"ага|угу|да|нет|круто|класс|супер|согласен(?:а)?|ха(?:ха)*)[\s!?.🙂👍❤️]*$")
_DECLINE = re.compile(
    r"(?i)^(?:(?:дружище|бро|друг|приятель)\s*[,!:.]\s*)?"
    r"(?:(?:нет\s*[, ]*спасибо)|(?:пока\s+)?не\s+(?:надо|нужно)|"
    r"вопрос\s+(?:уже\s+)?реш[её]н|на\s+сегодня\s+вс[её])(?=$|[\s,!?.—:…])"
)
_NEW_QUESTION = re.compile(r"(?i)(?:\?|\b(?:а\s+(?:как|что|почему|можешь)|"
                           r"но\s+(?:подскажи|помоги|объясни|разбери|можешь)|"
                           r"ещ[её]\s+(?:вопрос|подскажи|помоги|объясни))\b)")
_LINK_ONLY = re.compile(r"(?i)^https?://\S+\s*$")


@dataclass(frozen=True)
class TurnDecision:
    route: _ROUTE
    reason: str
    addressed: bool = False
    protected: bool = False


def scope_mode(config, chat_id: int, topic_id: int) -> GovernorMode:
    """The candidate is off unless one exact group is configured."""
    if getattr(config, "governor_chat_id", None) != chat_id:
        return "legacy"
    if topic_id in config.governor_dialogue_topic_ids:
        return "dialogue"
    if topic_id in config.governor_balanced_topic_ids:
        return "balanced"
    return "observe"


def _body(message: dict) -> str:
    value = message.get("text") or message.get("caption") or ""
    return value.strip() if isinstance(value, str) else ""


def _reply_target(message: dict) -> dict | None:
    reply = message.get("reply_to_message")
    if not isinstance(reply, dict):
        return None
    if (message.get("is_topic_message") is True
            and type(message.get("message_thread_id")) is int
            and reply.get("message_id") == message["message_thread_id"]):
        return None
    return reply.get("from") if isinstance(reply.get("from"), dict) else None


def _leading_address(text: str, config) -> tuple[bool, str]:
    username = (getattr(config, "bot_username", None) or "").lstrip("@")
    aliases = tuple(getattr(config, "aliases", ())) + (("@" + username,) if username else ())
    for alias in sorted(aliases, key=len, reverse=True):
        if not alias:
            continue
        match = re.match(r"(?i)^" + re.escape(alias) + r"(?=$|[\s,:!?.—-])", text)
        if match:
            tail = text[match.end():]
            body = tail.lstrip(" \t,:!?.—-")
            # A mention or a vocative is an address. "Арни мешает" is not.
            direct = (alias.startswith("@") or not body or tail.lstrip().startswith((",", ":", "!", "?", "—"))
                      or bool(_ASK.match(body)))
            return direct, body if direct else text
    return False, text


def _mention_flags(message: dict, config, text: str) -> tuple[bool, bool, bool]:
    username = (getattr(config, "bot_username", None) or "").lstrip("@").casefold()
    bot_id = getattr(config, "bot_user_id", None)
    names = {m.group(1).casefold() for m in _USERNAME.finditer(text)}
    bot_named = bool(username and username in names)
    other_named = bool(names - ({username} if username else set()))
    leading_entity = False
    for key in ("entities", "caption_entities"):
        entities = message.get(key)
        if not isinstance(entities, list):
            continue
        for entity in entities:
            if not isinstance(entity, dict) or entity.get("type") != "text_mention":
                continue
            user = entity.get("user")
            identity = user.get("id") if isinstance(user, dict) else None
            if type(identity) is int and bot_id is not None and identity == bot_id:
                bot_named = True
                offset, length = entity.get("offset"), entity.get("length")
                # Offsets are UTF-16 units. Require a real leading span.
                raw = (message.get("text") or message.get("caption") or "")
                if isinstance(raw, str) and type(offset) is int and type(length) is int:
                    try:
                        encoded = raw.encode("utf-16-le")
                        if 0 <= offset < offset + length <= len(encoded)//2:
                            prefix = encoded[:offset*2].decode("utf-16-le")
                            span = encoded[offset*2:(offset+length)*2].decode("utf-16-le")
                            leading_entity |= not prefix.strip() and bool(span.strip())
                    except UnicodeError:
                        pass
            else:
                other_named = True
    return bot_named, other_named, leading_entity


def is_group_invitation(text: str) -> bool:
    return bool(isinstance(text, str) and _GROUP_INVITE.search(text.strip())
                and not _USERNAME.search(text) and not re.search(r"https?://", text, re.I))


def decide_turn(message: dict, config, mode: GovernorMode, *, media=False,
                explicit_direct=False, protected=False) -> TurnDecision:
    if mode == "legacy":
        raise ValueError("Legacy routing must use the existing intake policy")
    text = _body(message)
    leading, body = _leading_address(text, config)
    reply = _reply_target(message)
    bot_id = getattr(config, "bot_user_id", None)
    replied_to_bot = bool(reply and bot_id is not None and reply.get("id") == bot_id
                          and reply.get("is_bot") is True)
    replied_to_other = bool(reply and not replied_to_bot)
    bot_named, other_named, leading_entity = _mention_flags(message, config, text)
    protected = bool(protected or replied_to_other or other_named)
    # A specific vocative overrides an enclosing reply to another person.
    # An incidental mention of the bot never overrides another addressee.
    direct = bool(leading or explicit_direct or
                  (not protected and (replied_to_bot or leading_entity or
                                      (bot_named and bool(_ASK.match(text))))))
    if direct and body and (_CLOSURE.fullmatch(body) or
                            (_DECLINE.match(body) and not _NEW_QUESTION.search(body))):
        return TurnDecision("passive", "governor_closed", True, protected)
    if direct:
        return TurnDecision("direct", "governor_direct", True, protected)
    if protected:
        return TurnDecision("passive", "governor_human_conversation", False, True)
    if not text or _CLOSURE.fullmatch(text) or _SOCIAL.fullmatch(text) or _LINK_ONLY.fullmatch(text):
        return TurnDecision("passive", "governor_social_or_empty")
    # Derived media never turns a passive upload into unsolicited coaching.
    if media:
        return TurnDecision("passive", "governor_media_observe")
    if mode == "dialogue":
        # A dedicated, explicitly configured room can accept substantive
        # natural-language turns without requiring a name on every message.
        if len(text) >= 24 or _ASK.match(text) or "?" in text:
            return TurnDecision("direct", "governor_dialogue_room")
        return TurnDecision("passive", "governor_social_or_empty")
    if mode == "balanced" and is_group_invitation(text):
        return TurnDecision("auto_report", "governor_group_invitation")
    return TurnDecision("passive", "governor_observe")


def compact_reply(messages, experiment_links):
    """Preserve text, order, and all experiment links; never truncate content."""
    messages = tuple(messages)
    links = tuple(experiment_links)
    if len(messages) < 2:
        return messages, links
    if any(not isinstance(text, str) or not text.strip() for text in messages):
        return messages, links
    # Leave invalid links untouched for the existing repository validator.
    if any(not isinstance(link, (tuple, list)) or len(link) != 2 or
           not isinstance(link[0], str) or type(link[1]) is not int or
           not 0 <= link[1] < len(messages) for link in links):
        return messages, links
    joined = "\n\n".join(messages)
    if len(joined.encode("utf-16-le")) // 2 > 4096:
        return messages, links
    return (joined,), tuple((identifier, 0) for identifier, _ in links)
