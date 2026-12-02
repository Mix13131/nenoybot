"""Quote repair in normal dialogue; no production messages or live calls."""
import pytest

from app_v2.services.coach_ai import CoachAI, CoachAIConfig
from tests_v2.unit.test_coach_ai import FakeBudget
from tests_v2.unit.test_coach_context_budget import SyntheticProvider, scenario
from tests_v2.unit.test_coach_engine import State, assessment, conversation_turn, setup, source


class TrackingBudget(FakeBudget):
    def __init__(self):
        super().__init__()
        self.operations = []

    def reserve(self, **kwargs):
        self.operations.append((kwargs['operation_id'], kwargs['purpose']))
        super().reserve(**kwargs)


def dialogue(mode='direct'):
    current = source(1, 'Спасибо, такой формат подходит.')
    prior = source(2, 'Мне нужно проверить учебный план.')
    assistant_text = 'Хороший вариант — начать с черновика.'
    state = State()
    state.conversation = [conversation_turn('assistant', assistant_text, prior)]
    budget = TrackingBudget()
    provider = SyntheticProvider(budget)
    cfg = CoachAIConfig('synthetic-context-model', None, 272000, 16000,
                        1000000, 2000000, 40, budget_mode='observe')
    engine, req, _, _, _, archive = setup([current, prior], state=state,
        ai=CoachAI(budget, provider, cfg), mode=mode)
    return engine, req, state, provider, budget, archive, assistant_text


def mismatched(payload, assistant_text):
    result = assessment(payload)
    result['facts'][0]['quote'] = assistant_text
    return result


@pytest.mark.parametrize('mode', ['direct', 'auto_report'])
def test_bad_quote_gets_one_fresh_grounded_dialogue_review(mode, capsys):
    engine, req, state, provider, budget, _, assistant_text = dialogue(mode)
    def transform(payload, result):
        if payload['phase'] == 'assessment':
            return assessment(payload, facts=False)
        if payload['phase'] == 'generation':
            return mismatched(payload, assistant_text)
        return assessment(payload, facts=False, messages=[
            {'text': 'Тогда сохраним этот формат.', 'source_refs': []}])
    provider.transform = transform
    decision = engine.process(req)
    assert decision.action == 'RESPOND', decision.reason
    assert decision.messages == ('Тогда сохраним этот формат.',)
    assert not state.saved and not state.offers
    assert [purpose for _, purpose in budget.operations] == [
        'assessment', 'generation', 'generation_review']
    assert len({operation for operation, _ in budget.operations}) == 3
    assert len(provider.calls) == 3
    telemetry = capsys.readouterr().out
    assert 'coach_generation_review' in telemetry and 'fact_is_not_an_exact_source_quote' in telemetry
    assert assistant_text not in telemetry and req.source_id not in telemetry
    assert {p.source_id for p in decision.dependencies} == {
        s['source_id'] for call in provider.calls for s in call['sources']}


def test_persistent_misquote_is_never_published_or_persisted():
    engine, req, state, provider, budget, _, assistant_text = dialogue()
    provider.transform = lambda p, r: (assessment(p, facts=False)
        if p['phase'] == 'assessment' else mismatched(p, assistant_text))
    decision = engine.process(req)
    assert decision.action == 'SILENCE'
    assert decision.reason == 'fact_is_not_an_exact_source_quote'
    assert not decision.messages and not state.saved and not state.offers
    assert len(provider.calls) == len(budget.operations) == 3


def test_permission_revoked_during_first_generation_prevents_review():
    engine, req, state, provider, budget, archive, assistant_text = dialogue()
    def transform(payload, result):
        if payload['phase'] == 'assessment':
            return assessment(payload, facts=False)
        archive.denied.add(req.source_id)
        return mismatched(payload, assistant_text)
    provider.transform = transform
    decision = engine.process(req)
    assert decision.reason == 'permission_or_source_changed'
    assert len(provider.calls) == len(budget.operations) == 2
    assert not state.saved and not state.offers


def test_review_does_not_bypass_risk_flags():
    engine, req, state, provider, budget, _, assistant_text = dialogue()
    def transform(payload, result):
        if payload['phase'] == 'assessment':
            return assessment(payload, facts=False)
        if payload['phase'] == 'generation':
            return mismatched(payload, assistant_text)
        return assessment(payload, facts=False, risk_flags=['synthetic_risk'])
    provider.transform = transform
    decision = engine.process(req)
    assert decision.reason == 'model_flagged_sensitive_content'
    assert len(provider.calls) == len(budget.operations) == 3
    assert not state.saved and not state.offers


def test_quote_review_also_fits_large_context_before_reservation():
    engine, req, state, provider, budget, _ = scenario()
    def transform(payload, result):
        if payload['phase'] == 'generation':
            result['facts'][0]['quote'] = 'Неподтверждённая синтетическая цитата.'
        return result
    provider.transform = transform
    decision = engine.process(req)
    assert decision.action == 'RESPOND', decision.reason
    assert [p['phase'] for p in provider.calls] == [
        'assessment', 'generation', 'generation_review']
    assert len([e for e in budget.events if e == 'reserve_committed']) == 3
    assert all(p.source_id in decision.structured['all_provided_source_ids'] for p in decision.dependencies)
