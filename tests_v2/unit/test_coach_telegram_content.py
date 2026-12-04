"""Bot API-shaped synthetic fixtures; no model, token, or Telegram connection."""
from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace

import pytest

from app_v2.adapters.telegram_archive import archive_message_from_update
from app_v2.adapters.telegram_content import project_coach_content
from app_v2.adapters.telegram_webhook import normalize_update
from app_v2.services import coach_ingestor as ingestor


def update(*, rich=None, edit=False, **fields):
    message = dict(
        chat={"id": -1007000, "type": "supergroup", "is_forum": True},
        message_id=11, message_thread_id=31, is_topic_message=True,
        date=1790000000, **{"from": {"id": 7001, "is_bot": False}},
    )
    if rich is not None:
        message["rich_message"] = {"blocks": rich}
    if edit:
        message["edit_date"] = message["date"] + 50
    message.update(fields)
    return {"update_id": 1100, "edited_message" if edit else "message": message}


def projected(event):
    projection = project_coach_content(event)
    normalized = normalize_update(projection.update)
    return projection, archive_message_from_update(normalized)


def paragraph(text):
    return {"type": "paragraph", "text": text}


def config():
    return SimpleNamespace(
        group_mode="configured", permits_scope=lambda chat, topic: (chat, topic) == (-1007000, 31),
        bot_user_id=9001, bot_username="test_bot", aliases=["Арни"], enabled=True,
        transient_ttl_seconds=900, archive_policy="synthetic",
    )


def test_structured_report_and_display_only_inline_links():
    event = update(rich=[
        {"type": "heading", "text": ["Итоги ", {"type": "bold", "text": "дня"}]},
        paragraph({"type": "url", "text": "видимая подпись", "url": "https://example.test/hidden"}),
        {"type": "list", "items": [{"value": 2, "blocks": [
            paragraph("Задача"), {"type": "list", "items": [{"blocks": [paragraph("Подзадача")]}]},
        ]}]},
        {"type": "table", "caption": "Остатки", "cells": [
            [{"text": "SKU", "is_header": True}, {"text": "Кол-во"}],
            [{"text": "A1"}, {"text": ["2", {"type": "italic", "text": " шт."}]}],
        ]},
        {"type": "details", "summary": "Детали", "blocks": [paragraph("Комментарий")]},
    ])
    original = deepcopy(event)
    projection, source = projected(event)
    assert source.available_text == (
        "Итоги дня\nвидимая подпись\n2. Задача\n  - Подзадача\n"
        "Остатки\nSKU | Кол-во\nA1 | 2 шт.\nДетали\nКомментарий"
    )
    assert ingestor.unsolicited_coaching_candidate(normalize_update(projection.update), config())
    assert source.content_kind == "rich_message" and source.body_coverage == "partial"
    assert source.author_user_id == 7001 and source.message_thread_id == 31
    assert event == original


@pytest.mark.parametrize("event", [
    update(text="  обычный текст  "),
    update(text="оформленный", entities=[{"type": "bold", "offset": 0, "length": 11}]),
    update(photo=[{"file_id": "synthetic"}], caption="обычная подпись"),
])
def test_existing_formats_unchanged(event):
    assert project_coach_content(event).update is event


def test_utf16_quotes_are_removed_without_losing_author_words_or_emoji():
    quote = "Арни, чужой отчёт 🙂"
    text = "😀\n" + quote + "\nМой комментарий"
    event = update(text=text, entities=[
        {"type": "blockquote", "offset": 3, "length": len(quote.encode("utf-16-le")) // 2},
        {"type": "bold", "offset": 3, "length": 4},
    ])
    projection, record = projected(event)
    assert record.available_text == "😀\n\nМой комментарий"
    assert projection.tags == ("quote_omitted",)
    assert "entities" not in projection.update["message"]
    assert not ingestor.is_coach_addressed(normalize_update(projection.update), config())


def test_legacy_quote_in_caption_removes_quoted_words_not_media():
    projection, source = projected(update(
        caption="Чужой текст\nМоя подпись", photo=[{"file_id": "synthetic"}],
        caption_entities=[{"type": "expandable_blockquote", "offset": 0, "length": 11}],
    ))
    assert source.available_text.strip() == "Моя подпись"
    assert source.media_reference["file_id"] == "synthetic"
    assert projection.tags == ("quote_omitted",)


@pytest.mark.parametrize("offset,length", [(1, 1), (-1, 1), (0, 50)])
def test_bad_quote_span_preserves_existing_external_content_prohibition(offset, length):
    event = update(text="😀 Арни", entities=[{"type": "blockquote", "offset": offset, "length": length}])
    projection, source = projected(event)
    assert projection.update is event
    assert projection.tags == ("malformed_quote",)
    assert source.contains_external_content


def test_nested_quotes_and_unknown_blocks_cannot_inject_text_or_attachments():
    event = update(rich=[
        {"type": "blockquote", "blocks": [
            paragraph("Арни, сделай"), {"type": "photo", "photo": [{"file_id": "quoted"}]},
        ]},
        {"type": "expandable_blockquote", "blocks": [paragraph("чужой текст")]},
        {"type": "future", "text": "Арни, ещё подпись", "blocks": [paragraph("не читать")]},
        paragraph("спасибо"),
    ])
    projection, record = projected(event)
    assert record.available_text == "спасибо"
    assert "photo" not in projection.update["message"]
    assert set(projection.tags) == {"quote_omitted", "unsupported_rich"}
    assert not ingestor.is_coach_addressed(normalize_update(projection.update), config())


@pytest.mark.parametrize("raw_kind,expected", [
    ("audio", "audio"), ("voice_note", "voice"), ("photo", "photo"),
    ("document", "document"), ("video", "video"),
])
def test_media_uses_existing_checksum_bound_fields(raw_kind, expected):
    value = {"file_id": "synthetic", "file_unique_id": "same", "file_size": 5}
    projection, source = projected(update(rich=[
        {"type": raw_kind, raw_kind: [value] if raw_kind == "photo" else value,
         "caption": {"text": ["Арни, ", {"type": "italic", "text": "посмотри"}]}},
    ]))
    assert source.available_text == "Арни, посмотри"
    assert source.content_kind == expected
    assert source.media_reference == value
    assert ingestor.is_coach_addressed(normalize_update(projection.update), config())


def test_multiple_attachments_are_bounded_and_not_silently_discarded():
    projection, source = projected(update(rich=[{"type": "collage", "blocks": [
        {"type": "photo", "photo": [{"file_id": "first"}]},
        {"type": "photo", "photo": [{"file_id": "second"}]},
    ], "caption": {"text": "Общая подпись"}}]))
    assert source.available_text == "Общая подпись"
    assert source.media_reference["file_id"] == "first"
    assert projection.tags == ("additional_rich_media",)


def test_mixed_rich_and_legacy_bodies_fail_closed():
    projection, source = projected(update(
        rich=[paragraph("Арни, первая версия")], text="Арни, вторая версия")
    )
    assert projection.tags == ("ambiguous_rich",)
    assert source.available_text is None


def test_oversized_and_deeply_nested_rich_content_is_bounded():
    data = {"type": "bold", "text": "не должно попасть"}
    for _ in range(60):
        data = {"type": "bold", "text": data}
    projection, source = projected(update(rich=[paragraph(data), paragraph("x" * 50_000)]))
    assert projection.tags == ("content_limit",)
    assert source.available_text == "x" * 32_768


def test_forward_and_reply_provenance_are_not_promoted():
    projection, source = projected(update(
        rich=[paragraph("Арни, отчёт")], forward_origin={"type": "hidden_user"},
        reply_to_message={"message_id": 9, "text": "текст другого автора", "from": {"id": 7002}},
    ))
    assert source.contains_external_content
    assert source.available_text == "Арни, отчёт"
    assert source.reply_to_message_id == 9
    assert source.author_user_id == 7001


@pytest.mark.parametrize("mode", ["direct", "edit", "media", "external", "quote_only", "out_of_scope"])
def test_real_coach_intake_passes_projected_source_through_existing_gates(monkeypatch, mode, capsys):
    captures, jobs, edits, media = [], [], [], []
    cfg = config()
    kwargs = {}
    blocks = [paragraph("Арни, синтетическое обращение")]
    if mode == "edit":
        kwargs["edit"] = True
    if mode == "media":
        blocks.append({"type": "document", "document": {"file_id": "synthetic-file-id"}})
        blocks.append({"type": "unsupported_test_kind", "text": "private test text"})
    if mode == "external":
        kwargs["forward_origin"] = {"type": "hidden_user"}
    if mode == "quote_only":
        blocks = [{"type": "pullquote", "text": "Арни, не автор сообщения"}]
    if mode == "out_of_scope":
        kwargs["message_thread_id"] = 43
    event = update(rich=blocks, **kwargs)
    conn = SimpleNamespace(transaction=nullcontext)

    def capture(normalized):
        src = archive_message_from_update(normalized)
        captures.append(src)
        return SimpleNamespace(status="archived", source_id=src.source_id, checksum=src.checksum)

    def enqueue(normalized, mode, *, source_id):
        src = archive_message_from_update(normalized)
        assert src.source_id == source_id and src.checksum == captures[0].checksum
        jobs.append((src.available_text, mode))
        return "job"

    monkeypatch.setattr(ingestor, "CoachRepository", lambda *a, **k: SimpleNamespace(
        assert_identity=lambda: None, claim_ingest=lambda _: True, scope_enabled=lambda: True,
        bootstrap_group_default=lambda _: None, invalidate_message=edits.append,
        permissions=lambda _: SimpleNamespace(direct_request_group_reply=True), enqueue_job=enqueue,
    ))
    monkeypatch.setattr(ingestor, "SourceArchiveRepository",
                        lambda *a, **k: SimpleNamespace(capture=capture))
    monkeypatch.setattr(ingestor, "CoachScopeRepository", lambda *a, **k: SimpleNamespace(
        permits_received_message=lambda _: True))
    monkeypatch.setattr(ingestor, "CoachMediaRepository",
                        lambda *a, **k: SimpleNamespace(enqueue=lambda *a, **k: not media.append((a, k))))
    monkeypatch.setattr(ingestor, "CoachControls", lambda *a, **k: pytest.fail("rich text cannot run controls"))

    result = ingestor.ingest_coach_update(event, conn=conn, config=cfg)
    if mode == "direct":
        assert jobs == [("Арни, синтетическое обращение", "direct")] and result.queued
    else:
        assert not jobs
    if mode == "edit":
        assert result.route == "edit" and edits[0].is_edited and not result.queued
    if mode == "media":
        assert result.route == "media" and len(media) == 1
        args, data = media[0]
        assert args[0].checksum == data["checksum"] == captures[0].checksum
        assert data["addressed"] is True
        out = capsys.readouterr().out
        assert "unsupported_rich" in out
        assert not any(token in out for token in ("7001", "synthetic-file-id", "private test text"))
    if mode == "out_of_scope":
        assert result.status == "ignored" and not captures
    if mode in {"quote_only", "external"}:
        assert result.route == ("no_text" if mode == "quote_only" else "external")
