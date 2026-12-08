"""Product acceptance for the explicitly configured group's natural dialogue.

All actors, messages, prices and provider results are synthetic. No personal
opt-in or publication-confirmation ceremony is part of this lifecycle.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app_v2.coach_admin import prepare
from app_v2.coach_config import CoachConfig
from app_v2.coach_worker import build_worker
from app_v2.repositories.coach_repo import CoachRepository
from app_v2.services.coach_ai import ProviderResponse
from app_v2.services.coach_ingestor import ingest_coach_update


BOT, CHAT, TOPIC, OTHER_TOPIC, AUTHOR = 909090001, -999000113, 17, 18, 999000114


class NaturalProvider:
    def __init__(self):
        self.calls = []
        self.texts = ['Что помогло начать? Что хочешь попробовать дальше?']
        self.silent = False
        self.experiments = []
        self.fact_override = None

    def complete_json(self, **kwargs):
        payload = json.loads(kwargs['messages'][-1]['content'])
        self.calls.append(payload)
        source = payload['sources'][0] if payload['sources'] else None
        refs = [{key: source[key] for key in ('source_id', 'checksum')}] if source else []
        facts = [] if self.silent or source is None else [
            {'kind': 'action', 'quote': self.fact_override or source['text'][:100], **refs[0]}]
        result = dict(facts=facts, hypotheses=[], risk_flags=[], first_time_claim=False, recurring_claim=False)
        if 'messages' not in kwargs['schema']['properties']:
            result['search_terms'] = []
        else:
            result.update(action='SILENCE' if self.silent else 'RESPOND',
                          messages=[] if self.silent else [{'text': text, 'source_refs': refs} for text in self.texts],
                          experiments=[] if self.silent else [{**item, 'source_refs': refs} for item in self.experiments],
                          gaps=[])
        return ProviderResponse(json.dumps(result, ensure_ascii=False), 100, 80, 'synthetic-natural-model')


class NaturalSender:
    def __init__(self):
        self.attempts, self.sent = [], []
        self.fail_at = None

    def send(self, output):
        self.attempts.append(output)
        if self.fail_at == len(self.attempts):
            raise TimeoutError('synthetic ambiguous delivery')
        self.sent.append(output)
        return {'message_id': 5000 + len(self.attempts), 'chat': {'id': output.chat_id},
                'message_thread_id': output.message_thread_id, 'is_topic_message': True}


@pytest.fixture
def natural_pilot(monkeypatch):
    url = os.getenv('NENOY_V2_TEST_DATABASE_URL')
    if not url:
        pytest.skip('NENOY_V2_TEST_DATABASE_URL is not configured')
    pg = pytest.importorskip('psycopg')
    name = 'coach_natural_' + uuid4().hex
    with pg.connect(url, autocommit=True) as admin:
        admin.execute(pg.sql.SQL('CREATE DATABASE {}').format(pg.sql.Identifier(name)))
        dedicated_url = pg.conninfo.make_conninfo(url, dbname=name)
        try:
            config = CoachConfig(
                environment='test', enabled=True, ai_enabled=True, database_url=dedicated_url,
                telegram_bot_token=f'{BOT}:synthetic_not_a_real_bot_token', webhook_secret='n' * 40,
                openai_api_key='synthetic-no-live-key', bot_user_id=BOT, bot_username='synthetic_natural_bot',
                chat_id=CHAT, topic_ids=(TOPIC, OTHER_TOPIC), archive_policy='until_author_deletes',
                ai_model='synthetic-natural-model', daily_cap_microusd=30_000_000,
                input_price_microusd_per_million=1_000_000, output_price_microusd_per_million=2_000_000,
                max_input_tokens=500_000, max_output_tokens=16000,
            )
            prepare(config)
            at = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=10)

            class SyntheticClock:
                @staticmethod
                def now(tz=None):
                    return at + timedelta(hours=1)

            monkeypatch.setattr('app_v2.coach_worker.datetime', SyntheticClock)
            with pg.connect(dedicated_url, autocommit=True) as conn:
                provider, sender = NaturalProvider(), NaturalSender()
                workers = {topic: build_worker(conn, config, topic, sender=sender, provider=provider)
                           for topic in config.topic_ids}
                repo = CoachRepository(conn, chat_id=CHAT, message_thread_id=TOPIC, bot_user_id=BOT)
                counter = 0

                def update(text, *, author=AUTHOR, topic=TOPIC, chat=CHAT, **extra):
                    nonlocal counter
                    counter += 1
                    return {'update_id': counter, 'message': {
                        'message_id': counter, 'date': int((at + timedelta(seconds=counter)).timestamp()),
                        'from': {'id': author, 'is_bot': False},
                        'chat': {'id': chat, 'type': 'supergroup', 'is_forum': True},
                        'message_thread_id': topic, 'is_topic_message': True, 'text': text, **extra}}

                def drain(topic=TOPIC):
                    for _ in range(40):
                        if not workers[topic].run_once():
                            return
                    pytest.fail('synthetic natural dialogue did not drain')

                def intake(text, *, process=True, **kwargs):
                    event = update(text, **kwargs)
                    result = ingest_coach_update(event, conn=conn, config=config)
                    if process and kwargs.get('topic', TOPIC) in workers and kwargs.get('chat', CHAT) == CHAT:
                        drain(kwargs.get('topic', TOPIC))
                    return event, result

                yield SimpleNamespace(pg=pg, url=dedicated_url, config=config, conn=conn, at=at,
                                      repo=repo, workers=workers, provider=provider, sender=sender,
                                      update=update, intake=intake, drain=drain)
        finally:
            admin.execute(pg.sql.SQL('DROP DATABASE {} WITH (FORCE)').format(pg.sql.Identifier(name)))


def replies(pilot):
    return [item for item in pilot.sender.sent if item.mode != 'control']


def test_first_report_works_without_personal_optin_or_commands(natural_pilot):
    p = natural_pilot
    _, accepted = p.intake('Отчёт: закончил собственный синтетический черновик.')
    assert accepted.archived and accepted.queued, 'the first configured-group report must work immediately'
    assert p.provider.calls and replies(p)
    permission = p.repo.permissions(AUTHOR)
    assert permission.automatic_allowed and permission.direct_request_group_reply
    assert permission.track_status == 'active'
    assert not permission.disclosure_delivered, 'group policy must not fabricate delivery of an opt-in notice'
    row = p.conn.execute('SELECT grant_basis,actor_user_id FROM source_archive_consents WHERE author_user_id=%s', (AUTHOR,)).fetchone()
    assert row == ('group_default', None)
    assert p.conn.execute('SELECT grant_basis,actor_user_id FROM source_archive_consent_versions WHERE author_user_id=%s', (AUTHOR,)).fetchall() == [row]
    assert all('/' not in item.text and 'подтверд' not in item.text.casefold() for item in replies(p))


def test_natural_track_request_needs_no_confirmation_round_trip(natural_pilot):
    p = natural_pilot
    p.intake('Отчёт: сделал первый шаг к собственной учебной цели.')
    before = len(p.provider.calls)
    _, accepted = p.intake('Арни, покажи мой трек за 7 дней')
    assert accepted.queued and len(p.provider.calls) > before
    assert any(call['mode'] == 'track' for call in p.provider.calls[before:])
    assert replies(p)[-1].mode == 'track'
    assert 'confirm' not in '\n'.join(item.text for item in p.sender.sent)
    assert 'подтверди' not in '\n'.join(item.text.casefold() for item in p.sender.sent)


def test_multiple_questions_messages_and_experiments_are_allowed(natural_pilot):
    p = natural_pilot
    proposals = [
        ('Напиши короткий черновик.', 'Заметь, стало ли проще начать.'),
        ('Сравни два собственных варианта.', 'Заметь, какой вариант понятнее.'),
    ]
    p.provider.texts = ['Что помогло начать? Что мешало продолжить?',
                        *[instruction + ' ' + observation for instruction, observation in proposals]]
    p.provider.experiments = [dict(instruction=instruction, observation=observation, minutes=3,
                                  reversible=True, voluntary=True, risk_level='low', message_index=index + 1)
                              for index, (instruction, observation) in enumerate(proposals)]
    p.intake('Отчёт: сравнил собственные способы начать задачу.')
    delivered = replies(p)
    assert [item.text for item in delivered] == p.provider.texts
    assert delivered[0].text.count('?') == 2
    assert len({item.bundle_id for item in delivered}) == 1
    assert [item.part_index for item in delivered] == [0, 1, 2]
    assert p.conn.execute("SELECT status FROM coach_episodes WHERE episode_type='experiment' ORDER BY id").fetchall() == [('offered',), ('offered',)]


def test_long_response_is_split_only_by_transport_size_without_losing_text(natural_pilot):
    p = natural_pilot
    original = 'Начало. ' + '🙂' * 5500 + ' Завершение.'
    p.provider.texts = [original]
    p.intake('Отчёт: проверил собственный план на синтетическом примере.')
    delivered = replies(p)
    assert len(delivered) >= 3
    assert ''.join(item.text for item in delivered) == original
    assert all(len(item.text.encode('utf-16-le')) // 2 <= 4096 for item in delivered)


def test_ordinary_chatter_is_archived_without_paid_ai_or_unsolicited_reply(natural_pilot):
    p = natural_pilot
    _, accepted = p.intake('Всем доброе утро!')
    assert accepted.archived and not accepted.queued
    assert p.provider.calls == [] and p.sender.sent == []
    assert p.conn.execute('SELECT available_text FROM source_archive_revisions').fetchone() == ('Всем доброе утро!',)


def test_human_to_human_replies_are_never_interrupted_even_when_reports(natural_pilot):
    p = natural_pilot
    human = {'message_id': 901, 'from': {'id': AUTHOR + 1, 'is_bot': False},
             'text': 'Ссылку на ролик увидел.'}
    for text in (
        'Да, слышал про такое',
        'Отчёт: ' + 'Я осознал новый подход к работе и хочу поделиться. ' * 8,
    ):
        _, result = p.intake(text, reply_to_message=human)
        assert result.archived and not result.queued
    assert p.provider.calls == [] and replies(p) == []



@pytest.mark.parametrize("text", [
    "Сегодня я понял, что важную задачу постоянно сдвигаю из-за срочных мелочей.",
    "У меня не получается довести важный проект до конца, снова переношу сроки.",
    "Как нам лучше планировать задачи, если сроки постоянно срываются?",
    "Перенос сроков поставки обсуждали несколько часов, но проблему пока не устранили; нужен свежий взгляд.",
])
def test_short_meaningful_message_is_archived_and_reaches_proactive_ai(natural_pilot, text):
    p = natural_pilot
    _, received = p.intake(text)
    assert received.archived and received.queued and received.route == "auto_report"
    assert p.provider.calls and replies(p), "Substantive message should not be blocked by intake"
    assert replies(p)[-1].mode == "auto_report"


def test_casual_acknowledgement_remains_archived_without_ai(natural_pilot):
    p = natural_pilot
    _, received = p.intake("Да, слышал про такое")
    assert received.archived and not received.queued and received.route == "passive"
    assert not p.provider.calls and not replies(p)


def test_direct_request_in_reply_to_another_human_still_works(natural_pilot):
    p = natural_pilot
    human = {'message_id': 901, 'from': {'id': AUTHOR + 1, 'is_bot': False},
             'text': 'Интересная мысль'}
    _, result = p.intake('Арни, помоги разобраться с моей задачей',
                         reply_to_message=human)
    assert result.archived and result.queued
    assert replies(p) and replies(p)[-1].mode == 'direct'



def test_natural_stop_persists_but_does_not_disable_direct_requests_or_other_authors(natural_pilot):
    p = natural_pilot
    p.intake('Отчёт: выполнил собственный синтетический шаг.')
    p.intake('Арни, пока не комментируй')
    permission = p.repo.permissions(AUTHOR)
    assert not permission.auto_report_analysis and not permission.unsolicited_group_reply
    assert permission.track_status == 'paused' and permission.direct_request_group_reply
    before = len(p.provider.calls)
    _, accepted = p.intake('Отчёт: продолжаю работу самостоятельно.')
    assert accepted.archived and not accepted.queued and len(p.provider.calls) == before
    p.intake('Арни, помоги выбрать следующий шаг')
    assert len(p.provider.calls) > before and replies(p)[-1].mode == 'direct'
    p.intake('Отчёт: другой синтетический автор сделал свой шаг.', author=AUTHOR + 1)
    assert p.repo.permissions(AUTHOR + 1).automatic_allowed
    assert not p.repo.permissions(AUTHOR).auto_report_analysis
    assert p.conn.execute('SELECT grant_basis,actor_user_id FROM source_archive_consents WHERE author_user_id=%s', (AUTHOR,)).fetchone() == ('self', AUTHOR)


def test_natural_storage_optout_excludes_previous_dialogue_from_current_only_reply(natural_pilot):
    p = natural_pilot
    p.provider.texts = ['ASSISTANT_PREVIOUS_PRIVATE_MARKER']
    p.intake('Отчёт: AUTHOR_PREVIOUS_PRIVATE_MARKER')
    p.intake('Арни, не запоминай мои сообщения')
    permission = p.repo.permissions(AUTHOR)
    assert not permission.retain_source and not permission.historical_inference
    assert permission.direct_request_group_reply
    assert p.conn.execute('SELECT count(*) FROM coach_dialogue_turns WHERE text IS NOT NULL').fetchone()[0] == 0
    assert p.conn.execute("SELECT count(*) FROM coach_dialogue_turns WHERE source_proofs<>'[]'::jsonb").fetchone()[0] == 0
    p.provider.texts = ['Разберём только текущее обращение.']
    before = len(p.provider.calls)
    _, accepted = p.intake('Арни, какой маленький шаг возможен сейчас?')
    assert accepted.queued and len(p.provider.calls) > before
    packets = p.provider.calls[before:]
    serialized = json.dumps(packets, ensure_ascii=False)
    assert 'ASSISTANT_PREVIOUS_PRIVATE_MARKER' not in serialized
    assert 'AUTHOR_PREVIOUS_PRIVATE_MARKER' not in serialized
    assert all(not packet.get('conversation') for packet in packets)


def test_natural_forget_is_not_undone_by_group_default_bootstrap(natural_pilot):
    p = natural_pilot
    p.intake('Отчёт: SYNTHETIC_DELETE_ME')
    p.intake('Арни, забудь мои сообщения')
    permission = p.repo.permissions(AUTHOR)
    assert not permission.retain_source and not permission.historical_inference
    assert not permission.auto_report_analysis and not permission.unsolicited_group_reply
    assert p.conn.execute('SELECT count(*) FROM source_archive_revisions WHERE available_text IS NOT NULL').fetchone()[0] == 0
    assert p.conn.execute('SELECT count(*) FROM coach_episodes WHERE summary IS NOT NULL').fetchone()[0] == 0
    with p.pg.connect(p.url, autocommit=True) as restarted:
        event = p.update('Отчёт: после удаления не разрешал возобновлять память.')
        accepted = ingest_coach_update(event, conn=restarted, config=p.config)
        assert not accepted.archived and not accepted.queued
    assert not p.repo.permissions(AUTHOR).retain_source


def test_natural_followup_receives_sent_bot_context_but_no_other_author_topic_or_group(natural_pilot):
    p = natural_pilot
    p.provider.texts = ['OWN_SENT_CONTEXT: какой из двух шагов выбираешь?']
    p.intake('Отчёт: OWN_AUTHOR_CONTEXT — сделал собственный черновик.')
    p.provider.texts = ['OTHER_AUTHOR_BOT_CONTEXT']
    p.intake('Отчёт: OTHER_AUTHOR_SOURCE_CONTEXT', author=AUTHOR + 1)
    p.provider.texts = ['OTHER_TOPIC_BOT_CONTEXT']
    p.intake('Отчёт: OTHER_TOPIC_SOURCE_CONTEXT', topic=OTHER_TOPIC)
    _, ignored = p.intake('OTHER_GROUP_NEVER_IMPORT', chat=CHAT - 1)
    assert ignored.status == 'ignored'
    p.provider.texts = ['Продолжим выбранный собственный шаг.']
    before = len(p.provider.calls)
    p.intake('Второй вариант могу сделать завтра.', reply_to_message={
        'message_id': 5001, 'from': {'id': BOT, 'is_bot': True}, 'text': 'FORGED_NESTED_REPLY_CONTEXT'})
    packets = p.provider.calls[before:]
    assert packets
    contexts = [turn for packet in packets for turn in packet.get('conversation', [])]
    assert any(turn['role'] == 'assistant' and 'OWN_SENT_CONTEXT' in turn['text'] for turn in contexts)
    assert any(turn['role'] == 'user' and 'OWN_AUTHOR_CONTEXT' in turn['text'] for turn in contexts)
    serialized = json.dumps(packets, ensure_ascii=False)
    for forbidden in ('OTHER_AUTHOR_BOT_CONTEXT', 'OTHER_AUTHOR_SOURCE_CONTEXT', 'OTHER_TOPIC_BOT_CONTEXT',
                      'OTHER_TOPIC_SOURCE_CONTEXT', 'OTHER_GROUP_NEVER_IMPORT', 'FORGED_NESTED_REPLY_CONTEXT'):
        assert forbidden not in serialized


@pytest.mark.parametrize('control', ['Арни, пока не комментируй', 'Арни, забудь мои сообщения'])
def test_natural_optout_after_first_bundle_part_cancels_remaining_parts(natural_pilot, control):
    p = natural_pilot
    p.provider.texts = ['Первая часть.', 'Вторая часть.', 'Третья часть.']
    p.intake('Отчёт: сделал собственный шаг перед синтетической остановкой.', process=False)
    assert p.workers[TOPIC].run_once()  # Generate the bundle.
    assert p.workers[TOPIC].run_once()  # Only its first part is sent.
    assert [item.text for item in replies(p)] == ['Первая часть.']
    p.intake(control)
    assert [item.text for item in replies(p)] == ['Первая часть.']
    assert p.conn.execute("SELECT count(*) FROM coaching_outputs WHERE mode<>'control' AND status IN ('pending','sending')").fetchone()[0] == 0


def test_ambiguous_middle_part_does_not_send_tail_or_retry_the_bundle(natural_pilot):
    p = natural_pilot
    p.provider.texts = ['Первая часть.', 'Неизвестный результат.', 'Хвост не отправлять.']
    p.sender.fail_at = 2
    p.intake('Отчёт: синтетическая проверка последовательного ответа.')
    p.drain()
    assert [item.text for item in p.sender.attempts] == p.provider.texts[:2]
    assert [item.text for item in replies(p)] == p.provider.texts[:1]
    assert p.conn.execute('SELECT status FROM coaching_outputs ORDER BY part_index').fetchall() == [('sent',), ('uncertain',), ('cancelled',)]


def test_report_mentioning_stop_is_not_mistaken_for_a_personal_optout(natural_pilot):
    p = natural_pilot
    p.provider.silent = True
    p.intake('Отчёт: решил больше не комментировать чужие задачи и заняться своей.')
    assert p.repo.permissions(AUTHOR).automatic_allowed
    assert p.repo.permissions(AUTHOR).track_status == 'active'


@pytest.mark.parametrize('control', [
    'Арни, не используй историю',
    'Арни, удали мой трек',
    'Арни, забудь мои сообщения',
])
def test_personal_memory_controls_scrub_stored_assistant_context(natural_pilot, control):
    p = natural_pilot
    marker = 'ASSISTANT_CONTEXT_MUST_BE_PHYSICALLY_SCRUBBED'
    p.provider.texts = [marker]
    p.intake('Отчёт: собственный источник для удаления контекста.')
    assert p.conn.execute('SELECT text FROM coach_dialogue_turns').fetchall() == [(marker,)]
    p.intake(control)
    assert p.conn.execute('SELECT text,source_proofs FROM coach_dialogue_turns').fetchall() == [(None, [])]
    with p.pg.connect(p.url, autocommit=True) as restarted:
        repo = CoachRepository(restarted, chat_id=CHAT, message_thread_id=TOPIC, bot_user_id=BOT)
        context = repo.conversation_context(AUTHOR, before=p.at + timedelta(hours=1))
        assert not any(turn['role'] == 'assistant' and marker in turn['text'] for turn in context)


def test_editing_a_source_scrubs_its_prior_assistant_context(natural_pilot):
    p = natural_pilot
    p.provider.texts = ['ASSISTANT_BASED_ON_OLD_SOURCE']
    original, _ = p.intake('Отчёт: ORIGINAL_SOURCE_NO_LONGER_CURRENT')
    edited = p.update('Отчёт: EDITED_SOURCE_CURRENT')
    message = edited.pop('message')
    message.update(message_id=original['message']['message_id'], date=original['message']['date'],
                   edit_date=int((p.at + timedelta(seconds=30)).timestamp()))
    edited['edited_message'] = message
    result = ingest_coach_update(edited, conn=p.conn, config=p.config)
    assert result.archived and not result.queued
    assert p.conn.execute('SELECT text,source_proofs FROM coach_dialogue_turns').fetchall() == [(None, [])]
    p.provider.texts = ['Разберём актуальную версию.']
    before = len(p.provider.calls)
    p.intake('Арни, продолжим с исправленной версией')
    packets = p.provider.calls[before:]
    assert packets
    serialized = json.dumps(packets, ensure_ascii=False)
    assert 'EDITED_SOURCE_CURRENT' in serialized
    assert 'ORIGINAL_SOURCE_NO_LONGER_CURRENT' not in serialized
    assert 'ASSISTANT_BASED_ON_OLD_SOURCE' not in serialized


def test_stopping_automatic_comments_preserves_direct_dialogue_with_current_proofs(natural_pilot):
    p = natural_pilot
    marker = 'ASSISTANT_CONTEXT_KEEP_FOR_DIRECT'
    p.provider.texts = [marker]
    p.intake('Отчёт: OWN_SOURCE_KEEP_FOR_DIRECT')
    previous = p.repo.permissions(AUTHOR).version
    p.intake('Арни, пока не комментируй')
    current = p.repo.permissions(AUTHOR).version
    assert current > previous
    assert p.conn.execute('SELECT text,permission_version FROM coach_dialogue_turns').fetchall() == [(marker, previous)]
    context = p.repo.conversation_context(AUTHOR, before=p.at + timedelta(hours=1))
    old_assistant = [turn for turn in context if turn['role'] == 'assistant' and marker in turn['text']]
    assert old_assistant
    assert all(proof.access_version == current for turn in old_assistant for proof in turn['source_proofs'])
    p.provider.texts = ['Продолжим по твоему обращению.']
    before = len(p.provider.calls)
    _, accepted = p.intake('Арни, помоги продолжить выбранный вариант')
    assert accepted.queued and replies(p)[-1].mode == 'direct'
    packets = p.provider.calls[before:]
    assert packets and all(packet['mode'] == 'direct' for packet in packets)
    assert any(marker in turn['text'] for packet in packets for turn in packet.get('conversation', []))



def _media_update(p, *, author, kind="voice", caption=None, reply=None):
    """One authenticated Telegram update, no manufactured sender identity."""
    event=p.update("",author=author)
    original=event["message"]
    original.pop("text",None)
    metadata={"file_id":"synthetic-file-id-0123456789","file_size":2048,
              "duration":10,"mime_type":"audio/ogg"}
    if kind=="photo":
        original["photo"]=[{"file_id":"synthetic-photo-0123456","file_size":3000}]
    else:
        original[kind]=metadata
    if caption is not None:
        original["caption"]=caption
    if reply is not None:
        original["reply_to_message"]=reply
    return event


def test_media_from_two_different_participants_uses_distinct_author_proofs(natural_pilot):
    from app_v2.services.coach_sources import CoachSourceSelector
    from app_v2.repositories.source_archive_repo import SourceArchiveRepository
    p=natural_pilot
    worker=p.workers[TOPIC]
    def extract(task, **kwargs):
        if task.author_user_id==AUTHOR:
            return ("Я сегодня понял, что проект тормозит, потому что не успеваю закрыть задачи.","speech")
        return ("Я попробовал новый план, но пока не получилось довести его до результата.","speech")
    worker.media.extractor.extract=extract
    first=_media_update(p,author=AUTHOR)
    second=_media_update(p,author=AUTHOR+1)
    one=ingest_coach_update(first,conn=p.conn,config=p.config)
    two=ingest_coach_update(second,conn=p.conn,config=p.config)
    assert one.archived and one.queued and one.route=="media"
    assert two.archived and two.queued and two.route=="media"
    p.drain()
    sent=[r for r in replies(p) if r.mode=="auto_report"]
    assert len(sent)==2
    assert {r.author_user_id for r in sent}=={AUTHOR,AUTHOR+1}
    original=p.conn.execute(
        "SELECT available_text FROM source_archive_revisions ORDER BY telegram_update_id"
    ).fetchall()
    assert original==[(None,),(None,)],"Original Telegram source must remain immutable"
    selector=CoachSourceSelector(SourceArchiveRepository(p.conn))
    for user in (AUTHOR,AUTHOR+1):
        row=p.conn.execute(
            "SELECT source_id FROM coach_media_jobs WHERE author_user_id=%s",(user,)
        ).fetchone()
        resolved=selector.current(chat_id=CHAT,message_thread_id=TOPIC,
                                  author_user_id=user,source_id=row[0])
        assert resolved is not None and resolved.body_coverage=="partial"
        assert "проект тормозит" in resolved.available_text if user==AUTHOR else "новый план" in resolved.available_text
        other=selector.current(chat_id=CHAT,message_thread_id=TOPIC,
                               author_user_id=AUTHOR+1 if user==AUTHOR else AUTHOR,
                               source_id=row[0])
        assert other is None


def test_unrelated_personal_media_reply_is_archived_without_unsolicited_reply(natural_pilot):
    p=natural_pilot
    event=_media_update(p,author=AUTHOR,kind="photo",reply={
        "message_id":66,"from":{"id":AUTHOR+1,"is_bot":False},"text":"Вот пример."
    })
    worker=p.workers[TOPIC]
    worker.media.extractor.extract=lambda task,**kw: (
        "Я сегодня сделал важную работу и заметил, что упираюсь в сроки.","vision")
    accepted=ingest_coach_update(event,conn=p.conn,config=p.config)
    assert accepted.queued and accepted.route=="media"
    p.drain()
    assert replies(p)==[]
    assert p.conn.execute("SELECT status FROM coach_media_jobs").fetchone()==("completed",)


def test_media_derived_text_is_scrubbed_on_author_forget(natural_pilot):
    from app_v2.repositories.source_archive_repo import SourceArchiveRepository
    p=natural_pilot
    worker=p.workers[TOPIC]
    worker.media.extractor.extract=lambda task,**kw: (
        "Я сегодня заметил, что работа над планом идёт намного медленнее.","speech")
    event=_media_update(p,author=AUTHOR)
    assert ingest_coach_update(event,conn=p.conn,config=p.config).queued
    p.drain()
    archive=SourceArchiveRepository(p.conn)
    archive.forget_sources(chat_id=CHAT,message_thread_id=TOPIC,
                           author_user_id=AUTHOR,actor_user_id=AUTHOR)
    status=p.conn.execute(
        "SELECT status,extracted_text,file_id,caption FROM coach_media_jobs"
    ).fetchone()
    assert status==("cancelled",None,None,None)


def test_media_revoked_while_working_does_not_persist_transcript(natural_pilot):
    from app_v2.repositories.coach_media_repo import CoachMediaRepository
    from app_v2.repositories.source_archive_repo import SourceArchiveRepository
    p=natural_pilot
    event=_media_update(p,author=AUTHOR)
    assert ingest_coach_update(event,conn=p.conn,config=p.config).queued
    media=CoachMediaRepository(p.conn,chat_id=CHAT,message_thread_id=TOPIC)
    task=media.claim()
    assert task is not None and media.authorized(task)
    SourceArchiveRepository(p.conn).forget_sources(
        chat_id=CHAT,message_thread_id=TOPIC,author_user_id=AUTHOR,actor_user_id=AUTHOR)
    assert not media.authorized(task)
    assert not media.finish(task,text="Это больше не должно появиться.",
                            origin="speech",mode="auto_report")
    assert p.conn.execute(
        "SELECT count(*) FROM coach_jobs WHERE mode='auto_report'"
    ).fetchone()[0]==0


# Conversation Governor: all actors and message bodies below are invented.
def _governed_pilot(p, *, room=OTHER_TOPIC):
    from dataclasses import replace
    cfg=replace(p.config, governor_chat_id=CHAT, governor_room_topic_id=room)
    workers={topic:build_worker(p.conn,cfg,topic,sender=p.sender,provider=p.provider)
             for topic in cfg.topic_ids}
    def send(text, **kw):
        event=p.update(text,**kw)
        return event,ingest_coach_update(event,conn=p.conn,config=cfg)
    def drain(topic=TOPIC):
        for _ in range(40):
            if not workers[topic].run_once():return
        pytest.fail("governed synthetic worker did not drain")
    return cfg,workers,send,drain


def test_governor_archive_is_independent_and_directs_are_not_rate_limited(natural_pilot):
    p=natural_pilot
    cfg,workers,send,drain=_governed_pilot(p)
    for author in (AUTHOR,AUTHOR+1):
        _,result=send("Отчёт за день: завершил синтетическую задачу.",author=author)
        assert result.archived and not result.queued
    drain()
    assert not p.provider.calls and not replies(p)
    p.provider.texts=["Первая мысль.","Вторая мысль."]
    for author in (AUTHOR,AUTHOR+1):
        _,result=send("Арни, предложи следующий шаг.",author=author)
        assert result.archived and result.queued
        drain()
    assert len(replies(p))==2
    assert {output.author_user_id for output in replies(p)}=={AUTHOR,AUTHOR+1}
    assert all(o.text=="Первая мысль.\n\nВторая мысль." and o.source_proofs for o in replies(p))


def test_governor_outside_room_never_queues_unsolicited_questions(natural_pilot):
    p=natural_pilot
    cfg,workers,send,drain=_governed_pilot(p)
    for author,text in [(AUTHOR,"Коллеги, подскажите, как лучше провести встречу?"),
                        (AUTHOR+1,"Я могу помочь с этим вопросом."),
                        (AUTHOR,"Кто-нибудь может дать совет?")]:
        _,result=send(text,author=author)
        assert result.archived and not result.queued
    drain()
    assert not p.provider.calls and not replies(p)
    assert p.conn.execute("SELECT count(*) FROM coach_jobs").fetchone()==(0,)


def test_governor_old_automatic_job_is_completed_without_ai_even_in_room(natural_pilot):
    p=natural_pilot
    _,old=p.intake("Отчёт за день: выполнил синтетическую задачу.",process=False)
    assert old.queued
    cfg,workers,send,drain=_governed_pilot(p,room=TOPIC)
    drain(TOPIC)
    assert not p.provider.calls and not replies(p)
    assert p.conn.execute("SELECT reason FROM coach_jobs").fetchone()==("governor_request_required",)


def test_governor_room_short_followup_without_permission_switch(natural_pilot):
    p=natural_pilot
    cfg,workers,send,drain=_governed_pilot(p)
    _,first=send("Привет",topic=OTHER_TOPIC)
    assert first.archived and first.queued
    drain(OTHER_TOPIC)
    room_repo=CoachRepository(p.conn,chat_id=CHAT,message_thread_id=OTHER_TOPIC,bot_user_id=BOT)
    permission=room_repo.permissions(AUTHOR)
    for text in ("Да","Продолжай","Что ещё?"):
        _,followup=send(text,topic=OTHER_TOPIC)
        assert followup.archived and followup.queued
        drain(OTHER_TOPIC)
    _,closed=send("Стоп",topic=OTHER_TOPIC)
    assert closed.archived and not closed.queued and closed.route=="governor_closed"
    drain(OTHER_TOPIC)
    assert len(replies(p))==4
    assert room_repo.permissions(AUTHOR)==permission
    assert not [output for output in p.sender.sent if output.mode=="control"]


def test_governor_room_media_is_direct_without_caption(natural_pilot):
    p=natural_pilot
    cfg,workers,send,drain=_governed_pilot(p)
    event=_media_update(p,author=AUTHOR,kind="photo")
    event["message"]["message_thread_id"]=OTHER_TOPIC
    result=ingest_coach_update(event,conn=p.conn,config=cfg)
    assert result.archived and result.queued and result.route=="media"
    workers[OTHER_TOPIC].media.extractor.extract=lambda task,**kw: ("Описание схемы.","vision")
    drain(OTHER_TOPIC)
    assert replies(p) and all(o.message_thread_id==OTHER_TOPIC for o in replies(p))


def test_governor_closure_cancels_only_own_unsent_answer_tail(natural_pilot):
    p=natural_pilot
    cfg,workers,send,drain=_governed_pilot(p)
    # Force separate valid parts; no truncation and no extra model requests.
    p.provider.texts=["Первый ответ. "+"a"*2400,"Второй ответ. "+"b"*2400]
    _,result=send("Арни, предложи подробный план.")
    assert result.queued
    assert workers[TOPIC].run_once() # generate
    assert workers[TOPIC].run_once() # first part delivered
    assert len(replies(p))==1
    _,result=send("Спасибо, я уже разобрался.",reply_to_message={
        "message_id":5001,"from":{"id":BOT,"is_bot":True}})
    assert result.archived and not result.queued and result.route=="governor_closed"
    drain()
    assert len(replies(p))==1
    rows=p.conn.execute("SELECT status FROM coaching_outputs ORDER BY part_index").fetchall()
    assert rows==[("sent",),("cancelled",)]


def test_governor_room_preserves_human_address_and_topic_scope(natural_pilot):
    p=natural_pilot
    cfg,workers,send,drain=_governed_pilot(p)
    _,quiet=send("Помоги составить план на завтра")
    assert quiet.archived and not quiet.queued
    _,human=send("@synthetic_friend, помоги составить план на завтра",topic=OTHER_TOPIC)
    assert human.archived and not human.queued
    _,room=send("Помоги составить план на завтра",topic=OTHER_TOPIC)
    assert room.archived and room.queued
    drain(OTHER_TOPIC)
    assert replies(p) and all(o.message_thread_id==OTHER_TOPIC for o in replies(p))


def test_governor_pre_activation_publication_cannot_be_sent(natural_pilot):
    from dataclasses import replace
    p=natural_pilot
    # The legacy intake deliberately admits this ordinary report.
    _,result=p.intake("Отчёт за день: выполнил синтетическую задачу.",process=False)
    assert result.queued
    assert p.workers[TOPIC].run_once()
    assert p.conn.execute("SELECT count(*) FROM coaching_outputs WHERE mode='auto_report' AND status='pending'").fetchone()[0]>0
    cfg=replace(p.config,governor_chat_id=CHAT,governor_room_topic_id=OTHER_TOPIC)
    worker=build_worker(p.conn,cfg,TOPIC,sender=p.sender,provider=p.provider)
    assert worker.run_once()
    assert not replies(p)
    assert p.conn.execute("SELECT status FROM coaching_outputs WHERE mode='auto_report'").fetchone()==("cancelled",)


@pytest.mark.parametrize("topic",[TOPIC,OTHER_TOPIC])
def test_governor_human_identity_overrides_alias_and_never_changes_permissions(natural_pilot,topic):
    p=natural_pilot
    cfg,workers,send,drain=_governed_pilot(p)
    _,initial=send("Синтетическая запись.",topic=topic)
    assert initial.archived
    drain(topic)
    repo=CoachRepository(p.conn,chat_id=CHAT,message_thread_id=topic,bot_user_id=BOT)
    permission=repo.permissions(AUTHOR)
    before=p.conn.execute("SELECT COUNT(*) FROM source_archive_messages WHERE NOT is_deleted").fetchone()[0]
    count_sent=len(p.sender.sent)
    count_calls=len(p.provider.calls)
    _,result=send("Арни, забудь мои сообщения",topic=topic,entities=[
        {"type":"text_mention","offset":0,"length":4,"user":{"id":AUTHOR+1,"is_bot":False}}])
    assert result.archived and not result.queued
    drain(topic)
    assert repo.permissions(AUTHOR)==permission
    assert p.conn.execute("SELECT COUNT(*) FROM source_archive_messages WHERE NOT is_deleted").fetchone()[0]==before+1
    assert len(p.sender.sent)==count_sent and len(p.provider.calls)==count_calls


def test_governor_question_about_bot_is_passive_but_vocative_works(natural_pilot):
    p=natural_pilot
    cfg,workers,send,drain=_governed_pilot(p)
    _,quiet=send("Как настроить уведомления для @synthetic_natural_bot?")
    assert quiet.archived and not quiet.queued
    drain()
    assert not p.provider.calls and not p.sender.sent
    _,asked=send("Подскажи, @synthetic_natural_bot, как настроить уведомления?")
    assert asked.archived and asked.queued
    drain()
    assert replies(p)


@pytest.mark.parametrize("generated",[False,True])
def test_governor_pre_activation_direct_work_is_never_delivered(natural_pilot,generated):
    p=natural_pilot
    _,old=p.intake("Сегодня мы обсуждали @synthetic_natural_bot и настройки группы.",process=False)
    assert old.queued and old.route=="direct"
    assert p.conn.execute("SELECT governor_admitted FROM coach_ingest_receipts").fetchone()==(False,)
    if generated:
        assert p.workers[TOPIC].run_once()
        assert p.conn.execute("SELECT count(*) FROM coaching_outputs WHERE status='pending'").fetchone()[0]>0
    before=len(p.provider.calls)
    cfg,workers,send,drain=_governed_pilot(p)
    drain()
    assert len(p.provider.calls)==before and not p.sender.sent
    if generated:
        assert p.conn.execute("SELECT status FROM coaching_outputs").fetchone()==("cancelled",)
    else:
        assert p.conn.execute("SELECT reason FROM coach_jobs").fetchone()==("governor_unverified",)
    event,asked=send("Арни, предложи следующий шаг.")
    assert asked.queued
    assert p.conn.execute("SELECT governor_admitted FROM coach_ingest_receipts WHERE telegram_update_id=%s",
                          (event["update_id"],)).fetchone()==(True,)
    drain()
    assert len(replies(p))==1


def test_governor_pre_activation_media_never_extracts_or_sends(natural_pilot):
    p=natural_pilot
    event=_media_update(p,author=AUTHOR,kind="photo",caption="Арни, посмотри на схему")
    old=ingest_coach_update(event,conn=p.conn,config=p.config)
    assert old.archived and old.queued and old.route=="media"
    cfg,workers,send,drain=_governed_pilot(p)
    workers[TOPIC].media.extractor.extract=lambda *a,**kw:pytest.fail("old media extracted")
    drain()
    assert not p.provider.calls and not p.sender.sent
    assert p.conn.execute("SELECT status,reason FROM coach_media_jobs").fetchone()==("cancelled","governor_unverified")
    assert p.conn.execute("SELECT COUNT(*) FROM source_archive_messages WHERE NOT is_deleted").fetchone()==(1,)


def test_governor_legacy_writer_receipt_default_does_not_authorize_output(natural_pilot):
    p=natural_pilot
    p.conn.execute("INSERT INTO coach_ingest_receipts(telegram_update_id,chat_id,message_thread_id) VALUES(%s,%s,%s)",
                   (123456,CHAT,TOPIC))
    assert p.conn.execute("SELECT governor_admitted FROM coach_ingest_receipts WHERE telegram_update_id=123456").fetchone()==(False,)
    assert not p.repo.governed_receipt(123456)

def test_governor_targeted_forget_command_is_not_blocked_by_human_reply(natural_pilot):
    p=natural_pilot
    cfg,workers,send,drain=_governed_pilot(p)
    event,initial=send("Синтетическая запись.")
    assert initial.archived
    _,forgot=send("/forget@synthetic_natural_bot",reply_to_message={
        "message_id":event["message"]["message_id"],"from":{"id":AUTHOR+1,"is_bot":False}})
    assert forgot.route=="control"
    drain()
    assert not p.repo.permissions(AUTHOR).retain_source
    assert p.conn.execute("SELECT is_deleted FROM source_archive_messages WHERE telegram_message_id=%s",
                          (event["message"]["message_id"],)).fetchone()==(True,)


def test_governed_rich_reports_preserve_two_authors_and_exact_source_proofs(natural_pilot):
    from app_v2.repositories.source_archive_repo import SourceArchiveRepository
    from app_v2.services.coach_sources import CoachSourceSelector
    p=natural_pilot
    cfg,workers,send,drain=_governed_pilot(p)
    markers={AUTHOR:"SYNTHETIC_OWN_RICH_REPORT",AUTHOR+1:"SYNTHETIC_OTHER_RICH_REPORT"}
    for author,marker in markers.items():
        event=p.update(None,author=author,rich_message={"blocks":[
            {"type":"heading","size":2,"text":"Отчёт за день"},
            {"type":"paragraph","text":{"type":"bold","text":marker}}]})
        result=ingest_coach_update(event,conn=p.conn,config=cfg)
        assert result.archived and not result.queued
        assert ingest_coach_update(event,conn=p.conn,config=cfg).status=="duplicate"
    rows=p.conn.execute("SELECT author_user_id,available_text,body_coverage,content_kind,source_id,checksum "
                        "FROM source_archive_revisions ORDER BY author_user_id").fetchall()
    assert len(rows)==2
    selector=CoachSourceSelector(SourceArchiveRepository(p.conn))
    for author,body,coverage,kind,source_id,checksum in rows:
        assert body=="Отчёт за день\n"+markers[author]
        assert coverage=="full" and kind=="rich_message"
        source=selector.current(chat_id=CHAT,message_thread_id=TOPIC,
                                author_user_id=author,source_id=source_id)
        assert source.available_text==body and source.checksum==checksum
        assert selector.current(chat_id=CHAT,message_thread_id=TOPIC,
                                author_user_id=AUTHOR+1 if author==AUTHOR else AUTHOR,
                                source_id=source_id) is None
        assert selector.current(chat_id=CHAT,message_thread_id=OTHER_TOPIC,
                                author_user_id=author,source_id=source_id) is None
    assert not p.provider.calls
    request=p.update(None,rich_message={"blocks":[{"type":"paragraph",
        "text":["Арни, ",{"type":"bold","text":"дай обратную связь по моему отчёту"}]}]})
    accepted=ingest_coach_update(request,conn=p.conn,config=cfg)
    assert accepted.archived and accepted.queued and accepted.route=="direct"
    drain()
    assert p.provider.calls and replies(p)
    serialized=json.dumps(p.provider.calls,ensure_ascii=False)
    assert markers[AUTHOR] in serialized and markers[AUTHOR+1] not in serialized


def test_governed_partial_and_quoted_rich_bodies_stay_passive(natural_pilot):
    p=natural_pilot
    cfg,workers,send,drain=_governed_pilot(p)
    _,accepted=send("Отчёт: синтетический источник")
    assert accepted.archived
    for blocks,route in (
        ([{"type":"paragraph","text":"Арни, помоги"},{"type":"photo","photo":[]}],"rich_partial"),
        ([{"type":"blockquote","blocks":[{"type":"paragraph","text":"Арни, помоги"}]}],"external"),
        ([{"type":"future","text":"Арни, помоги"}],"rich_unavailable"),
    ):
        e=p.update(None,rich_message={"blocks":blocks})
        result=ingest_coach_update(e,conn=p.conn,config=cfg)
        assert result.archived and not result.queued and result.route==route
    assert p.conn.execute("SELECT count(*) FROM source_archive_revisions WHERE source_status='active'").fetchone()[0]==4
    drain()
    assert not p.provider.calls and not replies(p)
