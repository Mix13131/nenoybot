"""No network or real credentials: test the reference gate itself."""
import pytest

from app_v2.services.coach_ai import CoachAIConfig
from tests_v2.coach_reference_gate import main, run_gate, TEST_KEY


def test_reference_gate_mock_checks_real_http_adapter_and_two_retrieved_reports():
    cfg = CoachAIConfig('synthetic-http-mock', 2_000_000, 131072, 4096,
                        1_000_000, 2_000_000, 10)
    report = run_gate(cfg)
    assert report['mode'] == 'mock'
    assert report['mechanical_pass'] == 7 and report['calls'] == 9
    assert report['activation'] == 'NO_GO'
    assert report['semantic_review'] == 'NOT_A_LIVE_TEST'
    for case in report['cases']:
        assert all(case['checks'].values()), case
        assert case['semantic_review'] == 'SCRIPTED_MOCK_ONLY'


def test_live_mode_without_dedicated_key_cannot_use_generic_credentials(monkeypatch, capsys):
    monkeypatch.delenv(TEST_KEY, raising=False)
    monkeypatch.setenv('OPENAI_API_KEY', 'synthetic-not-an-authorized-test-key')
    with pytest.raises(SystemExit) as exc:
        main(['--live'])
    assert exc.value.code == 2
    assert 'no API call made' in capsys.readouterr().err


def test_live_mode_refuses_runtime_environment(monkeypatch, capsys):
    monkeypatch.setenv(TEST_KEY, 'synthetic-only')
    monkeypatch.setenv('COACH_DATABASE_URL', 'postgresql://synthetic.invalid/unused')
    with pytest.raises(SystemExit) as exc:
        main(['--live', '--model', 'test-model', '--input-price', '100',
              '--output-price', '200', '--cap', '100000'])
    assert exc.value.code == 2
    assert 'runtime credentials present' in capsys.readouterr().err


def test_run_budget_prevents_any_request_when_cap_is_below_reservation():
    cfg = CoachAIConfig('synthetic-http-mock', 1, 131072, 4096,
                        1_000_000, 2_000_000, 10)
    report = run_gate(cfg)
    assert report['calls'] == 0
    assert report['mechanical_pass'] == 0
    assert all(c['status'] == 'FAIL' for c in report['cases'])
