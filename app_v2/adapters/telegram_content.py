"""Bounded, offline Telegram content projection for the coach intake only.

Metadata, source identity and scope remain Telegram's original fields. Quoted
speech is not projected as the sender's words. No downloads or model calls.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

_MAX_TEXT = 32_768
_MAX_NODES = 4096
_MAX_DEPTH = 24
_QUOTES = {"blockquote", "expandable_blockquote", "pullquote"}
_INLINE = {
    "bold", "italic", "underline", "strikethrough", "spoiler", "date_time",
    "text_mention", "subscript", "superscript", "marked", "code", "url",
    "email_address", "phone_number", "bank_card_number", "ton_address",
    "mention", "hashtag", "cashtag", "bot_command", "anchor_link", "reference",
    "reference_link",
}
_MEDIA = {
    "photo": ("photo", "photo"), "document": ("document", "document"),
    "video": ("video", "video"), "audio": ("audio", "audio"),
    "voice_note": ("voice_note", "voice"),
}
_OTHER_MEDIA = {"animation", "video_note", "sticker", "live_photo", "paid_media"}


@dataclass(frozen=True)
class CoachContent:
    update: dict[str, Any]
    tags: tuple[str, ...] = ()
    rich: bool = False


class _Rich:
    def __init__(self) -> None:
        self.nodes = _MAX_NODES
        self.chars = _MAX_TEXT
        self.tags: set[str] = set()
        self.media: tuple[str, Any] | None = None

    def _visit(self, depth: int) -> bool:
        if depth > _MAX_DEPTH or self.nodes <= 0 or self.chars <= 0:
            self.tags.add("content_limit")
            return False
        self.nodes -= 1
        return True

    def _seq(self, value: Any) -> list:
        if type(value) is not list:
            self.tags.add("malformed_rich")
            return []
        if len(value) > self.nodes:
            self.tags.add("content_limit")
        return value[:self.nodes]

    def _literal(self, value: str) -> str:
        result = value[:self.chars].replace("\x00", "")
        sanitized = result.encode("utf-8", "replace").decode("utf-8")
        if sanitized != result:
            self.tags.add("malformed_rich")
        result = sanitized
        if len(value) > self.chars:
            self.tags.add("content_limit")
        self.chars -= min(self.chars, len(value))
        return result

    def inline(self, value: Any, depth: int) -> str:
        if not self._visit(depth):
            return ""
        if isinstance(value, str):
            return self._literal(value)
        if isinstance(value, list):
            return "".join(self.inline(part, depth + 1) for part in self._seq(value))
        if not isinstance(value, dict) or not isinstance(value.get("type"), str):
            self.tags.add("malformed_rich")
            return ""
        kind = value["type"]
        if kind in _INLINE:
            # Only visible text, never URL/mention targets or callback payloads.
            return self.inline(value.get("text"), depth + 1)
        if kind == "mathematical_expression" and isinstance(value.get("expression"), str):
            return self._literal(value["expression"])
        if kind in {"custom_emoji", "anchor", "button"}:
            return ""
        self.tags.add("unsupported_rich")
        return ""

    def _optional_text(self, value: Any, depth: int) -> str:
        return "" if value is None else self.inline(value, depth + 1)

    def blocks(self, value: Any, depth: int = 0) -> str:
        return "\n".join(filter(None, (self.block(block, depth + 1)
                                       for block in self._seq(value))))

    def _attachment(self, kind: str, value: Any) -> None:
        original, projected = _MEDIA[kind]
        candidates = self._seq(value) if original == "photo" else [value]
        items = [item for item in candidates if isinstance(item, dict)
                 and isinstance(item.get("file_id"), str)
                 and 0 < len(item["file_id"]) <= 2048]
        if not items:
            self.tags.add("malformed_rich")
        elif self.media is None:
            self.media = (projected, items if original == "photo" else items[0])
        else:
            # Existing source/checksum/job contract admits one attachment.
            # Do not silently schedule more downloads or more paid calls.
            self.tags.add("additional_rich_media")

    def block(self, value: Any, depth: int) -> str:
        if not self._visit(depth):
            return ""
        if not isinstance(value, dict) or not isinstance(value.get("type"), str):
            self.tags.add("malformed_rich")
            return ""
        kind = value["type"]
        if kind in _QUOTES:
            self.tags.add("quote_omitted")
            return ""
        if kind in {"paragraph", "heading", "pre", "footer"}:
            return self.inline(value.get("text"), depth + 1)
        if kind in {"divider", "anchor"}:
            return ""
        if kind == "mathematical_expression" and isinstance(value.get("expression"), str):
            return self._literal(value["expression"])
        if kind in _MEDIA:
            self._attachment(kind, value.get(_MEDIA[kind][0]))
        if kind in _MEDIA or kind in {"collage", "slideshow"}:
            body = self.blocks(value.get("blocks"), depth) if kind in {"collage", "slideshow"} else ""
            caption = value.get("caption")
            if caption is None:
                return body
            if not isinstance(caption, dict):
                self.tags.add("malformed_rich")
                return body
            return "\n".join(filter(None, (body, self.inline(caption.get("text"), depth + 1))))
        if kind == "details":
            return "\n".join(filter(None, (
                self._optional_text(value.get("summary"), depth), self.blocks(value.get("blocks"), depth),
            )))
        if kind == "list":
            lines = []
            for item in self._seq(value.get("items")):
                if not self._visit(depth + 1):
                    break
                if not isinstance(item, dict):
                    self.tags.add("malformed_rich")
                    continue
                body = self.blocks(item.get("blocks"), depth + 1)
                if body:
                    label = item.get("value")
                    prefix = f"{label}." if type(label) is int and 0 < label < 10000 else "-"
                    if item.get("has_checkbox") is True:
                        prefix = "[x]" if item.get("is_checked") is True else "[ ]"
                    lines.append(prefix + " " + body.replace("\n", "\n  "))
            return "\n".join(lines)
        if kind == "table":
            lines = []
            caption = self._optional_text(value.get("caption"), depth)
            if caption:
                lines.append(caption)
            for row in self._seq(value.get("cells")):
                if not self._visit(depth + 1):
                    break
                cells = []
                for cell in self._seq(row):
                    if not self._visit(depth + 1):
                        break
                    if not isinstance(cell, dict):
                        self.tags.add("malformed_rich")
                        cells.append("")
                        continue
                    cells.append(self._optional_text(cell.get("text"), depth + 1))
                if cells:
                    lines.append(" | ".join(cells))
            return "\n".join(lines)
        # In particular: do not flatten thinking, map, buttons or animation.
        self.tags.add("unsupported_rich")
        return ""


def _remove_entity_quotes(text: str, entities: list) -> str | None:
    """Return author-only text; reject uncertain spans rather than leak a quote."""
    raw = text.encode("utf-16-le")
    quote_spans = []
    for entity in entities:
        if not isinstance(entity, dict) or entity.get("type") not in _QUOTES:
            continue
        offset, length = entity.get("offset"), entity.get("length")
        if (type(offset) is not int or type(length) is not int or offset < 0
                or length < 1 or 2 * (offset + length) > len(raw)):
            return None
        start, end = 2 * offset, 2 * (offset + length)
        # Verify the range boundaries separately so a high/low surrogate pair
        # cannot accidentally be rejoined across a malformed quote.
        raw[start:end].decode("utf-16-le")
        quote_spans.append((start, end))
    pieces = []
    cursor = 0
    for start, end in sorted(quote_spans):
        if start > cursor:
            pieces.append(raw[cursor:start].decode("utf-16-le"))
        cursor = max(cursor, end)
    if cursor < len(raw):
        pieces.append(raw[cursor:].decode("utf-16-le"))
    result = []
    for piece in pieces:
        if result and not (result[-1][-1].isspace() or piece[0].isspace()):
            result.append("\n")
        result.append(piece)
    return "".join(result).strip()


def project_coach_content(update: dict[str, Any]) -> CoachContent:
    field = "edited_message" if isinstance(update.get("edited_message"), dict) else "message"
    message = update.get(field)
    if not isinstance(message, dict):
        return CoachContent(update)

    if "rich_message" in message:
        # Refuse competing bodies/media instead of silently re-attributing them.
        occupied = {"text", "caption"} | {v[1] for v in _MEDIA.values()} | _OTHER_MEDIA
        if any(message.get(key) is not None for key in occupied):
            clean = {k: v for k, v in message.items() if k not in occupied}
            clean.pop("entities", None)
            clean.pop("caption_entities", None)
            return CoachContent({**update, field: clean}, ("ambiguous_rich",), rich=True)

        rich = _Rich()
        payload = message["rich_message"]
        if isinstance(payload, dict):
            body = rich.blocks(payload.get("blocks")).strip()
            if len(body) > _MAX_TEXT:
                rich.tags.add("content_limit")
            body = body[:_MAX_TEXT]
        else:
            rich.tags.add("malformed_rich")
            body = ""
        clean = dict(message)
        clean.pop("entities", None)
        clean.pop("caption_entities", None)
        if rich.media is not None:
            media_kind, item = rich.media
            clean[media_kind] = item
            if body:
                clean["caption"] = body
        elif body:
            clean["text"] = body
        return CoachContent({**update, field: clean}, tuple(sorted(rich.tags)), rich=True)

    for body_key, entity_key in (("text", "entities"), ("caption", "caption_entities")):
        body, entities = message.get(body_key), message.get(entity_key)
        if (not isinstance(body, str) or not isinstance(entities, list)
                or not any(isinstance(entity, dict) and entity.get("type") in _QUOTES for entity in entities)):
            continue
        try:
            own_text = _remove_entity_quotes(body, entities)
        except UnicodeError:
            own_text = None
        if own_text is None:
            # Preserve the existing external-content prohibition on invalid spans.
            return CoachContent(update, ("malformed_quote",))
        clean = dict(message)
        clean.pop(entity_key)  # Original UTF-16 offsets cannot address masked text.
        clean[body_key] = own_text or None
        return CoachContent({**update, field: clean}, ("quote_omitted",))

    return CoachContent(update)
