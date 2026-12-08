from dataclasses import replace
from types import SimpleNamespace

import pytest

from app_v2.coach_config import CoachConfig, CoachConfigurationError, load_coach_config
from app_v2.services.coach_governor import compact_reply, decide_turn, scope_mode
from app_v2.coach_worker import CoachWorker

BOT, CHAT, BALANCED, ROOM, REPORTS = 909090002, -9991234, 17, 18, 19
CFG = CoachConfig(bot_user_id=BOT, bot_username="synthetic_arny_bot",
                  governor_chat_id=CHAT, governor_start_epoch=1, governor_balanced_topic_ids=(BALANCED,),
                  governor_dialogue_topic_ids=(ROOM,))
HUMAN = {"message_id": 900, "from": {"id": 501, "is_bot": False}}
BOT_REPLY = {"message_id": 901, "from": {"id": BOT, "is_bot": True}}


@pytest.mark.parametrize("text,mode,extra,route", [
    ("Отчёт за день: выполнил три задачи, завтра продолжу проект.", "observe", {}, "passive"),
    ("Сегодня я заметил, что работа над задачей заняла много времени.", "balanced", {}, "passive"),
    ("Наконец-то нашёл интересный публичный канал, буду читать.", "balanced", {}, "passive"),
    ("Арни, помоги составить план", "observe", {}, "direct"),
    ("Арни мешает обсуждению, нужно поменять настройки", "balanced", {}, "passive"),
    ("@synthetic_arny_bot помоги сформулировать вопрос", "observe", {}, "direct"),
    ("Сегодня мы обсуждали @synthetic_arny_bot и настройки группы", "balanced", {}, "passive"),
    ("Подскажи, @synthetic_arny_bot, как лучше действовать?", "observe", {}, "direct"),
    ("@another_person, подскажи, как лучше действовать", "balanced", {}, "passive"),
    ("@another_person, у тебя есть мнение об @synthetic_arny_bot?", "balanced", {}, "passive"),
    ("Коллеги, подскажите, как лучше организовать обсуждение?", "balanced", {}, "auto_report"),
    ("Кто-нибудь может помочь разобраться с новой задачей?", "balanced", {}, "auto_report"),
    ("Коллеги, подскажите, как лучше организовать обсуждение?", "observe", {}, "passive"),
    ("Коллеги, подскажите, как лучше организовать обсуждение?", "balanced",
     {"reply_to_message": HUMAN}, "passive"),
    ("Арни, как лучше организовать обсуждение?", "balanced", {"reply_to_message": HUMAN}, "direct"),
    ("Как это проверить?", "observe", {"reply_to_message": BOT_REPLY}, "direct"),
    ("Спасибо!", "observe", {"reply_to_message": BOT_REPLY}, "passive"),
    ("Арни, пока не надо, вопрос решён.", "balanced", {}, "passive"),
    ("Дружище, не надо, спасибо! Я уже разобрался.", "balanced",
     {"reply_to_message": BOT_REPLY}, "passive"),
    ("Спасибо, а как проверить второй вариант?", "observe", {"reply_to_message": BOT_REPLY}, "direct"),
    ("Не надо, но подскажи другой вариант", "observe", {"reply_to_message": BOT_REPLY}, "direct"),
    ("Помоги с планом на завтра", "dialogue", {}, "direct"),
    ("Спасибо", "dialogue", {}, "passive"),
    ("https://example.invalid/a", "dialogue", {}, "passive"),
    ("Нужно обсудить это между собой", "dialogue", {"reply_to_message": HUMAN}, "passive"),
    ("У меня есть уточнение к твоему вопросу", "dialogue",
     {"entities": [{"type":"text_mention","offset":0,"length":4,"user":{"id":501}}]}, "passive"),
    ("Помощник, подскажи", "observe",
     {"entities": [{"type":"text_mention","offset":0,"length":8,"user":{"id":BOT}}]}, "direct"),
])
def test_governor_turns(text, mode, extra, route):
    assert decide_turn({"text": text, **extra}, CFG, mode).route == route


def test_forum_root_not_human_reply():
    message={"text":"Коллеги, подскажите, как решить вопрос?",
             "is_topic_message":True,"message_thread_id":BALANCED,
             "reply_to_message":{"message_id":BALANCED,"from":{"id":501,"is_bot":False}}}
    assert decide_turn(message, CFG, "balanced").route == "auto_report"


def test_media_policy_does_not_turn_visual_description_into_invitation():
    assert decide_turn({"text":"Коллеги, подскажите, как решить вопрос?"},
                       CFG,"balanced",media=True).route == "passive"
    assert decide_turn({"text":"Арни, помоги с планом"},
                       CFG,"observe",media=True).route == "direct"
    assert decide_turn({"text":"Арни, помоги с планом"},CFG,"observe",
                       media=True,protected=True).route == "direct"
    assert decide_turn({"text":"Я выполнил несколько рабочих задач."},CFG,"dialogue",
                       media=True).route == "passive"
    assert decide_turn({"text":"Спасибо!"},CFG,"observe",media=True,
                       explicit_direct=True).reason == "governor_closed"


def test_exact_scope_and_default_observer():
    assert scope_mode(CFG, CHAT, BALANCED) == "balanced"
    assert scope_mode(CFG, CHAT, ROOM) == "dialogue"
    assert scope_mode(CFG, CHAT, REPORTS) == "observe"
    assert scope_mode(CFG, CHAT-1, BALANCED) == "legacy"
    assert scope_mode(CoachConfig(), CHAT, BALANCED) == "legacy"


def test_environment_requires_explicit_group_and_disjoint_topics():
    with pytest.raises(CoachConfigurationError):
        load_coach_config({"COACH_GOVERNOR_BALANCED_TOPIC_IDS":"17"})
    with pytest.raises(CoachConfigurationError):
        load_coach_config({"COACH_GROUP_MODE":"joined_groups","COACH_GOVERNOR_CHAT_ID":str(CHAT),"COACH_GOVERNOR_START_EPOCH":"1",
                           "COACH_GOVERNOR_BALANCED_TOPIC_IDS":"17","COACH_GOVERNOR_DIALOGUE_TOPIC_IDS":"17"})
    with pytest.raises(CoachConfigurationError):
        load_coach_config({"COACH_GROUP_MODE":"joined_groups","COACH_GOVERNOR_CHAT_ID":"1"})
    with pytest.raises(CoachConfigurationError):
        load_coach_config({"COACH_GROUP_MODE":"joined_groups","COACH_GOVERNOR_CHAT_ID":str(CHAT),"COACH_GOVERNOR_START_EPOCH":"1",
                           "COACH_GOVERNOR_BALANCED_TOPIC_IDS":"-1"})
    cfg=load_coach_config({"COACH_GROUP_MODE":"joined_groups","COACH_GOVERNOR_CHAT_ID":str(CHAT),"COACH_GOVERNOR_START_EPOCH":"1",
                           "COACH_GOVERNOR_BALANCED_TOPIC_IDS":"17","COACH_GOVERNOR_DIALOGUE_TOPIC_IDS":"18"})
    assert scope_mode(cfg, CHAT, BALANCED) == "balanced"
    assert scope_mode(cfg, CHAT, ROOM) == "dialogue"


def test_compaction_preserves_every_character_and_experiment_association():
    assert compact_reply(("Первый вывод.", "Второй вывод."), (("a",0),("b",1))) == (
        ("Первый вывод.\n\nВторой вывод.",), (("a",0),("b",0)))
    # Telegram counts UTF-16 code units, not Python codepoints.
    messages=("🙂"*1500, "🙂"*1000)
    assert compact_reply(messages, (("a",1),)) == (messages, (("a",1),))
    assert compact_reply(("a","b"), (("bad",2),)) == (("a","b"), (("bad",2),))


class Repo:
    def __init__(self, mode, text, *, fresh=True):
        self.job=SimpleNamespace(id="synthetic-job", mode=mode,current_text=text,
            recovery_attempt=0,chat_id=CHAT,message_thread_id=BALANCED,author_user_id=501,
            source_id="synthetic-source",source_checksum="a"*64,consent_version=1,
            window_days=7,public_confirmed=False)
        self.pending=self.job
        self.fresh=fresh
        self.completed=[]
        self.outputs=[]
        self.claim_options=[]
    def assert_identity(self): pass
    def claim_output(self): return None
    def claim_job(self, **kw):
        self.claim_options.append(kw); job,self.pending=self.pending,None;return job
    def job_is_current(self,job): return True
    def invitation_is_current(self,job_id,*,not_before): return self.fresh and not_before==1
    def complete_job(self,job,*,reason): self.completed.append(reason)
    def enqueue_outputs(self,job,texts,**kw): self.outputs.append((texts,kw))


def test_worker_never_calls_ai_for_superseded_or_legacy_auto_report():
    for mode,text,fresh in [("observe","Коллеги, подскажите, как быть?",True),
                            ("balanced","Коллеги, подскажите, как быть?",False),
                            ("balanced","Сегодня много работал над проектом",True)]:
        repo=Repo("auto_report",text,fresh=fresh)
        worker=CoachWorker(repo,engine=SimpleNamespace(process=lambda req: pytest.fail("AI reached")),
            sender=None,maintenance_enabled=False,governor_mode=mode,governor_start_epoch=1)
        assert worker.run_once()
        assert repo.completed==["governor_invitation_superseded"]
        assert not repo.outputs
        assert repo.claim_options==([{"auto_grace_seconds":12}] if mode=="balanced" else [{}])


def test_worker_preserves_source_proofs_and_merges_only_reply_bubbles():
    repo=Repo("direct","Арни, помоги")
    proof=("unchanged-proof",)
    decision=SimpleNamespace(messages=("Первое","Второе"),action="RESPOND",
        reason="source_backed_decision",dependencies=proof,experiment_links=(("experiment",1),))
    worker=CoachWorker(repo,engine=SimpleNamespace(process=lambda req:decision),sender=None,
        maintenance_enabled=False,governor_mode="observe")
    assert worker.run_once()
    assert repo.outputs==[(("Первое\n\nВторое",),{"source_proofs":proof,"kind":"reply",
                                                    "experiment_links":(("experiment",0),)})]
