# -*- coding: utf-8 -*-
"""三档风险等级映射测试：risk_policy_for_action 与 policy_for_action_id"""
from types import SimpleNamespace

import pytest

from app.devices.as_tool import risk_policy_for_action, policy_for_action_id


def _action(risk_level="readonly", category="query"):
    return SimpleNamespace(risk_level=risk_level, category=category)


def test_high_risk_block():
    """high_risk + 阻断 → 高危 + device:edit"""
    assert risk_policy_for_action(_action("high_risk", "block")) == ("high", ("device", "edit"))


def test_high_risk_dispose():
    """high_risk + 处置 → 高危 + device:edit"""
    assert risk_policy_for_action(_action("high_risk", "dispose")) == ("high", ("device", "edit"))


def test_high_risk_query():
    """high_risk + 查询 → 高危 + device:edit（风险等级优先，不因 category 降级）"""
    assert risk_policy_for_action(_action("high_risk", "query")) == ("high", ("device", "edit"))


def test_medium_dispose_keeps_high():
    """medium + 处置 → 保持高危 + device:edit（不降级）"""
    assert risk_policy_for_action(_action("medium", "dispose")) == ("high", ("device", "edit"))


def test_medium_block_keeps_high():
    """medium + 阻断 → 保持高危 + device:edit（不降级）"""
    assert risk_policy_for_action(_action("medium", "block")) == ("high", ("device", "edit"))


def test_medium_query_needs_operate():
    """medium + 查询 → 中危 + device:operate（不再当只读，需操作权限）"""
    assert risk_policy_for_action(_action("medium", "query")) == ("medium", ("device", "operate"))


def test_readonly_query():
    """readonly + 查询 → 低危 + device:view"""
    assert risk_policy_for_action(_action("readonly", "query")) == ("low", ("device", "view"))


def test_no_risk_level_defaults_readonly():
    """无风险等级 → 默认只读"""
    assert risk_policy_for_action(_action("", "query")) == ("low", ("device", "view"))


def test_risk_level_case_insensitive():
    """风险等级大小写不敏感"""
    assert risk_policy_for_action(_action("HIGH_RISK", "block")) == ("high", ("device", "edit"))


class _FakeDB:
    """模拟 DB：返回指定 action 或 None"""

    def __init__(self, action):
        self._action = action

    def query(self, model):
        return self

    def filter(self, *a, **k):
        return self

    def first(self):
        return self._action


def test_policy_for_action_id_unknown():
    """查不到动作 → None"""
    assert policy_for_action_id(_FakeDB(None), 999) is None


def test_policy_for_action_id_invalid():
    """非数字 action_id → None"""
    assert policy_for_action_id(_FakeDB(None), "abc") is None


def test_policy_for_action_id_medium_query():
    """policy_for_action_id 走三档映射：medium 查询 → operate"""
    assert policy_for_action_id(_FakeDB(_action("medium", "query")), 1) == ("medium", ("device", "operate"))
