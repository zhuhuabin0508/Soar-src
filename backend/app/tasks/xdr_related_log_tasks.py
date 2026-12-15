"""XDR 告警关联日志主动拉取任务。

XDR syslog 推送只包含 ``logIds``，日志正文与 IP 归属地需要联动 XDR OpenAPI
``/api/xdr/v1/alerts/getAlertInfo`` 获取。本任务周期扫描近期新入库的 XDR 告警，
批量拉取告警详情（含 request/response/packetData 等日志证据）并按 logId
写入 ``alert_related_logs``；同时把 XDR 返回的 ``srcIpInfos`` / ``dstIpInfos``
回填到告警的归属地字段，供列表按「IP + 归属地 + 数量」展示。

由 Celery beat 每 2 分钟触发（见 ``celery_app.py`` 的
``enrich-xdr-alert-context``）。

GPT 分析前置步骤：告警入库后由分析任务先触发单条获取动作
``fetch_alert_related_log``，日志落库后立即回调启动分析；未返回时在
等待阈值内延迟重试，阈值到点由分析任务的超时兜底逻辑启动分析。
"""
import json
import logging
import time

import httpx
from sqlalchemy import text as sa_text
from sqlalchemy.exc import IntegrityError

from app.core.celery_app import celery_app
from app.core.ip_region import UNKNOWN_REGION, resolve_ban_region
from app.database import SessionLocal
from app.devices.action_executor import _sangfor_xdr_sign
from app.models.alert_event import AlertEvent
from app.models.alert_related_log import AlertRelatedLog
from app.tasks.xdr_taxonomy_tasks import _StubAction, _xdr_device

logger = logging.getLogger(__name__)

BATCH_SIZE = 100
MAX_ALERTS = 300
# 仅处理近期告警：更早的历史告警不主动回拉，避免每轮重复请求
LOOKBACK_HOURS = 4
# getAlertInfo 要求时间范围，按最近 7 天兜底（uuIds 已精确定位）
DETAIL_WINDOW_DAYS = 7
LOG_TYPE_DETAIL = "xdr_alert_detail"
XDR_DEVICE_TYPE = "sangfor_xdr"
# 单条获取动作未取到日志时的延迟重试：XDR 详情偶有索引延迟，入库后立即查询可能为空。
# 20s × 5 次均落在默认等待阈值（120s）内
FETCH_RETRY_SECONDS = 20
FETCH_MAX_ATTEMPTS = 5


def query_detail_logs(db, alert_id: int, limit: int | None = None) -> list[AlertRelatedLog]:
    """告警已落库的 XDR 详情日志（最新在前）。"""
    query = (
        db.query(AlertRelatedLog)
        .filter(
            AlertRelatedLog.alert_id == alert_id,
            AlertRelatedLog.log_type == LOG_TYPE_DETAIL,
        )
        .order_by(AlertRelatedLog.id.desc())
    )
    if limit is not None:
        query = query.limit(limit)
    return query.all()


def _first_ip(raw) -> str:
    """src_ip/dst_ip 可能是 JSON 数组字符串或普通字符串，取首个 IP。"""
    value = raw
    if isinstance(value, str) and value.strip().startswith("["):
        try:
            value = json.loads(value)
        except ValueError:
            value = raw
    if isinstance(value, list):
        for item in value:
            text = str(item or "").strip()
            if text:
                return text
        return ""
    return str(value or "").strip()


def _geo_parts(infos) -> tuple[str, str]:
    """从 XDR srcIpInfos/dstIpInfos 提取（国家, 省/州）。"""
    if isinstance(infos, list) and infos and isinstance(infos[0], dict):
        first = infos[0]
        return str(first.get("countryName") or "").strip(), str(first.get("provinceName") or "").strip()
    return "", ""


def _join_geo(country: str, province: str) -> str:
    return " ".join(part for part in (country, province) if part)


def _fetch_details(device, uuids: list[str]) -> dict | None:
    """批量拉取告警详情；接口异常返回 None（下轮重试）。"""
    url = device.api_url.rstrip("/") + "/api/xdr/v1/alerts/getAlertInfo"
    now = int(time.time())
    body = {
        "uuIds": uuids,
        "startTime": now - DETAIL_WINDOW_DAYS * 86400,
        "endTime": now + 60,
    }
    try:
        headers, req_body, final_url = _sangfor_xdr_sign(
            device, _StubAction(), "POST", url, {}, {}, body
        )
        with httpx.Client(
            timeout=30,
            verify=bool(getattr(device, "verify_tls", False)),
            trust_env=False,
        ) as client:
            resp = client.post(final_url, headers=headers, data=req_body)
        if resp.status_code != 200 or not resp.content:
            logger.warning("XDR 告警详情查询失败: HTTP %s", resp.status_code)
            return None
        payload = resp.json()
        if payload.get("code") != "Success":
            logger.warning("XDR 告警详情查询失败: %s", payload.get("message"))
            return None
        return {item.get("uuId"): item for item in (payload.get("data") or []) if item.get("uuId")}
    except Exception as exc:  # 网络/签名异常不应阻塞周期任务
        logger.warning("XDR 告警详情查询异常: %s", exc)
        return None


def _persist_detail(db, alert_id: int, uuid: str, item: dict, src_ip_raw, dst_ip_raw) -> tuple[int, int]:
    """保存单条 XDR 告警详情并回填归属地。

    Returns:
        (写入日志数, 归属地更新数)，均为 0/1。
    """
    # ===== 回填归属地 =====
    src_country, src_province = _geo_parts(item.get("srcIpInfos"))
    dst_country, dst_province = _geo_parts(item.get("dstIpInfos"))
    src_region = _join_geo(src_country, src_province)
    dst_region = _join_geo(dst_country, dst_province)
    src_ip = _first_ip(src_ip_raw)
    dst_ip = _first_ip(dst_ip_raw)
    if not src_region and src_ip:
        local = resolve_ban_region(db, src_ip)
        src_region = "" if local == UNKNOWN_REGION else local
    if not dst_region and dst_ip:
        local = resolve_ban_region(db, dst_ip)
        dst_region = "" if local == UNKNOWN_REGION else local
    geo_updated = 0
    if src_region or dst_region:
        db.execute(
            sa_text("""
                UPDATE alert_events
                SET src_country = COALESCE(NULLIF(:src_country, ''), src_country),
                    src_province = COALESCE(NULLIF(:src_province, ''), src_province),
                    src_region_name = COALESCE(NULLIF(:src_region, ''), src_region_name),
                    dst_region_name = COALESCE(NULLIF(:dst_region, ''), dst_region_name)
                WHERE id = :id
            """),
            {
                "src_country": src_country,
                "src_province": src_province,
                "src_region": src_region,
                "dst_region": dst_region,
                "id": alert_id,
            },
        )
        geo_updated = 1

    # ===== 落库关联日志 =====
    # 一条告警只存一条详情，避免同一份 payload 按多个 logId 重复放大存储
    log_ids = []
    for field in ("logIds", "traceBackId"):
        for value in (item.get(field) or []):
            log_id = str(value or "").strip()
            if log_id and log_id not in log_ids:
                log_ids.append(log_id)
    db.add(AlertRelatedLog(
        alert_id=alert_id,
        alert_uuid=uuid,
        log_id=",".join(log_ids)[:255],
        log_type=LOG_TYPE_DETAIL,
        payload=json.dumps(item, ensure_ascii=False),
    ))
    return 1, geo_updated


@celery_app.task(name="enrich_xdr_alert_context")
def enrich_xdr_alert_context() -> dict:
    """为新入库 XDR 告警拉取关联日志并回填 IP 归属地。"""
    db = SessionLocal()
    try:
        rows = db.execute(
            sa_text("""
                SELECT a.id, a.uuid, a.src_ip, a.dst_ip
                FROM alert_events a
                WHERE a.device_type = 'sangfor_xdr'
                  AND a.created_at > now() - make_interval(hours => :hours)
                  AND NOT EXISTS (
                      SELECT 1 FROM alert_related_logs l WHERE l.alert_id = a.id
                  )
                ORDER BY a.id DESC
                LIMIT :limit
            """),
            {"hours": LOOKBACK_HOURS, "limit": MAX_ALERTS},
        ).fetchall()
        if not rows:
            return {"pending": 0, "logs": 0, "geo": 0}

        device = _xdr_device(db)
        if not device:
            logger.warning("未找到在线的深信服 XDR 设备，跳过关联日志拉取")
            return {"pending": len(rows), "logs": 0, "geo": 0}

        row_by_uuid = {row[1]: row for row in rows if row[1]}
        uuids = list(row_by_uuid)
        details: dict[str, dict] = {}
        # 请求失败的批次：不写缺失占位记录，留到下一轮重试
        failed_uuids: set[str] = set()
        for i in range(0, len(uuids), BATCH_SIZE):
            batch = uuids[i:i + BATCH_SIZE]
            fetched = _fetch_details(device, batch)
            if fetched is None:
                failed_uuids.update(batch)
                continue
            details.update(fetched)

        logs_added = 0
        geo_updated = 0
        for uuid, (alert_id, _uuid, src_ip_raw, dst_ip_raw) in row_by_uuid.items():
            if uuid in failed_uuids:
                continue
            item = details.get(uuid)
            try:
                with db.begin_nested():
                    if not item:
                        # 接口调用成功但未返回该告警：落一条占位记录，避免每轮重复拉取
                        db.add(AlertRelatedLog(
                            alert_id=alert_id,
                            alert_uuid=uuid,
                            log_id="",
                            log_type="xdr_alert_detail_missing",
                            payload="{}",
                        ))
                        continue

                    added, geo = _persist_detail(db, alert_id, uuid, item, src_ip_raw, dst_ip_raw)
                    logs_added += added
                    geo_updated += geo
            except IntegrityError:
                # 同一条详情已被单条获取任务抢先写入：只跳过该条，不影响本批其他告警
                logger.info("XDR 告警详情已由其他任务写入，跳过: alert=%s", alert_id)

        db.commit()
        logger.info(
            "XDR 关联日志拉取完成: 待处理 %s，日志 %s，归属地 %s",
            len(rows), logs_added, geo_updated,
        )
        return {"pending": len(rows), "logs": logs_added, "geo": geo_updated}
    except Exception:
        db.rollback()
        logger.exception("XDR 关联日志拉取任务失败")
        return {"pending": -1, "logs": 0, "geo": 0}
    finally:
        db.close()


def _fetch_single_detail(db, alert) -> str:
    """同步获取单条告警的 XDR 详情日志并落库。

    Returns:
        ``success``：详情已就绪（此前已落库或本次写入）；
        ``pending``：接口暂未返回该告警；
        ``unavailable``：非 XDR 告警或设备不可用，无法获取。
    """
    if query_detail_logs(db, alert.id):
        return "success"
    uuid = str(getattr(alert, "uuid", "") or "").strip()
    if not uuid or str(getattr(alert, "device_type", "") or "") != XDR_DEVICE_TYPE:
        return "unavailable"
    device = _xdr_device(db)
    if not device:
        logger.warning("未找到在线的深信服 XDR 设备，无法获取告警关联日志: alert=%s", alert.id)
        return "unavailable"
    item = (_fetch_details(device, [uuid]) or {}).get(uuid)
    if not item:
        return "pending"
    _persist_detail(db, alert.id, uuid, item, alert.src_ip, alert.dst_ip)
    db.commit()
    return "success"


def ensure_alert_related_log(db, alert) -> list[AlertRelatedLog]:
    """返回告警的 XDR 详情日志；缺失时同步拉取单条详情。

    供分析任务在关联日志等待阈值到点后做最后一次获取，非 XDR 告警或设备
    不可用时返回空列表，不阻断分析。异常只记日志并回滚本次拉取。
    """
    try:
        _fetch_single_detail(db, alert)
        return query_detail_logs(db, alert.id)
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("告警关联日志同步失败（分析继续）: alert=%s", getattr(alert, "id", None))
        return []


@celery_app.task(bind=True, name="fetch_alert_related_log")
def fetch_alert_related_log(
    self, alert_id: int, trigger_source: str = "alert_ingested",
    requested_at: str = "", attempt: int = 1,
) -> dict:
    """单条告警的关联日志获取动作（GPT 分析的前置步骤）。

    - 日志就绪（已有详情或本次拉取成功）：立即触发 GPT 分析，不必等到等待阈值；
    - 接口暂未返回：不触发分析，在等待阈值内延迟重试，阈值到点后由分析任务的
      超时兜底逻辑启动分析；
    - 非 XDR 告警 / 设备不可用：不处理，同样交由超时兜底。
    """
    alert_id = int(alert_id or 0)
    db = SessionLocal()
    try:
        alert = db.query(AlertEvent).filter(AlertEvent.id == alert_id).first()
        if alert is None:
            return {"status": "not_found", "alert_id": alert_id}
        try:
            fetch_status = _fetch_single_detail(db, alert)
        except IntegrityError:
            # 周期拉取任务已抢先写入同一条详情，日志同样就绪
            db.rollback()
            fetch_status = "success"

        if fetch_status == "success":
            from app.tasks.alert_analysis_tasks import analyze_alert_comprehensive

            analyze_alert_comprehensive.delay(
                alert_id, trigger_source=trigger_source,
                logs_ready=True, requested_at=requested_at,
            )
        elif fetch_status == "pending" and attempt < FETCH_MAX_ATTEMPTS:
            fetch_alert_related_log.apply_async(
                kwargs={
                    "alert_id": alert_id,
                    "trigger_source": trigger_source,
                    "requested_at": requested_at,
                    "attempt": attempt + 1,
                },
                countdown=FETCH_RETRY_SECONDS,
            )
        return {"status": fetch_status, "alert_id": alert_id}
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("告警关联日志获取动作失败: alert=%s", alert_id)
        return {"status": "failed", "alert_id": alert_id}
    finally:
        db.close()
