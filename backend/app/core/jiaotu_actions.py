"""椒图云锁只读动作包：为 auth_type=jiaotu 的设备补齐可执行动作。

动作全部为查询类（category=query / risk_level=readonly），
执行器在 auth_type=jiaotu 时自动注入 NGSOC 动态签名 token。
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


JIAOTU_ACTIONS: list[dict[str, Any]] = [
    {
        "name": "椒图-同步资产",
        "action_type": "sync_asset",
        "http_method": "POST",
        "api_path": "",
        "params_schema": "[]",
        "headers": "{}",
        "body_template": "",
        "auth_type": "inherit",
        "description": "触发椒图主机清单与资产明细同步（Celery 任务）：设备动作测试仅同步 1 台，正式执行走全量分批续跑。",
        "category": "query",
        "risk_level": "readonly",
        "version": 1,
        "example_payload": "{}",
    },
    {
        "name": "椒图-服务器列表",
        "action_type": "custom",
        "http_method": "POST",
        "api_path": "/api/assetSrv/zcMachineController/listMachineBaseInfos",
        "params_schema": _params([
            {"name": "currentPage", "label": "页码", "type": "integer", "required": False, "default": 1},
            {"name": "maxResults", "label": "每页条数", "type": "integer", "required": False, "default": 20},
        ]),
        "headers": "{}",
        "body_template": '{"currentPage": {{currentPage}}, "maxResults": {{maxResults}}}',
        "auth_type": "jiaotu",
        "description": "分页查询椒图服务器基础信息，返回 total 与 list。",
        "category": "query",
        "risk_level": "readonly",
        "version": 1,
        "example_payload": '{"currentPage": 1, "maxResults": 20}',
    },
    {
        "name": "椒图-按IP查UUID",
        "action_type": "custom",
        "http_method": "POST",
        "api_path": "/api/assetSrv/zcMachineController/queryMachineUuidByIp",
        "params_schema": _params([
            {"name": "hostIp", "label": "主机 IP", "type": "ip", "required": True},
        ]),
        "headers": "{}",
        "body_template": '{"hostIp": "{{hostIp}}"}',
        "auth_type": "jiaotu",
        "description": "按主机 IP 查询椒图服务器 UUID（machineUuid）。",
        "category": "query",
        "risk_level": "readonly",
        "version": 1,
        "example_payload": '{"hostIp": "10.76.250.161"}',
    },
    {
        "name": "椒图-服务器资产详情",
        "action_type": "custom",
        "http_method": "POST",
        "api_path": "/api/assetSrv/esZcController/zcForNGSOC",
        "params_schema": _params([
            {"name": "hostIp", "label": "主机 IP", "type": "ip", "required": True},
        ]),
        "headers": "{}",
        "body_template": '{"hostIp": "{{hostIp}}"}',
        "auth_type": "jiaotu",
        "description": "按主机 IP 查询硬件、网卡、磁盘、进程、账号、软件、Web 等资产详情。",
        "category": "query",
        "risk_level": "readonly",
        "version": 1,
        "example_payload": '{"hostIp": "10.76.250.161"}',
    },
    {
        "name": "椒图-漏洞列表",
        "action_type": "custom",
        "http_method": "POST",
        "api_path": "/api/scanSrv/loopholesInfoController/listAll",
        "params_schema": _params([
            {"name": "createTimeBegin", "label": "开始时间(毫秒)", "type": "integer", "required": True},
            {"name": "createTimeEnd", "label": "结束时间(毫秒)", "type": "integer", "required": True},
        ]),
        "headers": "{}",
        "body_template": '{"createTimeBegin": {{createTimeBegin}}, "createTimeEnd": {{createTimeEnd}}}',
        "auth_type": "jiaotu",
        "description": "按创建时间范围查询椒图漏洞列表；时间参数为 13 位毫秒时间戳。",
        "category": "query",
        "risk_level": "readonly",
        "version": 1,
        "example_payload": '{"createTimeBegin": 1735689600000, "createTimeEnd": 1736294400000}',
    },
    {
        "name": "椒图-弱口令扫描项列表",
        "action_type": "custom",
        "http_method": "POST",
        "api_path": "/api/scanSrv/weakPasswordController/listWeakPasswordItems",
        "params_schema": _params([
            {"name": "currentPage", "label": "页码", "type": "integer", "required": False, "default": 1},
            {"name": "maxResults", "label": "每页条数", "type": "integer", "required": False, "default": 20},
        ]),
        "headers": "{}",
        "body_template": '{"currentPage": {{currentPage}}, "maxResults": {{maxResults}}}',
        "auth_type": "jiaotu",
        "description": "分页查询椒图弱口令扫描项列表。",
        "category": "query",
        "risk_level": "readonly",
        "version": 1,
        "example_payload": '{"currentPage": 1, "maxResults": 20}',
    },
    {
        "name": "椒图-OneCall任务结果",
        "action_type": "custom",
        "http_method": "POST",
        "api_path": "/api/agentSettingSrv/protectManageController/oneCallTaskResult",
        "params_schema": _params([
            {"name": "taskUuid", "label": "任务 UUID", "type": "string", "required": True},
        ]),
        "headers": "{}",
        "body_template": '{"taskUuid": "{{taskUuid}}"}',
        "auth_type": "jiaotu",
        "description": "查询 OneCall 任务结果；taskUuid 不存在时返回业务码 9210201。",
        "category": "query",
        "risk_level": "readonly",
        "version": 1,
        "example_payload": '{"taskUuid": "a1b2c3d4e5f6"}',
    },
]


def ensure_jiaotu_actions(db: Session, device_ids: list[int] | None = None) -> int:
    """幂等为椒图设备补齐只读动作，按 api_path 判重，不覆盖用户已有动作。"""
    query = db.query(Device).filter(Device.auth_type == "jiaotu")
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
        for spec in JIAOTU_ACTIONS:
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
        logger.info("椒图只读动作已补齐 %s 条（设备 %s 台）", added, len(devices))
    return added
