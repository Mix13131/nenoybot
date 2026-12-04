"""Mechanical checks for the anonymized natural-dialogue benchmark.

Fake model replies establish route/delivery mechanics, not language quality.
The fixture is also used for a separately assessed real-provider smoke.
"""
import json
from pathlib import Path

import pytest

from tests_v2.unit.test_coach_direct_router import configured_engine, routed
from tests_v2.unit.test_coach_engine import State, assessment, conversation_turn, source
from app_v2.services.coach_engine import _PROMPTS

FIXTURE = Path(__file__).resolve().parents[1] / 'fixtures' / 'coach_dialogue_reference.json'
CASES = json.loads(FIXTURE.read_text(encoding='utf-8'))['cases']


def context_for(case):
    state = State()
    # Synthetic proof of a report; not a real person's text or identity.
    proof = source(2, 'Учебный пример: проверил план и выполнил первый шаг.')
    evidence = [proof]
    for i, prior in enumerate(case['previous'], 3):
        if prior['role'] == 'user':
            item = source(i, prior['text'])
            evidence.append(item)
            state.conversation.append(conversation_turn('user', prior['text'], item, i))
        else:
            state.conversation.append(conversation_turn('assistant', prior['text'], proof, i))
    return state, evidence


@pytest.mark.parametrize('case', CASES, ids=lambda c: c['id'])
def test_reference_dialogue_routes_preserve_context_and_provenance(case):
    state, sources = context_for(case)
    expected = case['route']
    def route(payload):
        assert payload['phase'] == 'direct_route'
        assert [x['text'] for x in payload['conversation']] == [
            x['text'] for x in case['previous']]
        assert any(s['text'] == case['current'] for s in payload['sources'])
        return routed(payload, expected)
    outputs = [route] if expected == 'DIALOGUE' else [route, assessment]
    engine, req, state, ai, selector, _ = configured_engine(
        case['current'], outputs, sources=sources, state=state)
    result = engine.process(req)
    assert result.action == 'RESPOND', result.reason
    # Retain proofs for sources actually used, not unrelated archive entries.
    used = {p.source_id for turn in state.conversation for p in turn['source_proofs']}
    assert {p.source_id for p in result.dependencies} >= {req.source_id, *used}
    first_schema = ai.calls[0]['schema']['properties']
    assert 'action' not in first_schema
    if expected == 'DIALOGUE':
        assert first_schema['route']['enum'] == ['DIALOGUE', 'ANALYSIS']
        assert [c['purpose'] for c in ai.calls] == ['direct_route']
        assert not selector.calls and not state.saved and not state.offers
    else:
        assert first_schema['route']['enum'] == ['ANALYSIS']
        assert first_schema['messages']['maxItems'] == 0
        assert [c['purpose'] for c in ai.calls] == ['direct_route', 'generation']
        assert len(selector.calls) == 1


@pytest.mark.parametrize('name', ['coach_direct_route.md', 'coach_reply.md'])
def test_both_dialogue_prompts_disclose_no_proactive_reminder_capability(name):
    content = (_PROMPTS / name).read_text(encoding='utf-8')
    assert 'Самостоятельная отправка напоминаний' in content
    assert 'не поддерживается' in content
    assert 'Не обещай, что сам напишешь' in content
    assert 'когда участник снова напишет' in content


def test_withdrawn_context_cannot_be_used_to_resume_deferred_topic():
    case = next(c for c in CASES if c['id'] == 'RD04')
    state, sources = context_for(case)
    def classify(payload):
        archive.denied.add(sources[0].source_id)
        return routed(payload, 'ANALYSIS')
    engine, req, _, ai, selector, archive = configured_engine(
        case['current'], [classify, assessment], sources=sources, state=state)
    decision = engine.process(req)
    assert decision.action == 'SILENCE' and decision.reason == 'permission_or_source_changed'
    assert len(ai.calls) == 1 and not selector.calls and not decision.messages


@pytest.mark.parametrize('case_id', ['RD04', 'RD07'])
def test_accepted_analysis_uses_report_evidence_without_model_action(case_id):
    case = next(c for c in CASES if c['id'] == case_id)
    state, sources = context_for(case)
    report = sources[0]

    def classify(payload):
        return routed(payload, 'ANALYSIS', facts=[],
                      search_terms=['учебн', 'отчёт'])

    def generate(payload):
        assert any(s['source_id'] == report.source_id for s in payload['sources'])
        refs = [{'source_id': report.source_id, 'checksum': report.checksum}]
        return assessment(payload, facts=[{
            'kind': 'action', 'quote': report.available_text, **refs[0]}],
            messages=[{'text': 'В учебном примере проверен план.', 'source_refs': refs}])

    engine, req, state, ai, selector, _ = configured_engine(
        case['current'], [classify, generate], sources=sources, state=state)
    result = engine.process(req)
    assert result.action == 'RESPOND', result.reason
    assert [c['purpose'] for c in ai.calls] == ['direct_route', 'generation']
    assert selector.calls[0]['terms'] == ['учебн', 'отчёт']
    assert {f['source_id'] for f in result.structured['result']['facts']} == {report.source_id}
    assert req.source_id not in {f['source_id'] for f in result.structured['result']['facts']}


@pytest.mark.parametrize('case_id', ['RD04', 'RD07'])
def test_nonconforming_provider_cannot_override_constrained_route(case_id):
    case = next(c for c in CASES if c['id'] == case_id)
    state, sources = context_for(case)
    engine, req, _, ai, selector, _ = configured_engine(
        case['current'], [routed, assessment, assessment], sources=sources, state=state)
    result = engine.process(req)
    assert result.action == 'RESPOND', result.reason
    assert ai.calls[0]['schema']['properties']['route']['enum'] == ['ANALYSIS']
    assert [c['purpose'] for c in ai.calls] == ['direct_route', 'assessment', 'generation']
    assert len(selector.calls) == 1
    assert 'Да, сохраним этот формат.' not in result.messages


def test_obsolete_model_action_is_rejected_not_silently_trusted():
    case = next(c for c in CASES if c['id'] == 'RD07')
    state, sources = context_for(case)
    engine, req, _, ai, _, _ = configured_engine(
        case['current'], [lambda p: routed(p, 'ANALYSIS', action='RESPOND'),
                          assessment, assessment], sources=sources, state=state)
    result = engine.process(req)
    assert result.action == 'RESPOND', result.reason
    assert 'action' not in ai.calls[0]['schema']['properties']
    assert [c['purpose'] for c in ai.calls] == ['direct_route', 'assessment', 'generation']


@pytest.mark.parametrize('prior,current', [
    ('Предлагаю короткое название для списка.', 'Да, сделай.'),
    ('Сравнить форматы заголовков?', 'Да, сделай.'),
    ('Сравнить форматы двух учебных отчётов?', 'Да, сделай.'),
    ('Сравнить два учебных отчёта или написать название?', 'Да, сделай.'),
    ('Сравнить два учебных отчёта завтра?', 'Да, сделай.'),
    ('Не можем сравнить два отчёта?', 'Да, сделай.'),
    ('Можем сравнить два отчёта?', 'Привет! Как назвать список?'),
    ('Когда вернёшься, продолжим с сравнения двух отчётов.',
     'Доброе утро! Давай продолжим то, на чём вчера остановились.'),
])
def test_unconfirmed_or_unrelated_context_is_not_forced(prior, current):
    proof = source(2, 'Синтетический учебный контекст.')
    state = State()
    state.conversation = [conversation_turn('assistant', prior, proof)]
    engine, req, _, ai, selector, _ = configured_engine(
        current, [routed], sources=[proof], state=state)
    result = engine.process(req)
    assert result.action == 'RESPOND', result.reason
    assert ai.calls[0]['schema']['properties']['route']['enum'] == ['DIALOGUE', 'ANALYSIS']
    assert len(ai.calls) == 1 and not selector.calls


def test_report_in_adjacent_topic_does_not_expand_authorized_scope():
    # The fake selector intentionally returns a foreign topic's source. Even a
    # faulty selector must not expose it to the model or the final dependencies.
    other = source(2, 'Синтетический отчёт соседней темы.', message_thread_id=999)
    def generate(payload):
        assert all(s['source_id'] != other.source_id for s in payload['sources'])
        return assessment(payload, facts=[], messages=[{
            'text': 'В доступных источниках нет самого учебного отчёта.',
            'source_refs': []}])
    engine, req, _, ai, selector, _ = configured_engine(
        'Проанализируй учебный отчёт в соседней теме.',
        [assessment, generate], sources=[other])
    result = engine.process(req)
    assert result.action == 'RESPOND', result.reason
    assert [c['purpose'] for c in ai.calls] == ['assessment', 'generation']
    assert selector.calls[0]['message_thread_id'] == req.message_thread_id
    assert other.source_id not in {p.source_id for p in result.dependencies}
    assert 'нет самого учебного отчёта' in result.text


def test_missing_intervening_turn_does_not_make_an_older_offer_definitive():
    prior = source(2, 'Синтетический учебный контекст.')
    unavailable = source(3, 'Синтетическая реплика, источник недоступен.')
    state = State()
    state.conversation = [
        conversation_turn('assistant', 'Сравнить два учебных отчёта?', prior, 901),
        conversation_turn('assistant', 'Предлагаю другое название.', unavailable, 902),
    ]
    engine, req, _, ai, selector, _ = configured_engine(
        'Да, сделай.', [routed], sources=[prior], state=state)
    result = engine.process(req)
    assert result.action == 'RESPOND', result.reason
    assert ai.calls[0]['schema']['properties']['route']['enum'] == ['DIALOGUE', 'ANALYSIS']
    assert len(ai.calls) == 1 and not selector.calls


def test_alternative_unambiguous_offer_is_not_fixture_string_matching():
    proof = source(2, 'Синтетическая запись о ходе учебной задачи.')
    state = State()
    state.conversation = [conversation_turn(
        'assistant', 'Провести анализ за неделю?', proof)]
    engine, req, _, ai, selector, _ = configured_engine(
        'Да, давай!', [lambda p: routed(p, 'ANALYSIS', facts=[]), assessment],
        sources=[proof], state=state)
    assert engine.process(req).action == 'RESPOND'
    assert ai.calls[0]['schema']['properties']['route']['enum'] == ['ANALYSIS']
    assert [c['purpose'] for c in ai.calls] == ['direct_route', 'generation']
    assert len(selector.calls) == 1


@pytest.mark.parametrize('case_id', ['RD04', 'RD07'])
def test_analysis_constraint_never_bypasses_risk_refusal(case_id):
    case = next(c for c in CASES if c['id'] == case_id)
    state, sources = context_for(case)
    engine, req, _, ai, selector, _ = configured_engine(
        case['current'],
        [lambda p: routed(p, 'ANALYSIS', facts=[], risk_flags=['synthetic_risk'])],
        sources=sources, state=state)
    result = engine.process(req)
    assert result.action == 'SILENCE' and result.reason == 'model_flagged_sensitive_content'
    assert len(ai.calls) == 1 and not selector.calls and not result.messages


def test_analysis_constraint_keeps_exact_quote_and_source_validation():
    case = next(c for c in CASES if c['id'] == 'RD07')
    state, sources = context_for(case)

    def unsupported(payload):
        first = payload['sources'][0]
        return routed(payload, 'ANALYSIS', facts=[{
            'kind': 'result', 'quote': 'Синтетический неподтверждённый результат.',
            'source_id': first['source_id'], 'checksum': first['checksum']}])

    engine, req, state, ai, selector, _ = configured_engine(
        case['current'], [unsupported, assessment, assessment],
        sources=sources, state=state)
    result = engine.process(req)
    assert result.action == 'RESPOND', result.reason
    assert [c['purpose'] for c in ai.calls] == ['direct_route', 'assessment', 'generation']
    assert len(selector.calls) == 1
    assert all('неподтверждённый результат' not in f['quote']
               for f in result.structured['result']['facts'])
    assert all('неподтверждённый результат' not in str(item) for item in state.saved)
