"""Opt-in direct router: semantic intent, compact provenance, one-pass dialogue."""
import json

import pytest

from app_v2.coach_config import CoachConfigurationError, load_coach_config
from app_v2.services.coach_ai import CoachAIError
from app_v2.services.coach_engine import DIRECT_ROUTE_SCHEMA
from tests_v2.unit.test_coach_engine import (
    AI, State, SourceProof, assessment, conversation_turn, setup, source,
)


def routed(payload, route='DIALOGUE', **changes):
    if route == 'ANALYSIS':
        result = assessment(payload, action='SILENCE', facts=True)
        result['search_terms'] = ['учебн']
    else:
        result = assessment(payload, facts=False, messages=[
            {'text': 'Да, сохраним этот формат.', 'source_refs': []}])
        result['search_terms'] = []
    result.pop('action')  # routing output no longer has a model-controlled action
    return {**result, 'route': route, **changes}


def configured_engine(text, outputs, *, sources=None, state=None, mode='direct'):
    current = source(1, text)
    engine, req, state, ai, selector, archive = setup(
        [current, *(sources or [])], state=state, ai=AI(outputs), mode=mode)
    engine.direct_router_enabled = True
    return engine, req, state, ai, selector, archive


def test_default_off_and_strict_opt_in_configuration():
    assert load_coach_config({}).direct_router_enabled is False
    assert load_coach_config({'COACH_DIRECT_ROUTER_ENABLED': '1'}).direct_router_enabled is True
    with pytest.raises(CoachConfigurationError, match='COACH_DIRECT_ROUTER_ENABLED'):
        load_coach_config({'COACH_DIRECT_ROUTER_ENABLED': 'maybe'})


def test_dialogue_uses_one_call_and_no_historical_search_or_derived_facts(capsys):
    engine, req, state, ai, selector, _ = configured_engine(
        'Спасибо, такой формат подходит.', [routed])
    state.list_episodes = lambda **kw: pytest.fail('dialogue fetched derived memory')
    decision = engine.process(req)
    assert decision.action == 'RESPOND' and decision.messages == ('Да, сохраним этот формат.',)
    assert decision.structured['execution_route'] == 'dialogue'
    assert [c['purpose'] for c in ai.calls] == ['direct_route']
    assert ai.calls[0]['schema'] == DIRECT_ROUTE_SCHEMA
    assert not selector.calls and not state.saved and not state.offers
    assert {p.source_id for p in decision.dependencies} == {req.source_id}
    assert 'coach_execution_route' in capsys.readouterr().out


def test_semantic_escalation_reuses_assessment_without_third_call():
    history = source(2, 'Я записал учебный план.')
    engine, req, state, ai, selector, _ = configured_engine(
        'Давай продолжим то, что обсуждали раньше.',
        [lambda p: routed(p, 'ANALYSIS'), assessment], sources=[history])
    decision = engine.process(req)
    assert decision.action == 'RESPOND', decision.reason
    assert [c['purpose'] for c in ai.calls] == ['direct_route', 'generation']
    assert selector.calls[0]['terms'] == ['учебн']
    assert history.source_id in {p.source_id for p in decision.dependencies}
    assert state.saved


def test_explicit_report_request_keeps_established_two_phase_analysis():
    engine, req, state, ai, selector, _ = configured_engine(
        'Арни, оцени мой последний отчёт.', [assessment, assessment],
        sources=[source(2, 'Сегодня составил учебный план.')])
    decision = engine.process(req)
    assert decision.action == 'RESPOND'
    assert [c['purpose'] for c in ai.calls] == ['assessment', 'generation']
    assert selector.calls


def test_same_short_ack_can_escalate_based_on_previous_offer():
    prior = source(2, 'Проверь, как я выполнял учебный план.')
    state = State()
    state.conversation = [conversation_turn('assistant', 'Провести разбор за неделю?', prior)]
    def classify(payload):
        assert payload['conversation'][0]['text'] == 'Провести разбор за неделю?'
        return routed(payload, 'ANALYSIS')
    engine, req, _, ai, selector, _ = configured_engine(
        'Да, сделай.', [classify, assessment], sources=[prior], state=state)
    decision = engine.process(req)
    assert decision.action == 'RESPOND'
    assert [c['purpose'] for c in ai.calls] == ['direct_route', 'generation']
    assert selector.calls


def multi_proof_conversation():
    prior = [source(i, ('Учебный пример. Исторический источник. ' * 45)[:1200])
             for i in range(2, 22)]
    state = State()
    state.conversation = [conversation_turn(
        'assistant', 'Сначала результат, затем следующий шаг.', prior[0])]
    state.conversation[0]['source_proofs'] = tuple(
        SourceProof(s.source_id, s.checksum, s.access_version) for s in prior)
    return prior, state


def test_assistant_context_keeps_all_proofs_without_retransmitting_history():
    prior, state = multi_proof_conversation()
    def classify(payload):
        assert len(payload['sources']) == 1
        assert payload['conversation'][0]['text'] == 'Сначала результат, затем следующий шаг.'
        assert payload['conversation'][0]['source_refs'] == []
        return routed(payload)
    engine, req, _, ai, selector, _ = configured_engine(
        'Спасибо, это полезно.', [classify], sources=prior, state=state)
    decision = engine.process(req)
    assert decision.action == 'RESPOND'
    assert {p.source_id for p in decision.dependencies} == {req.source_id, *(s.source_id for s in prior)}
    assert len(ai.calls) == 1 and not selector.calls


def test_revoking_hidden_proof_during_dialogue_prevents_publication():
    prior, state = multi_proof_conversation()
    def classify(payload):
        archive.denied.add(prior[-1].source_id)
        return routed(payload)
    engine, req, _, ai, selector, archive = configured_engine(
        'Спасибо, это полезно.', [classify], sources=prior, state=state)
    decision = engine.process(req)
    assert decision.action == 'SILENCE' and decision.reason == 'permission_or_source_changed'
    assert not decision.messages and len(ai.calls) == 1 and not selector.calls


def test_ordinary_dialogue_cannot_create_fact_or_cite_unshown_source():
    prior, state = multi_proof_conversation()
    def invalid(payload):
        return routed(payload, messages=[{'text': 'Синтетическое утверждение.',
            'source_refs': [{'source_id': prior[0].source_id, 'checksum': prior[0].checksum}]}])
    engine, req, _, ai, _, _ = configured_engine(
        'Спасибо.', [invalid, assessment, assessment], sources=prior, state=state)
    decision = engine.process(req)
    assert decision.action == 'RESPOND'
    assert 'Синтетическое утверждение.' not in decision.messages
    assert [c['purpose'] for c in ai.calls] == ['direct_route', 'assessment', 'generation']


def test_invalid_route_falls_back_to_established_analysis():
    def invalid(payload):
        return routed(payload, route='UNKNOWN')
    engine, req, _, ai, _, _ = configured_engine(
        'Продолжим?', [invalid, assessment, assessment])
    assert engine.process(req).action == 'RESPOND'
    assert [c['purpose'] for c in ai.calls] == ['direct_route', 'assessment', 'generation']


@pytest.mark.parametrize('bad_route', [False, True])
def test_safety_flag_never_triggers_fallback(bad_route):
    def flagged(payload):
        return routed(payload, route='UNKNOWN' if bad_route else 'DIALOGUE',
                      risk_flags=['synthetic_risk'])
    engine, req, state, ai, selector, _ = configured_engine('Спасибо.', [flagged])
    decision = engine.process(req)
    assert decision.reason == 'model_flagged_sensitive_content'
    assert not decision.messages and not state.saved and len(ai.calls) == 1 and not selector.calls


def test_provider_failure_has_no_implicit_retry():
    engine, req, _, ai, selector, _ = configured_engine(
        'Спасибо.', [CoachAIError('synthetic provider timeout')])
    decision = engine.process(req)
    assert decision.reason == 'CoachAIError' and len(ai.calls) == 1 and not selector.calls


@pytest.mark.parametrize('mode,phases', [('auto_report', ['assessment', 'generation']),
                                        ('weekly_review', ['review']), ('track', ['track'])])
def test_other_modes_are_not_rerouted(mode, phases):
    engine, req, _, ai, _, _ = configured_engine(
        'Сегодня закончил учебную задачу.', [assessment, assessment], mode=mode)
    assert engine.process(req).action == 'RESPOND'
    assert [c['purpose'] for c in ai.calls] == phases


def test_current_only_without_archive_stays_current_only():
    state = State()
    state.grants = state.grants.__class__(**{
        **state.grants.__dict__, 'retain_source': False, 'historical_inference': False})
    engine, req, state, ai, selector, _ = setup(
        [], state=state, ai=AI([routed]), mode='direct',
        current_text='Спасибо.', source_id=None, source_checksum='a'*64)
    engine.direct_router_enabled = True
    decision = engine.process(req)
    assert decision.action == 'RESPOND', decision.reason
    payload = json.loads(ai.calls[0]['messages'][-1]['content'])
    assert len(payload['sources']) == 1 and payload['sources'][0]['is_current_only']
    assert payload['conversation'] == [] and decision.dependencies == ()
    assert not state.saved and not selector.calls


def test_real_gateway_dialogue_reserves_exactly_one_operation_and_compacts_proofs():
    from app_v2.services.coach_ai import CoachAI, CoachAIConfig
    from tests_v2.unit.test_coach_context_budget import SyntheticProvider
    from tests_v2.unit.test_coach_dialogue_quote_review import TrackingBudget

    prior, state = multi_proof_conversation()
    budget = TrackingBudget()
    provider = SyntheticProvider(budget)
    provider.transform = lambda payload, _: routed(payload)
    config = CoachAIConfig('synthetic-context-model', None, 272000, 16000,
                           1000000, 2000000, 40, budget_mode='observe')
    engine, req, _, _, selector, _ = setup(
        [source(1, 'Спасибо, это полезно.'), *prior], state=state,
        ai=CoachAI(budget, provider, config), mode='direct')
    engine.direct_router_enabled = True
    decision = engine.process(req)
    assert decision.action == 'RESPOND', decision.reason
    assert len(provider.calls) == len(budget.operations) == 1
    assert budget.operations[0][1] == 'direct_route'
    assert len(provider.calls[0]['sources']) == 1
    assert len(decision.dependencies) == 21 and not selector.calls


def test_feature_off_preserves_existing_pipeline():
    engine, req, _, ai, selector, _ = configured_engine(
        'Спасибо.', [assessment, assessment])
    engine.direct_router_enabled = False
    assert engine.process(req).action == 'RESPOND'
    assert [c['purpose'] for c in ai.calls] == ['assessment', 'generation']
    assert selector.calls
