"""内网资产测绘（Foeye3）只读动作包：为 auth_type=foeye3 的设备补齐可执行动作。

动作全部为查询类（category=query / risk_level=readonly），
执行器在 auth_type=foeye3 时自动注入 ``Api-Token`` 请求头。
"""
from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy.orm import Session

from app.models.device import Device, DeviceAction

logger = logging.getLogger(__name__)


def _params(items: list[dict[str, Any]]) -> str:
    return json.dumps(items, ensure_ascii=False)


_PAGE_PARAMS = [
    {"name": "number", "label": "页码", "type": "integer", "required": False, "default": 1},
    {"name": "size", "label": "每页条数", "type": "integer", "required": False, "default": 20},
]

FOEYE3_ACTIONS: list[dict[str, Any]] = [
    {
        "name": "测绘-系统信息",
        "action_type": "custom",
        "http_method": "GET",
        "api_path": "/v3/systems/info",
        "params_schema": "[]",
        "headers": "{}",
        "body_template": "",
        "auth_type": "inherit",
        "description": "查询测绘平台厂商/版本信息；可用于校验 Api-Token 与网络连通性。",
        "category": "query",
        "risk_level": "readonly",
        "version": 1,
        "example_payload": "{}",
    },
    {
        "name": "测绘-资产概览",
        "action_type": "custom",
        "http_method": "GET",
        "api_path": "/v3/assets/overview",
        "params_schema": "[]",
        "headers": "{}",
        "body_template": "",
        "auth_type": "inherit",
        "description": "查询业务系统、网站、IP 等资产总量统计。",
        "category": "query",
        "risk_level": "readonly",
        "version": 1,
        "example_payload": "{}",
    },
    {
        "name": "测绘-IP资产列表",
        "action_type": "custom",
        "http_method": "GET",
        "api_path": "/v3/assets?number={number}&size={size}",
        "params_schema": _params(_PAGE_PARAMS),
        "headers": "{}",
        "body_template": "",
        "auth_type": "inherit",
        "description": "分页查询测绘 IP 资产，响应 data.data.info 为列表、data.total 为总数。",
        "category": "query",
        "risk_level": "readonly",
        "version": 1,
        "example_payload": '{"number": 1, "size": 20}',
    },
    {
        "name": "测绘-端口服务列表",
        "action_type": "custom",
        "http_method": "GET",
        "api_path": "/v3/asset_search?number={number}&size={size}",
        "params_schema": _params(_PAGE_PARAMS),
        "headers": "{}",
        "body_template": "",
        "auth_type": "inherit",
        "description": "分页查询测绘端口服务，响应 data.data.list 为列表、data.total 为总数。",
        "category": "query",
        "risk_level": "readonly",
        "version": 1,
        "example_payload": '{"number": 1, "size": 20}',
    },
    {
        "name": "测绘-IP资产详情",
        "action_type": "custom",
        "http_method": "GET",
        "api_path": "/v3/assets/details?id={ip}",
        "params_schema": _params([
            {"name": "ip", "label": "资产 IP", "type": "ip", "required": True},
        ]),
        "headers": "{}",
        "body_template": "",
        "auth_type": "inherit",
        "description": "按 IP 查询测绘资产详情（系统、端口、Web 等）。",
        "category": "query",
        "risk_level": "readonly",
        "version": 1,
        "example_payload": '{"ip": "203.175.139.49"}',
    },
]


def ensure_foeye3_actions(db: Session, device_ids: list[int] | None = None) -> int:
    """幂等为测绘设备补齐只读动作，按 api_path + action_type 判重，不覆盖已有动作。"""
    query = db.query(Device).filter(Device.auth_type == "foeye3")
    if device_ids:
        query = query.filter(Device.id.in_(device_ids))
    devices = query.order_by(Device.id).all()
    if not devices:
        return 0

    added = 0
    for device in devices:
        existing = {
            (row[0] or "", row[1] or "")
            for row in db.query(DeviceAction.api_path, DeviceAction.action_type)
            .filter(DeviceAction.device_id == device.id)
            .all()
        }
        for spec in FOEYE3_ACTIONS:
            key = (spec["api_path"], spec["action_type"])
            if key in existing:
                continue
            db.add(
                DeviceAction(
                    device_id=device.id,
                    name=spec["name"],
                    action_type=spec["action_type"],
                    http_method=spec["http_method"],
                    api_path=spec["api_path"],
                    params_schema=spec["params_schema"],
                    headers=spec["headers"],
                    body_template=spec["body_template"],
                    auth_type=spec["auth_type"],
                    enabled=True,
                    description=spec["description"],
                    category=spec["category"],
                    risk_level=spec["risk_level"],
                    version=spec["version"],
                    example_payload=spec.get("example_payload"),
                    example_response=spec.get("example_response"),
                )
            )
            existing.add(key)
            added += 1
    if added:
        db.commit()
        logger.info("测绘只读动作已补齐 %s 条（设备 %s 台）", added, len(devices))
    return added
