"""PostgreSQL and worker regressions for the opt-in one-way report route."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest

from app_v2.coach_admin import prepare
from app_v2.coach_config import CoachConfig
from app_v2.coach_worker import build_worker
from app_v2.domain.coach_reports import CrossTopicReportPolicy
from app_v2.repositories.source_archive_repo import SourceArchiveRepository
from app_v2.services.coach_ai import ProviderResponse
from app_v2.services.coach_ingestor import ingest_coach_update
from tests_v2.integration.test_coach_lifecycle_postgres import dedicated_database
from tests_v2.integration.test_coach_multigroup_postgres import GROUP_A, GROUP_B, BOT, AUTHOR, GroupSender


DEST, REPORTS, OTHER = 17, 29, 33
POLICY = CrossTopicReportPolicy(GROUP_A, REPORTS, DEST, "UTC")
REQUEST = "Арни, оцени мой последний отчёт."


class ReportProvider:
    def __init__(self):
        self.calls = []
        self.before_return = None

    def complete_json(self, **kw):
        payload=json.loads(kw["messages"][-1]["content"])
        self.calls.append(payload)
        assert payload["phase"]=="generation" and payload["coverage"]["period"] in {"latest","week"}
        assert not payload["conversation"] and not payload["source_backed_memory"]
        reports=[s for s in payload["sources"] if s["source_id"].startswith(f"tgsrc:{GROUP_A}:{REPORTS}:")]
        assert len(reports)==(1 if payload["coverage"]["period"]=="latest" else 2)
        assert all("OWN_SYNTHETIC_REPORT" in report["text"] for report in reports)
        source=reports[0]
        ref={k:source[k] for k in ("source_id","checksum")}
        body=dict(facts=[dict(kind="result",quote=source["text"],**ref)],
                  hypotheses=[],risk_flags=[],first_time_claim=False,recurring_claim=False,
                  action="RESPOND",messages=[dict(text="Учебный макет завершён.",source_refs=[ref])],
                  experiments=[],gaps=[])
        if self.before_return:
            self.before_return()
        return ProviderResponse(json.dumps(body,ensure_ascii=False),100,80,"synthetic-model")


@pytest.fixture
def pilot(dedicated_database,monkeypatch):
    pg,url=dedicated_database
    cfg=CoachConfig(environment="test",enabled=True,ai_enabled=True,group_mode="joined_groups",
        database_url=url,telegram_bot_token=f"{BOT}:synthetic_not_a_live_token",
        webhook_secret="s"*40,openai_api_key="synthetic",bot_user_id=BOT,
        bot_username="synthetic_group_bot",ai_model="synthetic-model",
        daily_cap_microusd=10_000_000,input_price_microusd_per_million=1_000_000,
        output_price_microusd_per_million=2_000_000,max_input_tokens=500_000,max_output_tokens=2000,
        governor_chat_id=GROUP_A,governor_room_topic_id=DEST,
        cross_topic_reports_enabled=True,cross_topic_report_policy=POLICY)
    prepare(cfg)
    at=datetime.now(timezone.utc).replace(microsecond=0)-timedelta(minutes=10)

    class Clock:
        @staticmethod
        def now(tz=None):
            return at+timedelta(hours=1)

    monkeypatch.setattr("app_v2.coach_worker.datetime",Clock)
    with pg.connect(url,autocommit=True) as conn:
        provider,sender=ReportProvider(),GroupSender()
        worker=build_worker(conn,cfg,DEST,chat_id=GROUP_A,sender=sender,provider=provider)
        archive=SourceArchiveRepository(conn,allow_group_messages=True)
        counter=0
        created_dates={}

        def intake(text,*,topic=REPORTS,chat=GROUP_A,author=AUTHOR,edit=False,message_id=None,rich=None):
            nonlocal counter
            counter+=1
            date=int((at+timedelta(seconds=counter)).timestamp())
            mid=message_id or counter
            key=(chat,mid)
            if not edit:
                created_dates[key]=date
            msg=dict(message_id=mid,date=created_dates[key],
                chat={"id":chat,"type":"supergroup","is_forum":True},
                message_thread_id=topic,is_topic_message=True,from_={"id":author,"is_bot":False},
                text=text)
            msg["from"]=msg.pop("from_")
            if rich is not None:
                msg.pop("text")
                msg["rich_message"] = rich
            if edit:
                msg["edit_date"]=date
            update={"update_id":counter,"edited_message" if edit else "message":msg}
            result=ingest_coach_update(update,conn=conn,config=cfg)
            assert result.archived or edit
            return msg["message_id"],result

        def own():
            return intake("Отчёт: OWN_SYNTHETIC_REPORT закончил учебный макет.")[0]

        def request():
            _,res=intake(REQUEST,topic=DEST)
            assert res.queued and res.route=="direct"

        def process():
            assert worker.run_once()
            assert len(provider.calls)==1

        def revoke():
            archive.set_permissions(chat_id=GROUP_A,message_thread_id=REPORTS,
                author_user_id=AUTHOR,actor_user_id=AUTHOR,retain_source=True,
                historical_inference=False,direct_request_group_reply=True)

        def output():
            return conn.execute("SELECT status,text,source_proofs FROM coaching_outputs "
                                "WHERE chat_id=%s AND message_thread_id=%s AND kind='report_reply'",
                                (GROUP_A,DEST)).fetchone()

        yield SimpleNamespace(pg=pg,url=url,conn=conn,cfg=cfg,provider=provider,sender=sender,
            worker=worker,archive=archive,intake=intake,own=own,request=request,process=process,
            revoke=revoke,output=output)


def test_same_author_same_group_only_then_deliver_in_request_topic(pilot):
    pilot.own()
    pilot.intake("Отчёт: OTHER_AUTHOR",author=AUTHOR+1)
    pilot.intake("Отчёт: OTHER_GROUP",chat=GROUP_B)
    pilot.intake("Отчёт: OTHER_TOPIC",topic=OTHER)
    pilot.request()
    pilot.process()
    payload=json.dumps(pilot.provider.calls[0],ensure_ascii=False)
    assert "OWN_SYNTHETIC_REPORT" in payload
    assert all(x not in payload for x in ("OTHER_AUTHOR","OTHER_GROUP","OTHER_TOPIC"))
    pending=pilot.output()
    assert pending[0]=="pending" and len(pending[2])==2
    assert pilot.worker.run_once()
    assert len(pilot.sender.sent)==1
    sent=pilot.sender.sent[0]
    assert (sent.chat_id,sent.message_thread_id,sent.author_user_id)==(GROUP_A,DEST,AUTHOR)
    assert sent.kind=="report_reply" and len(sent.source_proofs)==2
    assert pilot.output()==("sent",None,[])
    assert pilot.conn.execute("SELECT count(*) FROM coach_dialogue_turns WHERE message_thread_id=%s",(DEST,)).fetchone()[0]==0
    assert pilot.conn.execute("SELECT count(*) FROM coach_episodes WHERE message_thread_id=%s",(DEST,)).fetchone()[0]==0


@pytest.mark.parametrize("event",["edit","forget","revoke","disable"])
def test_source_change_after_enqueue_scrubs_unsent_cross_topic_reply(pilot,event):
    mid=pilot.own()
    pilot.request()
    pilot.process()
    assert pilot.output()[0]=="pending"
    if event=="edit":
        pilot.intake("Отчёт: синтетическая правка",edit=True,message_id=mid)
    elif event=="forget":
        pilot.archive.forget_sources(chat_id=GROUP_A,message_thread_id=REPORTS,
            author_user_id=AUTHOR,actor_user_id=AUTHOR,telegram_message_id=mid)
    elif event=="revoke":
        pilot.revoke()
    else:
        pilot.archive.configure_scope(GROUP_A,REPORTS,enabled=False)
    assert pilot.output()==("cancelled",None,[])
    assert not pilot.worker.run_once()
    assert not pilot.sender.sent


def test_source_permission_revoked_during_ai_prevents_output(pilot):
    pilot.own()
    pilot.request()
    pilot.provider.before_return=pilot.revoke
    pilot.process()
    assert pilot.output() is None
    assert not pilot.worker.run_once()
    assert not pilot.sender.sent


def test_denied_or_empty_report_source_gives_notice_without_ai(pilot):
    pilot.own()
    pilot.revoke()
    pilot.request()
    assert pilot.worker.run_once()
    assert not pilot.provider.calls
    assert pilot.worker.run_once()
    assert len(pilot.sender.sent)==1
    assert pilot.sender.sent[0].kind=="notice" and "нет достаточного материала" in pilot.sender.sent[0].text
    assert pilot.sender.sent[0].message_thread_id==DEST


def test_disabling_pilot_after_enqueue_cancels_pending_report_reply(pilot):
    pilot.own()
    pilot.request()
    pilot.process()
    disabled=replace(pilot.cfg,cross_topic_reports_enabled=False)
    worker=build_worker(pilot.conn,disabled,DEST,chat_id=GROUP_A,
                        sender=pilot.sender,provider=pilot.provider)
    assert worker.run_once()
    assert pilot.output()==("cancelled",None,[]) and not pilot.sender.sent


def test_report_source_lock_is_held_until_delivery_boundary(pilot):
    pilot.own()
    pilot.request()
    pilot.process()
    sent=[]
    def sender(output):
        with pilot.pg.connect(pilot.url,autocommit=True) as observer:
            observer.execute("SET lock_timeout='100ms'")
            with pytest.raises(pilot.pg.errors.LockNotAvailable):
                observer.execute("UPDATE source_archive_consents SET historical_inference=FALSE "
                    "WHERE chat_id=%s AND message_thread_id=%s AND author_user_id=%s",
                    (GROUP_A,REPORTS,AUTHOR))
        sent.append(output)
        return {"message_id":7001,"chat":{"id":GROUP_A},
                "message_thread_id":DEST,"is_topic_message":True}
    pilot.worker.sender=SimpleNamespace(send=sender)
    assert pilot.worker.run_once()
    assert len(sent)==1 and pilot.output()==("sent",None,[])
    pilot.revoke()

def test_weekly_request_reads_plain_and_rich_reports(pilot):
    pilot.own()
    pilot.intake(None,rich={"blocks":[{"type":"paragraph","text":"OWN_SYNTHETIC_REPORT второй результат"}]})
    pilot.intake("OTHER_AUTHOR",author=AUTHOR+1)
    _,res=pilot.intake("Дай обратную связь по моим отчётам за неделю",topic=DEST)
    assert res.queued and res.route=="direct"
    pilot.process()
    payload=json.dumps(pilot.provider.calls[0],ensure_ascii=False)
    assert "второй результат" in payload and "учебный макет" in payload
    assert "OTHER_AUTHOR" not in payload
    assert pilot.output()[0]=="pending" and len(pilot.output()[2])==3
    assert pilot.worker.run_once()
    assert len(pilot.sender.sent)==1
    assert "2 из 2" in pilot.sender.sent[0].text
