"""Synthetic cross-topic report contract; no real user data or network."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from app_v2.coach_config import CoachConfigurationError, load_coach_config
from app_v2.domain.coach import SourceProof
from app_v2.domain.coach_reports import CrossTopicReportPolicy, report_intent
from app_v2.repositories.coach_report_repo import ReportSelection
from app_v2.services.coach_engine import CoachEngine
from tests_v2.unit.test_coach_engine import (
    AUTHOR, CHAT, TOPIC, NOW, AI, State, assessment, setup, source,
)


REPORT_TOPIC = TOPIC + 1
POLICY = CrossTopicReportPolicy(CHAT, REPORT_TOPIC, TOPIC, "UTC")
AT = NOW - timedelta(days=1)
QUERY = "Арни, попробуй разобрать мой сегодняшний отчёт."
ENV = {
    "COACH_GROUP_MODE": "joined_groups",
    "COACH_GOVERNOR_CHAT_ID": str(CHAT),
    "COACH_GOVERNOR_ROOM_TOPIC_ID": str(TOPIC),
    "COACH_CROSS_TOPIC_REPORTS_ENABLED": "1",
    "COACH_CROSS_TOPIC_REPORT_CHAT_ID": str(CHAT),
    "COACH_CROSS_TOPIC_REPORT_SOURCE_TOPIC_ID": str(REPORT_TOPIC),
    "COACH_CROSS_TOPIC_REPORT_DESTINATION_TOPIC_ID": str(TOPIC),
    "COACH_CROSS_TOPIC_REPORT_TIMEZONE": "UTC",
}


@pytest.mark.parametrize("text,period", [
    (QUERY, "today"),
    ("Что скажешь о моём вчерашнем отчёте?", "yesterday"),
    ("Арни, оцени мой последний отчет", "latest"),
    ("Дай обратную связь по моему отчёту за сегодня", "today"),
    ("Да, сделай.", None),
    ("Арни, разбери отчёт коллеги", None),
    ("Не надо разбирать мой отчёт", None),
    ("Арни, сравни мои отчёты за неделю", "week"),
    ("Дай обратную связь по моим отчётам за неделю", "week"),
    ("Дай обратную связь по всем моим отчётам", "week"),
    ("Оцени мои отчёты за 7 дней", "week"),
    ("Оцени мои отчёты за прошлую неделю", None),
    ("Сравни мои отчёты и отчёт коллеги", None),
    ("Арни, оцени мой отчёт в этом чате", None),
    ("Арни, «оцени мой отчёт» — это пример команды", None),
    ("Арни, оцени мой отчёт завтра", None),
    ("Арни, оцени мой отчёт за 12.11", None),
])
def test_explicit_report_intent(text, period):
    assert report_intent(text) == period


def test_window_uses_group_calendar_including_dst_and_request_time():
    p = replace(POLICY, timezone_name="Europe/Berlin")
    at = datetime(2026, 10, 25, 22, 30, tzinfo=timezone.utc)
    today = p.window("today", at)
    yesterday = p.window("yesterday", at)
    assert today.since == datetime(2026, 10, 24, 22, tzinfo=timezone.utc)
    assert today.until == at + timedelta(seconds=1)
    assert yesterday.until == today.since
    next_day = p.window("yesterday", at + timedelta(hours=3))
    assert next_day.until - next_day.since == timedelta(hours=25)
    assert p.window("latest", at).limit == 1


def test_configuration_is_one_way_and_has_two_independent_switches():
    cfg = load_coach_config(ENV)
    assert cfg.cross_topic_reports_for(CHAT, TOPIC) == POLICY
    assert cfg.cross_topic_reports_for(CHAT, REPORT_TOPIC) is None
    assert cfg.cross_topic_reports_for(CHAT-1, TOPIC) is None
    assert replace(cfg, governor_chat_id=None).cross_topic_reports_for(CHAT, TOPIC) is None
    assert replace(cfg, governor_room_topic_id=REPORT_TOPIC).cross_topic_reports_for(CHAT, TOPIC) is None
    assert replace(cfg, cross_topic_reports_enabled=False).cross_topic_reports_for(CHAT, TOPIC) is None
    assert load_coach_config({}).cross_topic_reports_for(CHAT, TOPIC) is None


@pytest.mark.parametrize("key,value", [
    ("COACH_CROSS_TOPIC_REPORT_CHAT_ID", ""),
    ("COACH_CROSS_TOPIC_REPORT_CHAT_ID", "123"),
    ("COACH_CROSS_TOPIC_REPORT_SOURCE_TOPIC_ID", str(TOPIC)),
    ("COACH_CROSS_TOPIC_REPORT_TIMEZONE", "Invalid/Zone"),
    ("COACH_CROSS_TOPIC_REPORT_TIMEZONE", ""),
])
def test_invalid_cross_topic_configuration_rejected(key,value):
    with pytest.raises(CoachConfigurationError, match="COACH_CROSS_TOPIC_REPORTS"):
        load_coach_config({**ENV,key:value})


def report(n=20, text="Учебный отчёт: завершил макет.", **kwargs):
    return source(n, text, **{
        "message_thread_id": REPORT_TOPIC,
        "source_id": f"tgsrc:{CHAT}:{REPORT_TOPIC}:{n}:{100+n}",
        "occurred_at": AT-timedelta(hours=1),
        **kwargs,
    })


class Reports:
    def __init__(self, values):
        self.values = values
        self.calls = []
        self.checks = []
        self.revoked = False

    def select(self, author, window):
        assert author == AUTHOR
        self.calls.append(window)
        return ReportSelection(tuple(self.values),len(self.values))

    def valid(self, author, proofs, *, window):
        assert author == AUTHOR
        self.checks.append(tuple(proofs))
        allowed = {SourceProof(s.source_id,s.checksum,s.access_version) for s in self.values
                   if (s.chat_id,s.message_thread_id,s.author_user_id)==(CHAT,REPORT_TOPIC,AUTHOR)}
        return not self.revoked and all(p in allowed for p in proofs)


def case(values, outputs, *, text=QUERY, state=None, mode="direct", enabled=True):
    base,req,state,ai,selector,archive = setup([source(1,text)],state=state,
        ai=AI(outputs),mode=mode)
    reports=Reports(values)
    engine=CoachEngine(archive=archive,state=state,ai=ai,selector=selector,
        report_policy=POLICY if enabled else None, report_sources=reports)
    return engine,req,state,ai,selector,reports


def grounded(payload):
    candidates=[s for s in payload["sources"] if s["source_id"].startswith(f"tgsrc:{CHAT}:{REPORT_TOPIC}:")]
    assert len(candidates)==1
    s=candidates[0]
    ref={k:s[k] for k in ("source_id","checksum")}
    return assessment(payload,facts=[dict(kind="result",quote=s["text"],**ref)],
        messages=[dict(text="По учебному отчёту макет завершён.",source_refs=[ref]),
                  dict(text="Дальше можно проверить итог.",source_refs=[ref])])


def test_cross_topic_reads_only_authorized_own_report_and_reuses_no_memory():
    own=report()
    values=[own,report(21,"Чужой текст",author_user_id=AUTHOR+1),
        report(22,"Другая группа",chat_id=CHAT-1),report(23,"Другая тема",message_thread_id=REPORT_TOPIC+1),
        report(24,"Старый текст",occurred_at=AT-timedelta(days=2)),
        report(25,"Пересланный текст",contains_external_content=True),
        report(26,"Неполный файл",content_kind="document",body_coverage="partial"),
        report(27,"Импорт",source_origin="historical_import")]
    engine,req,state,ai,selector,reports=case(values,[grounded])
    decision=engine.process(req)
    assert decision.action=="RESPOND" and decision.reason=="cross_topic_report"
    assert decision.text=="\n\n".join(decision.messages)
    assert len(ai.calls)==1 and ai.calls[0]["purpose"]=="generation"
    assert len(reports.calls)==1 and reports.calls[0].until==AT+timedelta(seconds=1)
    assert reports.checks and not selector.calls and not state.conversation_calls
    assert not state.saved and not state.offers
    assert {p.source_id for p in decision.dependencies}=={req.source_id,own.source_id}


def test_missing_reports_returns_notice_without_ai_and_no_foreign_proof():
    engine,req,state,ai,_,reports=case([],[])
    decision=engine.process(req)
    assert decision.action=="RESPOND" and decision.reason=="no_authorized_evidence"
    assert "нет достаточного материала" in decision.text
    assert not ai.calls and len(reports.calls)==1
    assert {p.source_id for p in decision.dependencies}=={req.source_id}


def test_no_destination_history_permission_means_no_source_query():
    engine,req,_,ai,_,reports=case([report()],[],state=State(historical_inference=False))
    result=engine.process(req)
    assert result.reason=="no_authorized_evidence" and not reports.calls and not ai.calls


def test_revoked_report_during_provider_call_cannot_publish_or_persist():
    engine,req,state,ai,_,reports=case([report()],[])
    def revoke(payload):
        reports.revoked=True
        return grounded(payload)
    ai.outputs=[revoke]
    result=engine.process(req)
    assert result.action=="SILENCE" and result.reason=="permission_or_source_changed"
    assert not result.messages and not state.saved and not state.offers and len(ai.calls)==1


def test_report_claim_based_only_on_current_request_is_rejected():
    engine,req,state,ai,_,reports=case([report()],[assessment])
    result=engine.process(req)
    assert result.action=="SILENCE" and result.reason=="unprovided_source_ref"
    assert not state.saved and not state.offers and len(ai.calls)==1


def test_model_without_report_facts_gets_neutral_notice_not_invented_analysis():
    def invented(payload):
        return assessment(payload,facts=[],messages=[{"text":"Вымышленный результат","source_refs":[]}])
    engine,req,_,ai,_,reports=case([report()],[invented])
    result=engine.process(req)
    assert result.action=="RESPOND" and result.reason=="cross_topic_report"
    assert "Вымышленный" not in result.text and "конкретных фактов" in result.text


def test_ordinary_dialogue_does_not_read_report_topic():
    engine,req,_,ai,_,reports=case([report()],[assessment,assessment],text="Спасибо, хороший совет.")
    assert engine.process(req).action=="RESPOND"
    assert [c["purpose"] for c in ai.calls]==["assessment","generation"] and not reports.calls


def test_auto_report_and_disabled_pilot_never_read_sibling_topic():
    for kwargs in ({"mode":"auto_report"},{"enabled":False}):
        engine,req,_,ai,_,reports=case([report()],[assessment,assessment],**kwargs)
        engine.process(req)
        assert not reports.calls
