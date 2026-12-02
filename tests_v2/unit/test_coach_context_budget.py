"""Regression for a large Russian context using the real JSON gateway, no live AI."""
from dataclasses import replace
from datetime import timedelta
import json

import pytest

from app_v2.services.coach_ai import CoachAI, CoachAIConfig, CoachAIConfigurationError, ProviderResponse
from tests_v2.unit.test_coach_ai import FakeBudget
from tests_v2.unit.test_coach_engine import NOW, State, assessment, setup, source, SourceProof


class SyntheticProvider:
    def __init__(self, budget):
        self.budget = budget
        self.calls = []
        self.transform = None

    def complete_json(self, **kwargs):
        assert self.budget.events[-1] == 'reserve_committed'
        payload = json.loads(kwargs['messages'][-1]['content'])
        self.calls.append(payload)
        result = assessment(payload)
        if self.transform is not None:
            result = self.transform(payload, result)
        return ProviderResponse(json.dumps(result, ensure_ascii=False),
                                1000, 100, 'synthetic-context-model')


def scenario(mode='direct', max_input_tokens=272000):
    budget = FakeBudget()
    provider = SyntheticProvider(budget)
    cfg = CoachAIConfig('synthetic-context-model', None, max_input_tokens, 16000,
                        1000000, 2000000, 40, budget_mode='observe')
    ai = CoachAI(budget, provider, cfg)
    sources = [source(1, 'Арни, оцени отчёт.', occurred_at=NOW-timedelta(seconds=1))]
    sources.extend(source(i, ('Учебный отчёт: выполнена задача, проверен результат. ' * 30)[:1200],
                          occurred_at=NOW-timedelta(days=i)) for i in range(2, 31))
    state = State()
    # Recent dialogue and archive overlap. The original gateway counted the
    # serialized evidence, dialogue and schema independently in one payload.
    state.conversation = [
        {'role': 'user', 'text': s.available_text,
         'telegram_message_id': s.telegram_message_id, 'occurred_at': s.occurred_at,
         'source_proofs': (SourceProof(s.source_id, s.checksum, s.access_version),)}
        for s in reversed(sources[24:30])
    ]
    engine, req, _, _, selector, _ = setup(sources, state=state, ai=ai, mode=mode)
    # Match the production SQL source-selection ceiling (24 rows).
    selector.sources = tuple(sources[:24])
    return engine, req, state, provider, budget, sources


def test_large_direct_context_still_returns_grounded_answer(capsys):
    engine, req, state, provider, budget, sources = scenario()
    decision = engine.process(req)
    assert decision.action == 'RESPOND', decision.reason
    assert [p['phase'] for p in provider.calls] == ['assessment', 'generation']
    final = provider.calls[-1]
    ids = {s['source_id'] for s in final['sources']}
    assert req.source_id in ids
    assert len(ids) < len(sources)
    assert all(r['source_id'] in ids for turn in final['conversation'] for r in turn['source_refs'])
    assert all(r['source_id'] in ids for card in final['source_backed_memory'] for r in card['source_refs'])
    assert final['coverage']['provided_source_count'] == len(ids)
    assert final['coverage']['context_budget_limited'] is True
    assert set(decision.structured['all_provided_source_ids']) == {
        s['source_id'] for p in provider.calls for s in p['sources']}
    assert set(p.source_id for p in decision.dependencies) == set(decision.structured['all_provided_source_ids'])
    assert len([e for e in budget.events if e == 'reserve_committed']) == 2
    telemetry = capsys.readouterr().out
    assert 'coach_context_fit' in telemetry
    event = next(json.loads(line) for line in telemetry.splitlines()
                 if json.loads(line).get('event') == 'coach_context_fit')
    assert event['initial_input_upper_bound'] > event['max_input_tokens']
    assert event['final_input_upper_bound'] <= event['max_input_tokens']
    assert 'Учебный отчёт' not in telemetry and req.source_id not in telemetry
    assert all(s.source_id in engine.selector.current_sources for s in sources)



def test_prior_phase_sources_remain_dependencies_even_if_generation_drops_them():
    engine, req, state, provider, _, _ = scenario(max_input_tokens=60000)
    decision = engine.process(req)
    assert decision.action == 'RESPOND', decision.reason
    earlier, final = [{s['source_id'] for s in p['sources']} for p in provider.calls]
    assert earlier - final  # A genuinely omitted earlier-phase source.
    assert {p.source_id for p in decision.dependencies} == earlier | final
    assert {p.source_id for p in state.saved[-1]['source_proofs']} == earlier | final


def test_generation_cannot_cite_previously_seen_but_omitted_source():
    engine, req, state, provider, _, _ = scenario(max_input_tokens=60000)
    def cite_omitted(payload, result):
        if payload['phase'] == 'generation':
            final = {s['source_id'] for s in payload['sources']}
            omitted = next(s for s in provider.calls[0]['sources'] if s['source_id'] not in final)
            result['messages'][0]['source_refs'] = [{k: omitted[k] for k in ('source_id', 'checksum')}]
        return result
    provider.transform = cite_omitted
    decision = engine.process(req)
    assert decision.action == 'SILENCE' and decision.reason == 'unprovided_source_ref'
    assert len(provider.calls) == 2 and state.offers == []


def test_revoking_earlier_phase_source_still_blocks_final_publication():
    engine, req, state, provider, _, _ = scenario(max_input_tokens=60000)
    def revoke_omitted(payload, result):
        if payload['phase'] == 'generation':
            final = {s['source_id'] for s in payload['sources']}
            omitted = next(s for s in provider.calls[0]['sources'] if s['source_id'] not in final)
            engine.archive.denied.add(omitted['source_id'])
        return result
    provider.transform = revoke_omitted
    decision = engine.process(req)
    assert decision.action == 'SILENCE' and decision.reason == 'permission_or_source_changed'
    assert len(provider.calls) == 2 and state.offers == []


def test_mandatory_input_never_dropped_or_sent_when_limit_cannot_fit(capsys):
    engine, req, state, provider, budget, _ = scenario(max_input_tokens=16000)
    decision = engine.process(req)
    assert decision.action == 'SILENCE' and decision.reason == 'CoachAIConfigurationError'
    assert not provider.calls and not budget.events and not state.saved
    assert 'mandatory_context_over_limit' in capsys.readouterr().out


def test_other_configuration_error_is_not_treated_as_context_overflow(capsys):
    engine, req, _, provider, budget, _ = scenario()
    def invalid(**kwargs):
        raise CoachAIConfigurationError('synthetic invalid schema')
    engine.ai.estimate_request = invalid
    decision = engine.process(req)
    assert decision.reason == 'CoachAIConfigurationError'
    assert not provider.calls and not budget.events
    telemetry = capsys.readouterr().out
    assert 'invalid_configuration' in telemetry and 'synthetic invalid schema' not in telemetry


def test_weekly_review_prefers_window_and_preserves_endpoints():
    engine, req, _, provider, budget, sources = scenario(mode='weekly_review', max_input_tokens=190000)
    req = replace(req, days=24)
    decision = engine.process(req)
    assert decision.action == 'RESPOND', decision.reason
    assert len(provider.calls) == 1
    final = provider.calls[0]
    ids = {s['source_id'] for s in final['sources']}
    assert sources[0].source_id in ids and sources[23].source_id in ids
    assert not ids.intersection(s.source_id for s in sources[24:])
    assert final['coverage']['supporting_sources_outside_window'] == 0
    assert final['coverage']['selected_sources'] == len(ids)
    assert final['coverage']['context_budget_limited'] is True
    assert 'ограниченная выборка' in decision.text


def test_gateway_reports_only_numeric_details_before_any_reservation():
    engine, _, _, provider, budget, _ = scenario(max_input_tokens=16000)
    with pytest.raises(CoachAIConfigurationError) as caught:
        engine.ai.estimate_request(messages=[{'role':'user','content':'Синтетический текст ' * 5000}])
    assert caught.value.input_upper_bound > caught.value.max_input_tokens == 16000
    assert 'Синтетический текст' not in str(caught.value)
    assert not provider.calls and not budget.events



def test_trimming_removes_dependent_memory_cards_with_their_source():
    engine, req, state, provider, _, sources = scenario(max_input_tokens=60000)
    item = sources[12]
    state.cards = [{'id': 'synthetic-memory-card', 'episode_type': 'goal',
                    'summary': 'Учебная цель', 'status': 'active',
                    'source_proofs': (SourceProof(item.source_id, item.checksum, item.access_version),)}]
    decision = engine.process(req)
    assert decision.action == 'RESPOND', decision.reason
    final = provider.calls[-1]
    ids = {s['source_id'] for s in final['sources']}
    assert item.source_id not in ids
    assert not final['source_backed_memory']
    assert state.cards[0]['id'] == 'synthetic-memory-card'
