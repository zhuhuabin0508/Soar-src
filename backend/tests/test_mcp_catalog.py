# -*- coding: utf-8 -*-
"""MCP 对外口径单测：五类归属 + 恒等式（对外可用 + Σ各排除原因 == 工具总数）。

背景：此前「MCP 暴露了几个工具」在管理接口、MCP 服务端、前端卡片三处
各算一遍，数字互不相等（89 / 87 / 拼接值）。本测试锁死统一口径函数
app.core.tools.mcp_catalog.mcp_tool_catalog() 的分类结果，防止回归。
"""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app.core.tools import mcp_catalog as mc


def _tool(name, tool_type="code", enabled=True, status="active", exposed=True, tid=1):
    return SimpleNamespace(
        id=tid, name=name, tool_type=tool_type, enabled=enabled, status=status,
        mcp_exposed=exposed, tool_source="manual", category="", description="",
    )


def _db(tools):
    db = MagicMock()
    db.query.return_value.order_by.return_value.all.return_value = tools
    return db


def _desc(danger):
    return SimpleNamespace(danger_level=danger)


class TestMcpCatalog:
    def test_five_buckets_and_identity(self):
        """五类各归其位，且 可用 + 排除 == 总数。"""
        tools = [
            _tool("ok", tid=1),                            # 对外可用
            _tool("fw", tool_type="framework", tid=2),     # 框架内置
            _tool("off", enabled=False, tid=3),            # 已停用
            _tool("draft", status="draft", tid=4),         # 非 active
            _tool("hidden", exposed=False, tid=5),         # 未开启暴露
            _tool("danger", tid=6),                        # 高危
        ]
        descs = {"ok": _desc("low"), "danger": _desc("high")}
        with patch.object(mc, "_build_descriptors", return_value=descs):
            c = mc.mcp_tool_catalog(_db(tools), None)

        assert c["total"] == 6
        assert c["available_count"] == 1
        assert c["excluded_count"] == 5
        assert c["available_count"] + c["excluded_count"] == c["total"]
        assert c["consistent"] is True
        assert c["reason_counts"] == {
            "framework": 1, "not_exposed": 1, "disabled": 2, "high_risk": 1,
        }

    def test_critical_is_high_risk(self):
        """critical 与 high 同等对待（都不对外）。"""
        tools = [_tool("crit", tid=1)]
        with patch.object(mc, "_build_descriptors", return_value={"crit": _desc("critical")}):
            c = mc.mcp_tool_catalog(_db(tools), None)
        assert c["available_count"] == 0
        assert c["reason_counts"] == {"high_risk": 1}

    def test_unregistered_when_builder_returns_nothing(self):
        """注册表给不出描述符 → 归入「未能注册」，不混进可用。"""
        tools = [_tool("broken", tid=1)]
        with patch.object(mc, "_build_descriptors", side_effect=[{}, {}]):
            c = mc.mcp_tool_catalog(_db(tools), None)
        assert c["available_count"] == 0
        assert c["reason_counts"] == {"unregistered": 1}
        assert c["available_count"] + c["excluded_count"] == c["total"]

    def test_no_permission_when_user_filtered_out(self):
        """带调用主体时，注册表里没有的工具归入「无权限」（区别于系统视角）。"""
        tools = [_tool("secret", tid=1)]
        user = SimpleNamespace(id=7, username="u")
        # 第一次（带 user）不给描述符 → 第二次（不带 user）给 → 判定为无权限
        with patch.object(mc, "_build_descriptors", side_effect=[{}, {"secret": _desc("low")}]):
            c = mc.mcp_tool_catalog(_db(tools), user)
        assert c["available_count"] == 0
        assert c["reason_counts"] == {"no_permission": 1}

    def test_every_excluded_has_reason_label(self):
        """排除项必须带中文原因说明，前端直接展示。"""
        tools = [
            _tool("fw", tool_type="framework", tid=1),
            _tool("hidden", exposed=False, tid=2),
            _tool("off", enabled=False, tid=3),
            _tool("danger", tid=4),
        ]
        with patch.object(mc, "_build_descriptors", return_value={"danger": _desc("high")}):
            c = mc.mcp_tool_catalog(_db(tools), None)
        assert len(c["excluded"]) == 4
        for item in c["excluded"]:
            assert item["reason"] in mc.REASON_LABELS
            assert item["reason_label"] == mc.REASON_LABELS[item["reason"]]
            assert item["reason_label"]

    def test_empty_db(self):
        with patch.object(mc, "_build_descriptors", return_value={}):
            c = mc.mcp_tool_catalog(_db([]), None)
        assert c["total"] == 0 and c["available_count"] == 0 and c["consistent"] is True
