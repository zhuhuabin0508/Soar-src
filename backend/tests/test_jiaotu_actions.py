"""椒图动作定义与执行器认证测试（不访问真实设备）。"""
import json
import re

import pytest

from app.core.jiaotu_actions import JIAOTU_ACTIONS
from app.devices import action_executor
from app.models.device import Device, DeviceAction


def test_jiaotu_action_specs():
    assert len(JIAOTU_ACTIONS) == 7
    sync_specs = [spec for spec in JIAOTU_ACTIONS if spec["action_type"] == "sync_asset"]
    assert len(sync_specs) == 1
    paths = [spec["api_path"] for spec in JIAOTU_ACTIONS]
    assert len(set(paths)) == 7
    for spec in JIAOTU_ACTIONS:
        assert spec["category"] == "query"
        assert spec["risk_level"] == "readonly"
        json.loads(spec["params_schema"])
        json.loads(spec["headers"])
        if spec["action_type"] == "sync_asset":
            assert spec["auth_type"] == "inherit"
            assert spec["api_path"] == ""
            continue
        assert spec["auth_type"] == "jiaotu"
        rendered = re.sub(r"\{\{\w+\}\}", "1", spec["body_template"])
        json.loads(rendered)


class FakeResponse:
    status_code = 200
    text = ""

    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


class FakeClient:
    captured = {}
    response_body = {"code": "1", "data": {}}

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def request(self, **kwargs):
        FakeClient.captured.clear()
        FakeClient.captured.update(kwargs)
        return FakeResponse(FakeClient.response_body)


def _device():
    device = Device()
    device.id = 14
    device.name = "jiaotu-test"
    device.api_url = "https://10.132.0.1:443"
    device.auth_type = "jiaotu"
    device.api_key = "cipher"
    device.username = ""
    device.password = ""
    device.timeout = 5
    device.verify_tls = False
    device.max_retries = 0
    return device


def _action(auth_type):
    return DeviceAction(
        device_id=14,
        name="椒图-服务器列表",
        action_type="custom",
        http_method="POST",
        api_path="/api/assetSrv/zcMachineController/listMachineBaseInfos",
        params_schema="[]",
        headers="{}",
        body_template='{"currentPage":1,"maxResults":1}',
        auth_type=auth_type,
        enabled=True,
        category="query",
        risk_level="readonly",
    )


@pytest.mark.parametrize("auth_type", ["inherit", "jiaotu"])
def test_execute_jiaotu_action_injects_signed_token(monkeypatch, auth_type):
    monkeypatch.setattr(action_executor, "decrypt_device_secret", lambda _: "raw-token")
    monkeypatch.setattr(action_executor.httpx, "Client", FakeClient)
    FakeClient.response_body = {"code": "1", "data": {"total": 1}}

    result = action_executor.execute_device_action(
        _device(), _action(auth_type), {}, db=None, skip_log=True
    )

    assert result["success"] is True
    assert result["response_body"] == {"code": "1", "data": {"total": 1}}
    body = FakeClient.captured["json"]
    assert body["currentPage"] == 1
    assert len(body["token"]) == 77


def test_execute_jiaotu_action_business_error(monkeypatch):
    monkeypatch.setattr(action_executor, "decrypt_device_secret", lambda _: "raw-token")
    monkeypatch.setattr(action_executor.httpx, "Client", FakeClient)
    FakeClient.response_body = {"code": "10", "msg": "身份认证非法"}

    result = action_executor.execute_device_action(
        _device(), _action("jiaotu"), {}, db=None, skip_log=True
    )

    assert result["success"] is False
    assert "椒图业务错误" in result["error"]
    assert "身份认证非法" in result["error"]


def test_execute_jiaotu_sync_action(monkeypatch):
    import app.tasks.jiaotu_asset_tasks as tasks

    calls = {}

    class FakeTask:
        id = "task-1"

    class FakeDelay:
        def __init__(self, key):
            self.key = key

        def delay(self, *args, **kwargs):
            calls[self.key] = args
            return FakeTask()

    monkeypatch.setattr(tasks, "sync_jiaotu_assets_chunked", FakeDelay("full"))
    monkeypatch.setattr(tasks, "sync_jiaotu_assets", FakeDelay("test"))

    action = DeviceAction(
        device_id=14,
        name="椒图-同步资产",
        action_type="sync_asset",
        http_method="POST",
        api_path="",
        params_schema="[]",
        headers="{}",
        body_template="",
        auth_type="inherit",
        enabled=True,
        category="query",
        risk_level="readonly",
    )

    full = action_executor.execute_device_action(
        _device(), action, {}, db=None, skip_log=True, source="workflow", user_id=7
    )
    assert full["success"] is True
    assert full["response_body"]["mode"] == "full"
    assert calls["full"] == ([14], 7, "full")

    test = action_executor.execute_device_action(
        _device(), action, {}, db=None, skip_log=True, source="manual_test", user_id=7
    )
    assert test["success"] is True
    assert test["response_body"]["mode"] == "test"
    assert calls["test"] == ([14], 7, "full", 1)
