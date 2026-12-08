"""Bounded text projection of incoming Bot API 10.5 rich messages.

Only documented human-visible text is traversed. No URL targets, callback
data, user names from metadata or media bytes become source text.
https://core.telegram.org/bots/api#richtext
https://core.telegram.org/bots/api#richblock
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

_MAX_DEPTH = 32
_MAX_NODES = 8192
_MAX_UTF16 = 65536
_INLINE = frozenset({
    "bold", "italic", "underline", "strikethrough", "spoiler", "date_time",
    "text_mention", "subscript", "superscript", "marked", "code", "url",
    "email_address", "phone_number", "bank_card_number", "ton_address",
    "mention", "hashtag", "cashtag", "bot_command", "anchor_link",
    "reference", "reference_link",
})
_MEDIA = frozenset({"map", "animation", "audio", "document", "photo", "video", "voice_note"})
_QUOTES = frozenset({"blockquote", "expandable_blockquote", "pullquote"})


@dataclass(frozen=True)
class RichProjection:
    text: str | None
    coverage: str
    external: bool = False
    mentions: tuple[dict[str, Any], ...] = ()
    reason: str = "none"


class _Invalid(ValueError):
    pass


class _Builder:
    def __init__(self) -> None:
        self.parts: list[str] = []
        self.units = 0
        self.nodes = 0
        self.external = False
        self.partial = False
        self.mentions: list[dict[str, Any]] = []

    def step(self, depth: int) -> None:
        self.nodes += 1
        if depth > _MAX_DEPTH or self.nodes > _MAX_NODES:
            raise _Invalid("rich_limit")

    def emit(self, value: object) -> None:
        if not isinstance(value, str) or "\x00" in value:
            raise _Invalid("rich_invalid_text")
        if len(value) > _MAX_UTF16:
            raise _Invalid("rich_limit")
        try:
            units = len(value.encode("utf-16-le")) // 2
        except UnicodeError:
            raise _Invalid("rich_invalid_text") from None
        self.units += units
        if self.units > _MAX_UTF16:
            raise _Invalid("rich_limit")
        self.parts.append(value)

    @staticmethod
    def kind(node: object) -> str:
        if not isinstance(node, dict) or not isinstance(node.get("type"), str):
            raise _Invalid("rich_invalid_node")
        return node["type"]

    @staticmethod
    def array(value: object) -> list:
        if not isinstance(value, list):
            raise _Invalid("rich_invalid_array")
        if len(value) > _MAX_NODES:
            raise _Invalid("rich_limit")
        return value

    def inline(self, node: object, depth: int) -> None:
        self.step(depth)
        if isinstance(node, str):
            self.emit(node)
        elif isinstance(node, list):
            for item in self.array(node):
                self.inline(item, depth + 1)
        else:
            kind = self.kind(node)
            if kind in _INLINE:
                start = self.units
                self.inline(node.get("text"), depth + 1)
                if kind == "text_mention":
                    user = node.get("user")
                    identity = user.get("id") if isinstance(user, dict) else None
                    if type(identity) is not int or identity <= 0 or self.units == start:
                        raise _Invalid("rich_invalid_mention")
                    self.mentions.append({"type": "text_mention", "offset": start,
                                          "length": self.units-start, "user": {"id": identity}})
            elif kind == "custom_emoji":
                self.emit(node.get("alternative_text"))
            elif kind == "mathematical_expression":
                self.emit(node.get("expression"))
            elif kind == "anchor":
                return  # invisible navigation metadata
            elif kind == "button":
                self.partial = True  # never interpret a button action as a request
            else:
                raise _Invalid("rich_unknown_inline")

    def blocks(self, value: object, depth: int) -> None:
        self.step(depth)
        for i, block in enumerate(self.array(value)):
            if i:
                self.emit("\n")
            self.block(block, depth + 1)

    def credit(self, node: dict, depth: int) -> None:
        if "credit" in node:
            self.external = True
            self.emit("\n")
            self.inline(node["credit"], depth + 1)

    def caption(self, node: dict, depth: int) -> None:
        if "caption" in node:
            cap = node["caption"]
            self.step(depth)
            if not isinstance(cap, dict):
                raise _Invalid("rich_invalid_caption")
            self.inline(cap.get("text"), depth + 1)
            self.credit(cap, depth + 1)

    def block(self, node: object, depth: int) -> None:
        self.step(depth)
        kind = self.kind(node)
        if kind in {"paragraph", "heading", "pre", "footer"}:
            self.inline(node.get("text"), depth + 1)
        elif kind == "mathematical_expression":
            self.emit(node.get("expression"))
        elif kind in {"divider", "anchor"}:
            return
        elif kind == "list":
            for i, item in enumerate(self.array(node.get("items"))):
                self.step(depth + 1)
                if not isinstance(item, dict):
                    raise _Invalid("rich_invalid_item")
                if i:
                    self.emit("\n")
                if item.get("has_checkbox") is True:
                    self.emit("[x] " if item.get("is_checked") is True else "[ ] ")
                label = item.get("label")
                if not isinstance(label, str):
                    raise _Invalid("rich_invalid_label")
                if label:
                    self.emit(label)
                    self.emit(" ")
                self.blocks(item.get("blocks"), depth + 2)
        elif kind == "table":
            if "caption" in node:
                self.inline(node["caption"], depth + 1)
                self.emit("\n")
            for i, row in enumerate(self.array(node.get("cells"))):
                self.step(depth + 1)
                if i:
                    self.emit("\n")
                for j, cell in enumerate(self.array(row)):
                    self.step(depth + 2)
                    if not isinstance(cell, dict):
                        raise _Invalid("rich_invalid_cell")
                    if j:
                        self.emit("\t")
                    if "text" in cell:
                        self.inline(cell["text"], depth + 3)
        elif kind in _QUOTES:
            self.external = True
            if kind == "pullquote":
                self.inline(node.get("text"), depth + 1)
            else:
                self.blocks(node.get("blocks"), depth + 1)
            self.credit(node, depth + 1)
        elif kind == "details":
            self.inline(node.get("summary"), depth + 1)
            self.emit("\n")
            self.blocks(node.get("blocks"), depth + 1)
        elif kind in {"collage", "slideshow"}:
            self.partial = True
            self.blocks(node.get("blocks"), depth + 1)
            self.emit("\n")
            self.caption(node, depth + 1)
        elif kind in _MEDIA:
            self.partial = True
            self.caption(node, depth + 1)
        elif kind == "buttons":
            self.partial = True
        else:
            raise _Invalid("rich_unknown_block")


def project_rich_message(message: dict) -> RichProjection:
    if "rich_message" not in message:
        return RichProjection(None, "unavailable", reason="not_rich")
    if any(message.get(key) is not None for key in ("text", "caption")):
        return RichProjection(None, "unavailable", reason="rich_conflicting_bodies")
    rich = message["rich_message"]
    if not isinstance(rich, dict):
        return RichProjection(None, "unavailable", reason="rich_invalid_root")
    builder = _Builder()
    try:
        builder.blocks(rich.get("blocks"), 0)
    except _Invalid as exc:
        # Never route a truncated command or misattribute an unknown block.
        return RichProjection(None, "unavailable", external=builder.external, reason=str(exc))
    text = "".join(builder.parts)
    if not text.strip():
        return RichProjection(None, "unavailable", external=builder.external, reason="rich_empty")
    return RichProjection(text, "partial" if builder.partial else "full",
                          builder.external, tuple(builder.mentions),
                          "rich_partial" if builder.partial else "rich_complete")


def rich_routing_message(message: dict) -> dict:
    """A temporary routing view only. Keep the authenticated source unchanged."""
    if "rich_message" not in message:
        return message
    projection = project_rich_message(message)
    return {**message, "text": projection.text if projection.coverage == "full"
            and not projection.external else None,
            "caption": None, "entities": list(projection.mentions) if projection.coverage == "full"
            and not projection.external else [], "caption_entities": []}

