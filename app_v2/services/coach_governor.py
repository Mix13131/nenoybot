"""Deterministic, scoped conversational admission. No LLM, memory or data access."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Literal

ConversationLocation = Literal["legacy", "request_only", "room"]
_ROUTE = Literal["passive", "direct"]

_USERNAME = re.compile(r"(?<![\w@])@([A-Za-z0-9_]{5,32})(?![A-Za-z0-9_])")
# Share the recognized request verbs between initial vocatives and
# requests that follow a closing phrase. Avoid drifting parallel lists.
_REQUEST_ACTIONS = (
    r"помоги(?:те)?|подскажи(?:те)?|объясни(?:те)?|расскажи(?:те)?|"
    r"сравни|разбери|проанализируй|посоветуй|найди|покажи|прочитай|посмотри|"
    r"проверь|оцени|сделай|прокомментируй|дай|скажи|напиши|предложи|можешь|можете"
)
_POLITE_PREFIX = r"(?:пожалуйста[\s,:!—-]+)?"
_ASK = re.compile(
    r"(?i)^" + _POLITE_PREFIX + r"(?:(?:" + _REQUEST_ACTIONS + r"|давай)\b|"
    r"как\b|почему\b|что\b|зачем\b|где\b|когда\b|"
    r"не\s+(?:надо|нужно|комментируй|отвечай|запоминай)|пока\b|стоп\b|"
    r"продолжай\b|забудь\b|спасибо\b|привет\b)"
)
_CLOSURE = re.compile(
    r"(?i)^(?:спасибо(?:\s+большое)?|благодарю|понятно|ясно|ок(?:ей)?|"
    r"договорились|принял(?:а)?|стоп|хватит|всё\s+понятно|доброй\s+ночи|спокойной\s+ночи|"
    r"на\s+сегодня\s+вс[её]|пока\s+вс[её]|вопрос\s+(?:уже\s+)?реш[её]н|"
    r"(?:пока\s+)?не\s+(?:надо|нужно)|нет\s*[, ]*спасибо)"
    r"(?:[\s,!?.—:…]*(?:спасибо|благодарю|вс[её]\s+(?:понятно|отлично)|"
    r"вопрос\s+(?:уже\s+)?реш[её]н|пока\s+не\s+надо|не\s+надо|"
    r"не\s+нужно|договорились|доброй\s+ночи|(?:я\s+)?(?:уже\s+)?разобрал(?:ся|ась)|мы\s+(?:уже\s+)?разобрались))*[\s,!?.—…🙂👍🙏❤️]*$"
)
_DECLINE = re.compile(
    r"(?i)^(?:(?:дружище|бро|друг|приятель)\s*[,!:.]\s*)?"
    r"(?:(?:нет\s*[, ]*спасибо)|(?:пока\s+)?не\s+(?:надо|нужно)|"
    r"вопрос\s+(?:уже\s+)?реш[её]н|на\s+сегодня\s+вс[её]|(?:я\s+)?(?:уже\s+)?разобрал(?:ся|ась)|мы\s+(?:уже\s+)?разобрались)(?=$|[\s,!?.—:…])"
)
_NEW_QUESTION = re.compile(
    r"(?i)\?|\b(?:а\s+(?:как|что|почему)|ещ[её]\s+вопрос)\b|"
    r"(?:[,;.!—]\s*|\b(?:но|а|ещ[её])\s+)" + _POLITE_PREFIX +
    # A bare «давай» can invite ending the conversation, not another answer.
    r"(?:давай\s+(?:лучше\s+)?" + _POLITE_PREFIX + r")?"
    r"(?:" + _REQUEST_ACTIONS + r")\b|"
    # Explicit request for an alternative after declining the previous answer.
    r"(?:[,;.!—]\s*|\b(?:но|а|ещ[её])\s+)" + _POLITE_PREFIX +
    r"давай\s+(?:лучше\s+)?(?:другой|ещ[её]\s+один|следующий|новый)\s+вариант\b"
)


@dataclass(frozen=True)
class TurnDecision:
    route: _ROUTE
    reason: str
    addressed: bool = False
    protected: bool = False


def scope_mode(config, chat_id: int, topic_id: int) -> ConversationLocation:
    """One designated room. All other admitted scopes are request-only.

    No room pair means the candidate remains disabled. The room must never
    be identified by its title or by a topic ID without the matching chat ID.
    """
    room_chat = getattr(config, "governor_chat_id", None)
    room_topic = getattr(config, "governor_room_topic_id", None)
    if room_chat is None and room_topic is None:
        return "legacy"
    if (type(room_chat) is not int or room_chat >= 0
            or type(room_topic) is not int or room_topic <= 0):
        # A partial/invalid runtime configuration must not broaden initiative.
        return "request_only"
    return "room" if (chat_id, topic_id) == (room_chat, room_topic) else "request_only"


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
    return reply.get("from") if isinstance(reply.get("from"), dict) else {}


_RELATIVE_CLAUSE = re.compile(r"(?i)^(?:котор[а-яё]+|чей|чья|чь[её]|чьи)\b")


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
            direct = (not body or tail.lstrip().startswith((",", ":", "!", "?", "—"))
                      or bool(_ASK.match(body)))
            direct = direct and not _RELATIVE_CLAUSE.match(body)
            return direct, body if direct else text
    return False, text


def _address_prefix(prefix: str) -> bool:
    prefix = prefix.strip()
    return not prefix or (len(prefix) <= 32 and prefix.endswith(",") and bool(_ASK.match(prefix)))


def _mention_flags(message: dict, config, text: str) -> tuple[bool, bool, bool]:
    username = (getattr(config, "bot_username", None) or "").lstrip("@").casefold()
    bot_id = getattr(config, "bot_user_id", None)
    matches = tuple(_USERNAME.finditer(text))
    other_named = any(m.group(1).casefold() != username for m in matches)
    # A username inside the subject of a question is not a vocative.
    leading_entity = False
    for mention in matches:
        if mention.group(1).casefold() != username:
            continue
        prefix = text[:mention.start()].strip()
        suffix = text[mention.end():].lstrip()
        if (prefix and _address_prefix(prefix) and
                (not suffix or suffix.startswith((",", ":", "!", "?", "—")))
                and not _RELATIVE_CLAUSE.match(suffix.lstrip(" ,:!?.—-"))):
            leading_entity = True
    other_target = any(m.group(1).casefold() != username and _address_prefix(text[:m.start()])
                       for m in _USERNAME.finditer(text))
    for key in ("entities", "caption_entities"):
        entities = message.get(key)
        if not isinstance(entities, list):
            continue
        for entity in entities:
            if not isinstance(entity, dict) or entity.get("type") != "text_mention":
                continue
            user = entity.get("user")
            identity = user.get("id") if isinstance(user, dict) else None
            offset, length = entity.get("offset"), entity.get("length")
            raw = (message.get("text") or message.get("caption") or "")
            target = False
            if isinstance(raw, str) and type(offset) is int and type(length) is int:
                try:
                    encoded = raw.encode("utf-16-le")
                    if 0 <= offset < offset + length <= len(encoded)//2:
                        prefix = encoded[:offset*2].decode("utf-16-le")
                        span = encoded[offset*2:(offset+length)*2].decode("utf-16-le")
                        target = _address_prefix(prefix) and bool(span.strip())
                        if type(identity) is int and bot_id is not None and identity == bot_id:
                            suffix = encoded[(offset+length)*2:].decode("utf-16-le").lstrip()
                            target = target and not _RELATIVE_CLAUSE.match(suffix.lstrip(" ,:!?.—-"))
                            if not prefix.strip():
                                target = target and (not suffix or suffix.startswith((",", ":", "!", "?", "—"))
                                                     or bool(_ASK.match(suffix)))
                except UnicodeError:
                    pass
            if type(identity) is int and bot_id is not None and identity == bot_id:
                leading_entity |= target
            else:
                other_named = True
                other_target |= target
    return other_named, leading_entity, other_target


def decide_turn(message: dict, config, mode: ConversationLocation, *, media=False,
                explicit_direct=False, protected=False) -> TurnDecision:
    if mode == "legacy":
        raise ValueError("Legacy routing must use the existing intake policy")
    text = _body(message)
    leading, body = _leading_address(text, config)
    reply = _reply_target(message)
    bot_id = getattr(config, "bot_user_id", None)
    replied_to_bot = bool(reply and bot_id is not None and reply.get("id") == bot_id
                          and reply.get("is_bot") is True)
    replied_to_other = reply is not None and not replied_to_bot
    other_named, leading_entity, other_target = _mention_flags(message, config, text)
    # A reference to another person inside the dedicated room can be a
    # subject of conversation. In other topics require an unambiguous address.
    protected = bool(protected or replied_to_other or other_target)
    # A Telegram text_mention identifying a different addressee takes
    # precedence over a coincidentally matching display name or alias.
    # A specific vocative overrides an enclosing reply to another person.
    # An incidental mention of the bot never overrides another addressee.
    username = (getattr(config, "bot_username", None) or "").lstrip("@")
    # Explicit slash command addressed to this bot remains a deliberate
    # privacy/control request even when sent in reply to a human message.
    targeted_command = bool(username and re.match(
        r"(?i)^/[a-z0-9_]+@" + re.escape(username) + r"(?=$|\s)", text))
    direct = bool(not other_target and (leading or explicit_direct or targeted_command or
                  leading_entity or (replied_to_bot and not protected)))
    if not direct and mode != "room" and other_named:
        protected = True
    in_room = mode == "room" and not protected
    if (direct or in_room) and body and (_CLOSURE.fullmatch(body) or
                            (_DECLINE.match(body) and not _NEW_QUESTION.search(body))):
        return TurnDecision("passive", "governor_closed", direct, protected)
    if direct:
        return TurnDecision("direct", "governor_direct", True, protected)
    if protected:
        return TurnDecision("passive", "governor_human_conversation", False, True)
    if in_room and (media or any(char.isalnum() for char in text) or "?" in text):
        # The room itself is an invitation. Short replies, greetings and
        # attachments do not require a bot mention or any length threshold.
        return TurnDecision("direct", "governor_room")
    return TurnDecision("passive", "governor_request_required")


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
    # Separate experiment-bearing messages are separately selectable by
    # Telegram reply. Packing them would lose that existing interaction.
    if len({part for _, part in links}) > 1:
        return messages, links
    joined = "\n\n".join(messages)
    if len(joined.encode("utf-16-le")) // 2 > 4096:
        return messages, links
    return (joined,), tuple((identifier, 0) for identifier, _ in links)
