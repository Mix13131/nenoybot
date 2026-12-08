from types import SimpleNamespace

import pytest

from app_v2.coach_config import CoachConfig, CoachConfigurationError, load_coach_config
from app_v2.services.coach_governor import compact_reply, decide_turn, scope_mode
from app_v2.coach_worker import CoachWorker

BOT, CHAT, GENERAL, ROOM, REPORTS = 909090002, -9991234, 17, 18, 19
CFG = CoachConfig(bot_user_id=BOT, bot_username="synthetic_arny_bot",
                  governor_chat_id=CHAT, governor_room_topic_id=ROOM)
HUMAN = {"message_id": 900, "from": {"id": 501, "is_bot": False}}
BOT_REPLY = {"message_id": 901, "from": {"id": BOT, "is_bot": True}}


@pytest.mark.parametrize("text,mode,extra,route", [
    ("Отчёт за день: выполнил три задачи, завтра продолжу проект.", "request_only", {}, "passive"),
    ("Сегодня я заметил, что работа над задачей заняла много времени.", "request_only", {}, "passive"),
    ("Наконец-то нашёл интересный публичный канал, буду читать.", "request_only", {}, "passive"),
    ("Арни, помоги составить план", "request_only", {}, "direct"),
    ("Арни мешает обсуждению, нужно поменять настройки", "request_only", {}, "passive"),
    ("@synthetic_arny_bot помоги сформулировать вопрос", "request_only", {}, "direct"),
    ("Сегодня мы обсуждали @synthetic_arny_bot и настройки группы", "request_only", {}, "passive"),
    ("Как настроить уведомления для @synthetic_arny_bot?", "request_only", {}, "passive"),
    ("@synthetic_arny_bot работает хорошо", "request_only", {}, "passive"),
    ("Арни, забудь мои сообщения", "request_only",
     {"entities":[{"type":"text_mention","offset":0,"length":4,"user":{"id":501}}]}, "passive"),
    ("Арни, /forget", "room",
     {"entities":[{"type":"text_mention","offset":0,"length":4,"user":{"id":501}}]}, "passive"),
    ("Спасибо, я уже разобрался.", "request_only", {"reply_to_message":BOT_REPLY}, "passive"),
    ("Я уже разобралась, подскажи другой вариант", "room", {}, "direct"),
    ("Объясни идею @another_person", "request_only", {"reply_to_message":BOT_REPLY}, "direct"),
    ("Подскажи, @synthetic_arny_bot, как лучше действовать?", "request_only", {}, "direct"),
    ("Подскажите, @synthetic_arny_bot, который здесь с утра, уже работает?", "request_only", {}, "passive"),
    ("Арни, который помогает с задачами, уже работает?", "request_only", {}, "passive"),
    ("/forget@synthetic_arny_bot", "request_only", {"reply_to_message":HUMAN}, "direct"),
    ("Я уже разобрался, предложи следующий шаг.", "request_only", {"reply_to_message":BOT_REPLY}, "direct"),
    ("@another_person, подскажи, как лучше действовать", "request_only", {}, "passive"),
    ("@another_person, у тебя есть мнение об @synthetic_arny_bot?", "request_only", {}, "passive"),
    ("Коллеги, подскажите, как лучше организовать обсуждение?", "request_only", {}, "passive"),
    ("Кто-нибудь может помочь разобраться с новой задачей?", "request_only", {}, "passive"),
    ("Коллеги, подскажите, как лучше организовать обсуждение?", "request_only", {}, "passive"),
    ("Коллеги, подскажите, как лучше организовать обсуждение?", "request_only",
     {"reply_to_message": HUMAN}, "passive"),
    ("Арни, как лучше организовать обсуждение?", "request_only", {"reply_to_message": HUMAN}, "direct"),
    ("Как это проверить?", "request_only", {"reply_to_message": BOT_REPLY}, "direct"),
    ("Спасибо!", "request_only", {"reply_to_message": BOT_REPLY}, "passive"),
    ("Арни, пока не надо, вопрос решён.", "request_only", {}, "passive"),
    ("Дружище, не надо, спасибо! Я уже разобрался.", "request_only",
     {"reply_to_message": BOT_REPLY}, "passive"),
    ("Спасибо, а как проверить второй вариант?", "request_only", {"reply_to_message": BOT_REPLY}, "direct"),
    ("Не надо, но подскажи другой вариант", "request_only", {"reply_to_message": BOT_REPLY}, "direct"),
    ("Помоги с планом на завтра", "room", {}, "direct"),
    ("Спасибо", "room", {}, "passive"),
    ("https://example.invalid/a", "room", {}, "direct"),
    ("Нужно обсудить это между собой", "room", {"reply_to_message": HUMAN}, "passive"),
    ("У меня есть уточнение к твоему вопросу", "room",
     {"entities": [{"type":"text_mention","offset":0,"length":4,"user":{"id":501}}]}, "passive"),
    ("Привет", "room", {}, "direct"),
    ("Да", "room", {}, "direct"),
    ("Давай", "room", {}, "direct"),
    ("Продолжай", "room", {}, "direct"),
    ("Стоп", "room", {}, "passive"),
    ("Арни, хватит", "request_only", {}, "passive"),
    ("Привет", "request_only", {}, "passive"),
    ("Давай", "request_only", {}, "passive"),
    ("Арни, посмотри", "request_only", {}, "direct"),
    ("Арни, не надо длинный текст, дай пример", "room", {}, "direct"),
    ("Как тебе идея @another_person?", "room", {}, "direct"),
    ("Подскажи, @another_person, как поступить?", "room", {}, "passive"),
    ("Что думаешь?", "room", {"reply_to_message":{"message_id":900}}, "passive"),
    ("Помощник, подскажи", "request_only",
     {"entities": [{"type":"text_mention","offset":0,"length":8,"user":{"id":BOT}}]}, "direct"),
])
def test_governor_turns(text, mode, extra, route):
    assert decide_turn({"text": text, **extra}, CFG, mode).route == route


def test_forum_root_not_human_reply():
    message={"text":"Коллеги, подскажите, как решить вопрос?",
             "is_topic_message":True,"message_thread_id":GENERAL,
             "reply_to_message":{"message_id":GENERAL,"from":{"id":501,"is_bot":False}}}
    assert decide_turn(message, CFG, "request_only").route == "passive"
    assert decide_turn(message, CFG, "room").route == "direct"


def test_media_policy_does_not_turn_visual_description_into_invitation():
    assert decide_turn({"text":"Коллеги, подскажите, как решить вопрос?"},
                       CFG,"request_only",media=True).route == "passive"
    assert decide_turn({"text":"Арни, помоги с планом"},
                       CFG,"request_only",media=True).route == "direct"
    assert decide_turn({"text":"Арни, помоги с планом"},CFG,"request_only",
                       media=True,protected=True).route == "direct"
    assert decide_turn({"text":"Я выполнил несколько рабочих задач."},CFG,"request_only",
                       media=True).route == "passive"
    assert decide_turn({"photo":[{"file_id":"synthetic"}]},CFG,"room",
                       media=True).route == "direct"
    assert decide_turn({"photo":[{"file_id":"synthetic"}]},CFG,"request_only",
                       media=True).route == "passive"
    assert decide_turn({"text":"Спасибо!"},CFG,"request_only",media=True,
                       explicit_direct=True).reason == "governor_closed"


def test_one_exact_room_other_groups_are_request_only():
    assert scope_mode(CFG, CHAT, GENERAL) == "request_only"
    assert scope_mode(CFG, CHAT, ROOM) == "room"
    assert scope_mode(CFG, CHAT, REPORTS) == "request_only"
    assert scope_mode(CFG, CHAT-1, ROOM) == "request_only"
    assert scope_mode(CoachConfig(), CHAT, GENERAL) == "legacy"
    assert scope_mode(SimpleNamespace(governor_chat_id=CHAT), CHAT, ROOM) == "request_only"


@pytest.mark.parametrize("env", [
    {"COACH_GOVERNOR_CHAT_ID":str(CHAT)},
    {"COACH_GOVERNOR_ROOM_TOPIC_ID":str(ROOM)},
    {"COACH_GOVERNOR_CHAT_ID":"1","COACH_GOVERNOR_ROOM_TOPIC_ID":str(ROOM)},
    {"COACH_GOVERNOR_CHAT_ID":str(CHAT),"COACH_GOVERNOR_ROOM_TOPIC_ID":"-1"},
    {"COACH_GOVERNOR_BALANCED_TOPIC_IDS":"17"},
    {"COACH_GOVERNOR_DIALOGUE_TOPIC_IDS":"18"},
    {"COACH_GOVERNOR_START_EPOCH":"1"},
])
def test_environment_rejects_incomplete_or_obsolete_room_settings(env):
    with pytest.raises(CoachConfigurationError):
        load_coach_config({"COACH_GROUP_MODE":"joined_groups",**env})


def test_environment_accepts_one_room():
    cfg=load_coach_config({"COACH_GROUP_MODE":"joined_groups","COACH_GOVERNOR_CHAT_ID":str(CHAT),
                           "COACH_GOVERNOR_ROOM_TOPIC_ID":str(ROOM)})
    assert scope_mode(cfg, CHAT, GENERAL) == "request_only"
    assert scope_mode(cfg, CHAT, ROOM) == "room"
    assert scope_mode(cfg, CHAT-1, ROOM) == "request_only"


def test_compaction_preserves_every_character_and_experiment_association():
    assert compact_reply(("Первый вывод.", "Второй вывод."), (("a",0),("b",1))) == (
        ("Первый вывод.", "Второй вывод."), (("a",0),("b",1)))
    assert compact_reply(("Первый вывод.", "Второй вывод."), (("a",1),)) == (
        ("Первый вывод.\n\nВторой вывод.",), (("a",0),))
    # Telegram counts UTF-16 code units, not Python codepoints.
    messages=("🙂"*1500, "🙂"*1000)
    assert compact_reply(messages, (("a",1),)) == (messages, (("a",1),))
    assert compact_reply(("a","b"), (("bad",2),)) == (("a","b"), (("bad",2),))


class Repo:
    def __init__(self, mode, text):
        self.job=SimpleNamespace(id="synthetic-job", mode=mode,current_text=text,telegram_update_id=121,
            recovery_attempt=0,chat_id=CHAT,message_thread_id=GENERAL,author_user_id=501,
            source_id="synthetic-source",source_checksum="a"*64,consent_version=1,
            window_days=7,public_confirmed=False)
        self.pending=self.job
        self.completed=[]
        self.outputs=[]
        self.claim_options=[]
    def assert_identity(self): pass
    def claim_output(self): return None
    def claim_job(self, **kw):
        self.claim_options.append(kw); job,self.pending=self.pending,None;return job
    def job_is_current(self,job): return True
    def governed_receipt(self,update_id): return True
    def complete_job(self,job,*,reason): self.completed.append(reason)
    def enqueue_outputs(self,job,texts,**kw): self.outputs.append((texts,kw))


@pytest.mark.parametrize("location", ["room", "request_only"])
def test_worker_never_calls_ai_for_old_automatic_job(location):
    repo=Repo("auto_report","Коллеги, подскажите, как быть?")
    worker=CoachWorker(repo,engine=SimpleNamespace(process=lambda req: pytest.fail("AI reached")),
        sender=None,maintenance_enabled=False,governor_mode=location)
    assert worker.run_once()
    assert repo.completed==["governor_request_required"]
    assert not repo.outputs
    assert repo.claim_options==[{}]


def test_worker_preserves_source_proofs_and_merges_only_reply_bubbles():
    repo=Repo("direct","Арни, помоги")
    proof=("unchanged-proof",)
    decision=SimpleNamespace(messages=("Первое","Второе"),action="RESPOND",
        reason="source_backed_decision",dependencies=proof,experiment_links=(("experiment",1),))
    worker=CoachWorker(repo,engine=SimpleNamespace(process=lambda req:decision),sender=None,
        maintenance_enabled=False,governor_mode="request_only")
    assert worker.run_once()
    assert repo.outputs==[(("Первое\n\nВторое",),{"source_proofs":proof,"kind":"reply",
                                                    "experiment_links":(("experiment",0),)})]


def test_worker_rejects_legacy_direct_even_when_its_text_looks_addressed():
    repo=Repo("direct","Арни, помоги с планом")
    repo.governed_receipt=lambda update_id:False
    worker=CoachWorker(repo,engine=SimpleNamespace(process=lambda req: pytest.fail("AI reached")),
        sender=None,maintenance_enabled=False,governor_mode="room")
    assert worker.run_once()
    assert repo.completed==["governor_unverified"]
    assert not repo.outputs

@pytest.mark.parametrize("verb",[
    "помоги","помогите","подскажи","подскажите","объясни","объясните","расскажи","расскажите",
    "сравни","разбери","проанализируй","посоветуй","найди","покажи","прочитай","посмотри",
    "проверь","оцени","сделай","прокомментируй","дай","скажи","напиши","предложи","можешь","можете","давай","давай покажи",
])
def test_recognized_request_verbs_consistent_after_vocative_and_closure(verb):
    for polite in ("","пожалуйста "):
        text=f"Арнольд {polite}{verb} другой вариант"
        entity={"type":"text_mention","offset":0,"length":7,"user":{"id":BOT,"is_bot":True}}
        assert decide_turn({"text":text,"entities":[entity]},CFG,"request_only").route=="direct"
        assert decide_turn({"text":f"Арни {polite}{verb} другой вариант"},CFG,"request_only").route=="direct"
        assert decide_turn({"text":f"Я уже разобрался. {polite}{verb} другой вариант.",
                            "reply_to_message":BOT_REPLY},CFG,"request_only").route=="direct"
        assert decide_turn({"text":f"Я уже разобрался, но {polite}{verb} другой вариант.",
                            "reply_to_message":BOT_REPLY},CFG,"request_only").route=="direct"


@pytest.mark.parametrize("body",[
    "Не надо, давай лучше закончим.",
    "Не надо, пожалуйста, давай на сегодня всё.",
    "Я уже разобрался, давай закончим.",
    "Вопрос решён, давай остановимся.",
])
def test_governor_decline_with_davai_is_not_a_new_request(body):
    for mode in ("room","request_only"):
        assert decide_turn({"text":body,"reply_to_message":BOT_REPLY},CFG,mode).reason=="governor_closed"


def test_governor_davai_standalone_address_remains_direct():
    assert decide_turn({"text":"Арни давай другой вариант"},CFG,"request_only").route=="direct"


@pytest.mark.parametrize("body",[
    "Я уже разобрался, но пожалуйста давай другой вариант.",
    "Не надо, давай лучше другой вариант.",
    "Не надо, давай ещё один вариант.",
    "Вопрос решён, давай покажи другой вариант.",
])
def test_governor_decline_with_explicit_alternative_continues(body):
    for mode in ("room","request_only"):
        assert decide_turn({"text":body,"reply_to_message":BOT_REPLY},CFG,mode).route=="direct"
