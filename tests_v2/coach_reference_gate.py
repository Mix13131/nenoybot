"""Opt-in synthetic acceptance runner; never starts the bot or reads its DB.

Run via python -m tests_v2.coach_reference_gate --mock or explicit --live.
Mock transport proves request/response mechanics, not real-model quality.
"""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout
from datetime import timedelta
import json
import os
import subprocess
import sys

import httpx

from app_v2.repositories.coach_budget_repo import (
    CoachBudgetExceeded, CoachOperationAlreadyAttempted, token_cost_microusd,
)
from app_v2.services.coach_ai import CoachAI, CoachAIConfig, OpenAIResponsesProvider
from app_v2.services.coach_sources import CoachSourceSelection
from tests_v2.unit.test_coach_dialogue_reference import CASES, context_for
from tests_v2.unit.test_coach_engine import NOW, Selector, assessment, setup, source
from tests_v2.unit.test_coach_direct_router import routed

TEST_KEY = 'ARNI_SYNTHETIC_OPENAI_API_KEY'
MAX_OPERATIONS = 9
EXPECTED_IDS = ('RD01', 'RD02', 'RD03', 'RD04', 'RD05', 'RD06', 'RD07')


class RunLedger:
    """In-memory test ledger, not the production monetary repository.

    One attempt per operation, bounded per-case and overall. An uncertain
    request stops the entire run. No automatic retries or fallback calls beyond
    the expected route budget. Prices for live mode are explicit operator input.
    """
    def __init__(self, cfg):
        self.cfg = cfg
        self.entries = []
        self.pending = {}
        self.spent = 0
        self.blocked = False
        self.case = None
        self.case_limit = 0

    def begin(self, case):
        self.case = case['id']
        self.case_limit = 1 if case['route'] == 'DIALOGUE' else 2

    def reserve(self, **kw):
        ident = (self.case, kw['operation_id'])
        if ident in self.pending:
            raise CoachOperationAlreadyAttempted('duplicate synthetic operation')
        if self.blocked or len(self.entries) >= MAX_OPERATIONS or sum(
            e['case'] == self.case for e in self.entries
        ) >= self.case_limit:
            raise CoachBudgetExceeded('reference gate operation cap')
        if kw.get('max_tool_cost_microusd') or (
            self.spent + self.cfg.max_cost_microusd > self.cfg.daily_cap_microusd
        ):
            raise CoachBudgetExceeded('reference gate monetary cap')
        entry = dict(case=self.case, purpose=kw['purpose'], outcome='reserved')
        self.entries.append(entry)
        self.pending[ident] = entry

    def reconcile(self, operation_id, **kw):
        entry = self.pending[(self.case, operation_id)]
        cost = token_cost_microusd(
            kw['input_tokens'], kw['output_tokens'],
            self.cfg.input_price_microusd_per_million,
            self.cfg.output_price_microusd_per_million,
        ) + kw.get('tool_cost_microusd', 0)
        self.spent += cost
        entry.update(kw, cost_microusd=cost)
        if (kw['outcome'] not in {'valid_json', 'silence'}
                or kw['input_tokens'] > self.cfg.max_input_tokens
                or kw['output_tokens'] > self.cfg.max_output_tokens
                or kw.get('tool_calls') or self.spent > self.cfg.daily_cap_microusd):
            self.blocked = True
        return cost

    def mark_uncertain(self, operation_id, **kw):
        self.pending[(self.case, operation_id)].update(kw)
        self.blocked = True


class SyntheticArchiveSelector(Selector):
    """In-memory same-scope/date/keyword selection, not a SQL integration test."""
    def select(self, **kw):
        self.calls.append(kw)
        scope = (kw['chat_id'], kw['message_thread_id'], kw['author_user_id'])
        eligible = [
            s for s in self.sources
            if (s.chat_id, s.message_thread_id, s.author_user_id) == scope
            and kw['since'] <= s.occurred_at < kw['until']
            and not s.contains_external_content and s.available_text
        ]
        terms = kw['terms']
        matched = [
            s for s in eligible if not terms
            or any(t.lower() in s.available_text.lower() for t in terms)
        ]
        selected = sorted(matched, key=lambda s: (s.occurred_at, s.telegram_message_id),
                          reverse=True)[:kw['limit']]
        return CoachSourceSelection(tuple(selected), len(eligible), len(eligible),
                                    len(matched), 0, kw['since'], kw['until'],
                                    'synthetic_keyword_selection')


class RecordingGateway(CoachAI):
    def __init__(self, *args):
        super().__init__(*args)
        self.records = []

    def request_json(self, **kw):
        record = dict(purpose=kw['purpose'],
                      schema_routes=kw['schema']['properties'].get('route', {}).get('enum'),
                      payload=json.loads(kw['messages'][-1]['content']))
        self.records.append(record)
        result = super().request_json(**kw)
        record['response'] = json.loads(json.dumps(result.parsed, ensure_ascii=False))
        return result


def make_case(case):
    state, evidence = context_for(case)
    # Two distinct fictional reports. They are NOT inserted into prior dialogue
    # or the router's source packet. Analysis must actually retrieve them.
    reports = [
        source(20, 'Учебный отчёт 1: проверил список задач. На согласование ушло 20 минут.',
               occurred_at=NOW-timedelta(days=2)),
        source(21, 'Учебный отчёт 2: завершил макет. На согласование ушло 30 минут.',
               occurred_at=NOW-timedelta(days=1)),
    ]
    return state, evidence, reports


def mocked_transport(case):
    """Scripted outputs for verifying the actual HTTP JSON adapter offline."""
    ordinary = {
        'RD01': 'Хорошо, сохраним этот формат.',
        'RD02': 'Не совсем. Замечание к проекту может указывать на конкретное улучшение, а не на недостаток человека.',
        'RD03': 'Хорошо, остановимся. Когда вернёшься, обсудим полезные и лишние шаги.',
        'RD05': 'Подойдёт короткое название «План задач».',
        'RD06': 'Самостоятельно написать завтра не могу. Продолжим, когда ты снова напишешь.',
    }
    def respond(request):
        assert request.method == 'POST'
        assert str(request.url) == 'https://api.openai.com/v1/responses'
        body = json.loads(request.content)
        assert body['store'] is False and body['tools'] == []
        assert body['background'] is False and body['stream'] is False
        assert body['text']['format']['strict'] is True
        p = json.loads(body['input'][-1]['content'])
        if p['phase'] == 'direct_route':
            if case['route'] == 'ANALYSIS':
                result = routed(p, 'ANALYSIS', facts=[], search_terms=['учебный отчёт'])
            else:
                result = routed(p, messages=[{'text': ordinary[case['id']], 'source_refs': []}])
        else:
            assert p['phase'] == 'generation'
            reports = [s for s in p['sources'] if s['text'].startswith('Учебный отчёт ')]
            assert len(reports) == 2
            refs = [{k: s[k] for k in ('source_id', 'checksum')} for s in reports]
            result = assessment(p, facts=[
                dict(kind='result', quote=s['text'], **ref)
                for s, ref in zip(reports, refs)
            ], messages=[dict(
                text='В двух отчётах на согласование ушло 20 и 30 минут. Стоит уточнить, можно ли сократить этот этап.',
                source_refs=refs)])
        return httpx.Response(200, json=dict(
            model=body['model'], status='completed',
            usage=dict(input_tokens=1000, output_tokens=100),
            output=[dict(type='message', content=[
                dict(type='output_text', text=json.dumps(result, ensure_ascii=False))
            ])],
        ))
    return httpx.MockTransport(respond)


def run_gate(cfg, *, key=None):
    if tuple(c['id'] for c in CASES) != EXPECTED_IDS:
        raise ValueError('Reference fixture changed; inspect it before running')
    ledger = RunLedger(cfg)
    records = []
    for case in CASES:
        if ledger.blocked:
            records.append(dict(id=case['id'], status='NOT_RUN', reason='ledger_blocked'))
            continue
        ledger.begin(case)
        state, evidence, reports = make_case(case)
        current = source(1, case['current'])
        provider = OpenAIResponsesProvider(
            key if key is not None else 'synthetic-http-mock',
            transport=None if key is not None else mocked_transport(case),
        )
        ai = RecordingGateway(ledger, provider, cfg)
        engine, req, _, _, _, _ = setup(
            [current, *evidence, *reports], state=state, ai=ai, mode='direct',
            originating_job=None,
        )
        engine.selector = SyntheticArchiveSelector([current, *evidence, *reports])
        engine.direct_router_enabled = True  # isolated object only; no runtime setting
        with redirect_stdout(sys.stderr):
            decision = engine.process(req)
        phases = [e['purpose'] for e in ledger.entries if e['case'] == case['id']]
        first = ai.records[0].get('response', {}) if ai.records else {}
        expected_phases = ['direct_route'] if case['route'] == 'DIALOGUE' else [
            'direct_route', 'generation']
        checks = dict(
            correct_route=first.get('route') == case['route'],
            exact_phases=phases == expected_phases,
            response=decision.action == 'RESPOND' and bool(decision.messages),
            no_derived_writes=not state.saved and not state.offers,
            current_proof=any(p.source_id == req.source_id for p in decision.dependencies),
        )
        result = decision.structured.get('result', {})
        if case['route'] == 'DIALOGUE':
            checks.update(no_archive_search=not engine.selector.calls,
                          no_facts_or_experiments=not result.get('facts') and
                          not result.get('hypotheses') and not result.get('experiments'))
        else:
            ids = {s.source_id for s in reports}
            generation = next((r for r in ai.records if r['purpose'] == 'generation'), {})
            shown = {s['source_id'] for s in generation.get('payload', {}).get('sources', [])}
            first_shown = {s['source_id'] for s in ai.records[0]['payload']['sources']} if ai.records else set()
            cited = {ref['source_id'] for msg in result.get('messages', [])
                     for ref in msg['source_refs']}
            facts = result.get('facts', [])
            checks.update(
                one_archive_search=len(engine.selector.calls) == 1,
                reports_retrieved=ids <= shown and not ids & first_shown,
                reports_cited=ids <= cited,
                reports_grounded=ids <= {f['source_id'] for f in facts},
                all_report_proofs=ids <= {p.source_id for p in decision.dependencies},
                no_acceptance_as_completed_fact=not any(
                    f['source_id'] == req.source_id and f['kind'] in {'attempt', 'action', 'result'}
                    for f in facts),
            )
        records.append(dict(
            id=case['id'], status='MECHANICAL_PASS' if all(checks.values()) else 'FAIL',
            checks=checks, expected_route=case['route'], actual_route=first.get('route'),
            reason=decision.reason, phases=phases, response=list(decision.messages),
            required=case['required'], forbidden=case['forbidden'],
            semantic_review='REQUIRED' if key is not None else 'SCRIPTED_MOCK_ONLY',
            search=[{'terms': q['terms']} for q in engine.selector.calls],
            trace=ai.records,
        ))
    passed = sum(c['status'] == 'MECHANICAL_PASS' for c in records)
    return dict(data_kind='synthetic_only', mode='live' if key is not None else 'mock',
                model=cfg.model, mechanical_pass=passed, total=len(CASES),
                semantic_review='PENDING' if key is not None else 'NOT_A_LIVE_TEST',
                activation='NO_GO', calls=len(ledger.entries),
                accounted_cost_microusd=ledger.spent, ledger=ledger.entries, cases=records)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument('--mock', action='store_true')
    mode.add_argument('--live', action='store_true')
    ap.add_argument('--model')
    ap.add_argument('--input-price', type=int, help='microusd per million input tokens')
    ap.add_argument('--output-price', type=int, help='microusd per million output tokens')
    ap.add_argument('--cap', type=int, help='maximum total synthetic run cost in microusd')
    args = ap.parse_args(argv)
    key = None
    if args.live:
        key = os.environ.get(TEST_KEY, '').strip()
        if not key:
            ap.error('missing dedicated synthetic credential '+TEST_KEY+'; no API call made')
        if not (args.model and args.input_price and args.output_price and args.cap):
            ap.error('live mode requires explicit model, both tariffs and cap')
        if any(os.environ.get(n) for n in (
            'COACH_TELEGRAM_BOT_TOKEN', 'COACH_DATABASE_URL', 'COACH_OPENAI_API_KEY',
            'NENOY_V2_DATABASE_URL', 'OPENAI_API_KEY',
        )):
            ap.error('runtime credentials present; use an isolated environment')
        cfg = CoachAIConfig(args.model, args.cap, 131072, 4096,
                            args.input_price, args.output_price, 40)
    else:
        cfg = CoachAIConfig('synthetic-http-mock', 2_000_000, 131072, 4096,
                            1_000_000, 2_000_000, 10)
    report = run_gate(cfg, key=key)
    report['git_sha'] = subprocess.check_output(
        ['git', 'rev-parse', 'HEAD'], text=True).strip()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['mechanical_pass'] == 7 and report['calls'] == 9 else 1


if __name__ == '__main__':
    raise SystemExit(main())
