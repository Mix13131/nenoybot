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
    if expected == 'DIALOGUE':
        assert [c['purpose'] for c in ai.calls] == ['direct_route']
        assert not selector.calls and not state.saved and not state.offers
    else:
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
