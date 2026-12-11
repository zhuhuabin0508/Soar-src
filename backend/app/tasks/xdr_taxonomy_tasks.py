"""XDR 威胁分类字典补齐任务。

深信服 XDR 的 syslog 推送只包含数字分类编码（threatClass/threatType/
threatSubType），中文名称需要通过 XDR OpenAPI 按告警 uuid 查询。解析阶段
按 ``(alertRuleId, threatClass, threatType, threatSubType, name)`` 查字典翻译；
本任务周期性把仍未翻译的近期告警批量补齐，并把新组合增量写回字典文件，
解析进程按文件 mtime 自动重载。

由 Celery beat 每 2 分钟触发（见 ``celery_app.py`` 的
``enrich-xdr-threat-taxonomy``）。
"""
import json
import logging
import os
from pathlib import Path

import httpx
from sqlalchemy import text as sa_text

from app.core.celery_app import celery_app
from app.database import SessionLocal
from app.devices.action_executor import _sangfor_xdr_sign
from app.models.device import Device
from app.models.log_source_entry import LogSourceEntry
from app.models.parse_strategy import ParseStrategy

logger = logging.getLogger(__name__)

DICT_NAME = "xdr_alert_rule_taxonomy"
DICT_PATH = Path(__file__).resolve().parent.parent / "data" / f"{DICT_NAME}.json"
BATCH_SIZE = 200
MAX_ROWS = 400
# 仅补齐近期告警：API 查询不到的旧告警不必每轮重试；
# 保留 24h 窗口，避免 Worker 短暂停摆或任务延迟导致告警永久停留在数字编码
LOOKBACK_HOURS = 24
MAX_ROWS = 1000


class _StubAction:
    """_sangfor_xdr_sign 仅使用 id / params_schema，POST 请求不读 schema。"""

    id = 0
    params_schema = "[]"


def _s(value) -> str:
    return "" if value is None else str(value)


def _load_dict() -> dict:
    try:
        with DICT_PATH.open(encoding="utf-8") as f:
            table = json.load(f)
        return table if isinstance(table, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_dict(table: dict) -> None:
    """合并已有条目后原子写字典，避免解析进程读到半截 JSON 或丢失存量条目。"""
    try:
        with DICT_PATH.open(encoding="utf-8") as f:
            current = json.load(f)
        if isinstance(current, dict):
            current.update(table)
            table = current
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        logger.warning("分类字典读取失败，跳过写回: %s", exc)
        return

    tmp = DICT_PATH.with_suffix(".json.tmp")
    try:
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(table, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, DICT_PATH)
    except OSError as exc:
        # 写盘失败不影响本轮 DB 已提交的翻译结果，下轮有新告警时会重试
        logger.warning("分类字典写回失败（下轮重试）: %s", exc)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _xdr_device(db) -> Device | None:
    """优先取「XDR 解析模板所绑定的数据源」对应的在线设备。"""
    strategy_ids = [
        row[0]
        for row in db.query(ParseStrategy.id)
        .filter(ParseStrategy.device_type == "sangfor_xdr")
        .all()
    ]
    if strategy_ids:
        device_ids = [
            row[0]
            for row in db.query(LogSourceEntry.device_id)
            .filter(
                LogSourceEntry.strategy_id.in_(strategy_ids),
                LogSourceEntry.device_id.isnot(None),
            )
            .distinct()
            .all()
        ]
        if device_ids:
            device = (
                db.query(Device)
                .filter(Device.id.in_(device_ids), Device.enabled.is_(True))
                .order_by(Device.id.asc())
                .first()
            )
            if device and device.api_url:
                return device
    # 回退仅限 XDR 认证类型的设备，避免误选深信服 AF/AC 等其他产品
    return (
        db.query(Device)
        .filter(
            Device.auth_type == "sangfor_xdr",
            Device.api_url.isnot(None),
            Device.api_url != "",
            Device.enabled.is_(True),
        )
        .order_by(Device.id.asc())
        .first()
    )


def _fetch_desc(device: Device, uuids: list[str]) -> dict:
    """按 uuid 批量查询 XDR 告警分类描述。"""
    url = device.api_url.rstrip("/") + "/api/xdr/v1/alerts/list"
    result: dict[str, dict] = {}
    for i in range(0, len(uuids), BATCH_SIZE):
        batch = uuids[i:i + BATCH_SIZE]
        try:
            body = {"uuIds": batch, "page": 1, "pageSize": BATCH_SIZE}
            headers, req_body, final_url = _sangfor_xdr_sign(
                device, _StubAction(), "POST", url, {}, {}, body
            )
            with httpx.Client(
                timeout=20,
                verify=bool(getattr(device, "verify_tls", False)),
                trust_env=False,
            ) as client:
                resp = client.post(final_url, headers=headers, data=req_body)
            if resp.status_code != 200:
                logger.warning("XDR 分类查询失败: HTTP %s", resp.status_code)
                continue
            payload = resp.json()
            if payload.get("code") != "Success":
                logger.warning("XDR 分类查询失败: %s", payload.get("message"))
                continue
        except Exception as exc:  # 网络/签名异常不应阻塞周期任务
            logger.warning("XDR 分类查询异常: %s", exc)
            continue
        for item in ((payload.get("data") or {}).get("item") or []):
            result[item.get("uuId")] = {
                "class": item.get("threatClassDesc") or "",
                "type": item.get("threatTypeDesc") or "",
                "sub_type": item.get("threatSubTypeDesc") or "",
            }
    return result


@celery_app.task(name="enrich_xdr_threat_taxonomy")
def enrich_xdr_threat_taxonomy() -> dict:
    """补齐近期未翻译的 XDR 威胁分类字段，并增量更新字典。"""
    db = SessionLocal()
    try:
        rows = db.execute(
            sa_text("""
                SELECT id, uuid, raw_data
                FROM alert_events
                WHERE device_type = 'sangfor_xdr'
                  AND created_at > now() - make_interval(hours => :hours)
                  AND (
                    threat_class ~ '^[0-9]+$'
                    OR threat_type ~ '^[0-9]+$'
                    OR threat_sub_type ~ '^[0-9]+$'
                  )
                ORDER BY id DESC
                LIMIT :limit
            """),
            {"hours": LOOKBACK_HOURS, "limit": MAX_ROWS},
        ).fetchall()
        if not rows:
            return {"pending": 0, "updated": 0}

        device = _xdr_device(db)
        if not device:
            logger.warning("未找到在线的深信服 XDR 设备，跳过分类补齐")
            return {"pending": len(rows), "updated": 0}

        desc_by_uuid = _fetch_desc(device, [r[1] for r in rows])
        table = _load_dict()
        updated = 0

        for alert_id, uuid, raw_data in rows:
            entry = desc_by_uuid.get(uuid) or {}
            if not (entry.get("class") or entry.get("type") or entry.get("sub_type")):
                continue
            try:
                data = (json.loads(raw_data or "{}") or {}).get("data") or {}
            except ValueError:
                data = {}
            if isinstance(data, dict):
                key = "|".join(
                    _s(data.get(field))
                    for field in ("alertRuleId", "threatClass", "threatType", "threatSubType", "name")
                )
                table[key] = entry
            db.execute(
                sa_text("""
                    UPDATE alert_events
                    SET threat_class = COALESCE(NULLIF(:class, ''), threat_class),
                        threat_type = COALESCE(NULLIF(:type, ''), threat_type),
                        threat_sub_type = COALESCE(NULLIF(:sub_type, ''), threat_sub_type)
                    WHERE id = :id
                """),
                {
                    "class": entry.get("class") or "",
                    "type": entry.get("type") or "",
                    "sub_type": entry.get("sub_type") or "",
                    "id": alert_id,
                },
            )
            updated += 1

        db.commit()
        if updated:
            _save_dict(table)
        logger.info("XDR 分类补齐完成: 待处理 %s，更新 %s", len(rows), updated)
        return {"pending": len(rows), "updated": updated}
    except Exception:
        db.rollback()
        logger.exception("XDR 分类补齐任务失败")
        return {"pending": -1, "updated": 0}
    finally:
        db.close()
