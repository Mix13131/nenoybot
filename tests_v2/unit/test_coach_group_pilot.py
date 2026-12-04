"""Opt-in pilot: no real Telegram IDs, secrets, or network."""
from dataclasses import replace
from types import SimpleNamespace
import pytest

from app_v2.coach_config import CoachConfigurationError, load_coach_config
from tests_v2.unit.test_coach_multigroup_runtime import CHAT, joined_config


def test_router_switch_never_enables_unlisted_group():
    cfg = load_coach_config({
        "COACH_GROUP_MODE": "joined_groups",
        "COACH_DIRECT_ROUTER_ENABLED": "1",
        "COACH_DIRECT_ROUTER_CHAT_IDS": str(CHAT),
    })
    assert cfg.direct_router_for(CHAT, 17)
    assert cfg.direct_router_for(CHAT, 19)
    assert not cfg.direct_router_for(CHAT - 1, 17)
    assert not cfg.direct_router_for(CHAT, 0)
    assert not replace(cfg, direct_router_enabled=False).direct_router_for(CHAT, 17)
    assert not replace(cfg, direct_router_chat_ids=()).direct_router_for(CHAT, 17)


def test_empty_allowlist_is_fail_closed_even_with_master_switch():
    cfg = load_coach_config({"COACH_GROUP_MODE": "joined_groups", "COACH_DIRECT_ROUTER_ENABLED": "1"})
    assert cfg.direct_router_enabled
    assert not cfg.direct_router_for(CHAT, 17)


@pytest.mark.parametrize("value", ["all", "*", "123", "0", "-0", "-1,", "-9999999999999999999", "-1e3"])
def test_invalid_pilot_groups_are_rejected(value):
    with pytest.raises(CoachConfigurationError, match="COACH_DIRECT_ROUTER_CHAT_IDS"):
        load_coach_config({"COACH_GROUP_MODE": "joined_groups", "COACH_DIRECT_ROUTER_CHAT_IDS": value})


def test_configured_scope_stays_a_separate_constraint():
    cfg = load_coach_config({"COACH_CHAT_ID": str(CHAT), "COACH_TOPIC_IDS": "17",
        "COACH_DIRECT_ROUTER_ENABLED": "1", "COACH_DIRECT_ROUTER_CHAT_IDS": str(CHAT)})
    assert cfg.direct_router_for(CHAT, 17)
    assert not cfg.direct_router_for(CHAT, 19)
    with pytest.raises(CoachConfigurationError, match="configured group mismatch"):
        load_coach_config({"COACH_CHAT_ID": str(CHAT), "COACH_DIRECT_ROUTER_CHAT_IDS": str(CHAT - 1)})


def test_worker_uses_scope_specific_switch_without_changing_group_admission(monkeypatch):
    from app_v2 import coach_worker as module
    seen = []
    monkeypatch.setattr(module, "CoachRepository", lambda *a, **kw: SimpleNamespace(assert_identity=lambda: None))
    monkeypatch.setattr(module, "SourceArchiveRepository", lambda *a, **kw: None)
    monkeypatch.setattr(module, "CoachDialogueRepository", lambda *a, **kw: None)
    monkeypatch.setattr(module, "CoachEngine", lambda **kw: seen.append(kw["direct_router_enabled"]))
    cfg = joined_config(direct_router_enabled=True, direct_router_chat_ids=(CHAT,))
    for group in (CHAT, CHAT - 1):
        module.build_worker(None, cfg, 17, chat_id=group, sender=object())
    assert seen == [True, False]
