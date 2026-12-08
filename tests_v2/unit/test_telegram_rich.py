"""Synthetic incoming Bot API rich-message regression tests."""
from copy import deepcopy
import pytest
from app_v2.adapters.telegram_archive import archive_message_from_update
from app_v2.adapters.telegram_rich import project_rich_message, rich_routing_message
from app_v2.adapters.telegram_webhook import normalize_update
from app_v2.coach_config import CoachConfig
from app_v2.services.coach_governor import decide_turn
from app_v2.services.coach_ingestor import unsolicited_coaching_candidate

CHAT, BOT, AUTHOR, TOPIC = -999111, 909090002, 7001, 31
CFG = CoachConfig(bot_user_id=BOT, bot_username="synthetic_arny_bot")
PARA = lambda text: {"type": "paragraph", "text": text}

def event(blocks, **extra):
    return {"update_id": 1001, "message": {
        "message_id": 11, "date": 1790000000,
        "from": {"id": AUTHOR, "is_bot": False},
        "chat": {"id": CHAT, "type": "supergroup", "is_forum": True},
        "is_topic_message": True, "message_thread_id": TOPIC,
        "rich_message": {"blocks": blocks}, **extra,
    }}

def read(update):
    normalized = normalize_update(update, bot_username=CFG.bot_username,
                                  bot_user_id=str(BOT), include_rich=True)
    return normalized, archive_message_from_update(normalized)

def test_rich_report_structure_and_immutable_source():
    u = event([
        {"type": "heading", "size": 2, "text": ["Отчёт ", {"type": "bold", "text": "за день"}]},
        {"type": "list", "items": [
            {"label": "1.", "blocks": [PARA(["Закрыл ", {"type": "italic", "text": "задачу"}])]},
            {"label": "2.", "has_checkbox": True, "is_checked": True, "blocks": [
                PARA("План"), {"type": "list", "items": [
                    {"label": "•", "blocks": [PARA("Следующий шаг")]}]}]},
        ]},
        {"type": "table", "caption": "Итоги", "cells": [
            [{"text": "Задача", "is_header": True}, {"text": "Статус"}],
            [{"text": "A"}, {"text": {"type": "bold", "text": "Готово"}}],
        ]},
        {"type": "details", "summary": "Инсайт", "blocks": [
            PARA([{"type": "custom_emoji", "alternative_text": "🙂", "custom_emoji_id": "not-text"},
                  {"type": "url", "text": "ссылка", "url": "https://example.invalid/target"}])]},
    ])
    original = deepcopy(u)
    n, a = read(u)
    expected = "Отчёт за день\n1. Закрыл задачу\n[x] 2. План\n• Следующий шаг\nИтоги\nЗадача\tСтатус\nA\tГотово\nИнсайт\n🙂ссылка"
    assert n.envelope.text == a.available_text == expected
    assert a.content_kind == "rich_message" and a.body_coverage == "full"
    assert a.source_id == f"tgsrc:{CHAT}:{TOPIC}:11:1001" and a.author_user_id == AUTHOR
    assert a.checksum == read(u)[1].checksum
    assert not a.contains_external_content
    assert u == original and n.message == original["message"]
    assert unsolicited_coaching_candidate(n, CFG)
    assert decide_turn(rich_routing_message(n.message), CFG, "request_only").route == "passive"
    assert normalize_update(u).envelope.text is None

@pytest.mark.parametrize("text", ["Отчёт: сделал задачу.", "Арни, помоги с планом.", "Спасибо!"])
def test_plain_and_rich_equivalent(text):
    u = event([PARA({"type": "bold", "text": text})])
    n, a = read(u)
    p = deepcopy(u)
    p["message"].pop("rich_message")
    p["message"]["text"] = text
    plain, source = read(p)
    assert n.envelope.text == plain.envelope.text == a.available_text == source.available_text
    for mode in ("room", "request_only"):
        assert decide_turn(rich_routing_message(n.message), CFG, mode) == decide_turn(plain.message, CFG, mode)

@pytest.mark.parametrize("identity,route", [(BOT, "direct"), (AUTHOR+1, "passive")])
def test_rich_mention_respects_actual_identity(identity, route):
    n, a = read(event([PARA([{"type": "text_mention", "text": "Арни", "user": {
        "id": identity, "first_name": "metadata not text"}}, ", подскажи"])]))
    assert a.available_text == "Арни, подскажи"
    view = rich_routing_message(n.message)
    assert view["entities"] == [{"type": "text_mention", "offset": 0, "length": 4,
                                 "user": {"id": identity}}]
    assert decide_turn(view, CFG, "room").route == route
    assert decide_turn(view, CFG, "request_only").route == route

def test_utf16_offsets():
    r = project_rich_message(event([PARA(["🙂 ", {"type": "text_mention", "text": "Имя",
        "user": {"id": BOT}}])])["message"])
    assert r.mentions[0]["offset"] == 3 and r.mentions[0]["length"] == 3

@pytest.mark.parametrize("kind", ["blockquote", "expandable_blockquote", "pullquote"])
def test_quotes_not_author_evidence(kind):
    q = {"type": kind, "text": "Чужая цитата"} if kind == "pullquote" else {
        "type": kind, "blocks": [PARA("Чужая цитата")]}
    n, a = read(event([q, PARA("Мой комментарий")]))
    assert a.contains_external_content and "Чужая цитата" in a.available_text
    assert n.envelope.text is None and rich_routing_message(n.message)["text"] is None

def test_media_captions_partial():
    n, a = read(event([PARA("Арни, подскажи"), {"type": "photo",
        "photo": [{"file_id": "not-source-text"}], "caption": {"text": "Подпись"}}]))
    assert a.body_coverage == "partial" and a.available_text == "Арни, подскажи\nПодпись"
    assert n.envelope.text is None
    assert n.envelope.metadata["rich_message_status"] == "rich_partial"
    assert "not-source-text" not in repr(a)

@pytest.mark.parametrize("blocks", [
    None, [], ["not block"], [{"type": ["bad"]}], [{"type": "future", "text": "not verified"}],
    [PARA({"type": "future_inline", "text": "not verified"})],
    [PARA("x"*65537)], [PARA("x")]*8193,
    [PARA({"type":"text_mention","text":"Арни","user":{"id":True}})],
    [PARA("before"), {"type": "table", "cells": [{"text": "wrong shape"}]}],
])
def test_malformed_unknown_oversized_fail_closed(blocks):
    n, a = read(event(blocks))
    assert a.body_coverage == "unavailable" and a.available_text is None
    assert n.envelope.text is None and n.envelope.metadata["rich_message_status"] != "rich_complete"

def test_depth_limit():
    nested = "Арни, подскажи"
    for _ in range(40):
        nested = {"type": "bold", "text": nested}
    n, a = read(event([PARA(nested)]))
    assert a.body_coverage == "unavailable" and n.envelope.text is None
    assert n.envelope.metadata["rich_message_status"] == "rich_limit"

def test_competing_bodies():
    for extra in ({"text": "other"}, {"caption": "other"}, {"photo": [{"file_id": "other"}]}):
        n, a = read(event([PARA("report")], **extra))
        assert a is None

def test_reply_and_revision():
    u = event([PARA("Собственный отчёт")], reply_to_message={"message_id": 8,
        "from": {"id": AUTHOR+1, "is_bot": False},
        "rich_message": {"blocks": [PARA("Synthetic nested report")]}})
    n, a = read(u)
    assert a.reply_to_message_id == 8 and a.available_text == "Собственный отчёт"
    assert "Synthetic nested report" not in repr(a)
    edit = deepcopy(u)
    edit["update_id"] += 1
    msg = edit.pop("message")
    msg["edit_date"] = msg["date"] + 30
    msg["rich_message"]["blocks"] = [PARA("Исправленный отчёт")]
    edit["edited_message"] = msg
    _, changed = read(edit)
    assert changed.is_edited and changed.source_id != a.source_id and changed.checksum != a.checksum
    assert changed.author_user_id == a.author_user_id and changed.occurred_at == a.occurred_at

def test_forward_keeps_guard():
    _, a = read(event([PARA("Quoted report")], forward_origin={"type": "user"}))
    assert a.contains_external_content

