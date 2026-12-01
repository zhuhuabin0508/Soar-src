#!/usr/bin/env python3
"""椒图云锁只读接口连通性测试。

只调用查询类接口，不做任何新增/修改/删除/处置操作：
1. 获取服务器基础信息列表
2. 根据 IP 获取服务器 UUID
3. 获取服务器资产详细信息
4. 获取漏洞信息列表（默认最近 7 天）
5. 获取弱口令扫描项列表
6. 查询 OneCall 任务结果（随机 taskUuid，仅验证接口可达）

用法：
    python scripts/jiaotu_api_smoke.py <原始授权码>
    python scripts/jiaotu_api_smoke.py <原始授权码> --host-ip 10.76.250.161
    python scripts/jiaotu_api_smoke.py <原始授权码> --url https://10.132.0.1:443
"""
from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from jiaotu_token import build_token  # noqa: E402


def post_json(url: str, payload: dict, timeout: float) -> tuple[int, dict | list | str, int]:
    """POST JSON，返回 (HTTP 状态, 解析后的 body, 耗时 ms)。"""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    started = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        raw = resp.read().decode("utf-8", "replace")
        elapsed = int((time.perf_counter() - started) * 1000)
        try:
            parsed: dict | list | str = json.loads(raw)
        except json.JSONDecodeError:
            parsed = raw[:500]
        return resp.status, parsed, elapsed


def _summarize(data) -> str:
    """把返回 data 压缩成一行摘要，避免打印超大 JSON。"""
    if isinstance(data, list):
        first = data[0] if data else None
        if isinstance(first, dict):
            keys = ("vulnerName", "cveCode", "cnDesc", "itemId", "machineName")
            picked = {k: first.get(k) for k in keys if first.get(k) is not None}
            return f"list={len(data)} 首条={json.dumps(picked, ensure_ascii=False)[:200]}"
        return f"list={len(data)}"
    if isinstance(data, dict):
        parts = []
        for key, value in data.items():
            if isinstance(value, list):
                parts.append(f"{key}=list[{len(value)}]")
            elif isinstance(value, (str, int, float, bool)) or value is None:
                text = str(value)
                parts.append(f"{key}={text[:60]}")
            else:
                parts.append(f"{key}=dict")
        return " ".join(parts)[:400]
    return str(data)[:200]


def call_one(
    name: str,
    path: str,
    payload: dict,
    base_url: str,
    timeout: float,
) -> bool:
    url = base_url.rstrip("/") + path
    print(f"\n[{name}]")
    print(f"  POST {url}")
    try:
        status, body, elapsed = post_json(url, payload, timeout)
    except urllib.error.HTTPError as exc:
        print(f"  HTTP {exc.code} | 耗时失败 | {exc.read().decode('utf-8', 'replace')[:300]}")
        return False
    except Exception as exc:  # noqa: BLE001
        print(f"  连接失败 | {type(exc).__name__}: {exc}")
        return False

    if not isinstance(body, dict):
        print(f"  HTTP {status} | {elapsed}ms | 非 JSON: {str(body)[:200]}")
        return False

    code = str(body.get("code") or "")
    msg = body.get("msg") or body.get("message") or ""
    print(f"  HTTP {status} | code={code or '-'} | msg={msg} | {elapsed}ms")
    if code == "1":
        data = body.get("data")
        if data is not None:
            print(f"  data: {_summarize(data)}")
        return True
    print(f"  业务返回: {json.dumps(body, ensure_ascii=False)[:300]}")
    return False


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="椒图云锁只读接口连通性测试")
    parser.add_argument("token", nargs="?", help="原始授权码；不传则交互输入")
    parser.add_argument("--url", default="https://10.132.0.1:443", help="椒图管理中心地址")
    parser.add_argument("--host-ip", default="10.76.250.161", help="用于详情查询的主机 IP")
    parser.add_argument("--days", type=int, default=7, help="漏洞查询最近天数（默认 7）")
    parser.add_argument("--timeout", type=float, default=30, help="单接口超时秒数")
    args = parser.parse_args()

    raw = args.token if args.token else input("请输入原始授权码: ").strip()
    try:
        token, ts, _ = build_token(raw)
    except ValueError as exc:
        print(f"错误：{exc}")
        return 2

    now_ms = int(time.time() * 1000)
    begin_ms = now_ms - max(args.days, 1) * 24 * 3600 * 1000
    random_task = uuid.uuid4().hex

    print("=" * 60)
    print(f"管理中心   : {args.url}")
    print(f"时间戳(ms) : {ts}")
    print(f"主机 IP    : {args.host_ip}")
    print(f"漏洞时间   : {begin_ms} ~ {now_ms}（最近 {args.days} 天）")
    print("=" * 60)

    cases = [
        (
            "1. 获取服务器基础信息列表",
            "/api/assetSrv/zcMachineController/listMachineBaseInfos",
            {"token": token, "currentPage": 1, "maxResults": 1},
        ),
        (
            "2. 根据 IP 获取服务器 UUID",
            "/api/assetSrv/zcMachineController/queryMachineUuidByIp",
            {"token": token, "hostIp": args.host_ip},
        ),
        (
            "3. 获取服务器资产详细信息",
            "/api/assetSrv/esZcController/zcForNGSOC",
            {"token": token, "hostIp": args.host_ip},
        ),
        (
            "4. 获取漏洞信息列表",
            "/api/scanSrv/loopholesInfoController/listAll",
            {"token": token, "createTimeBegin": begin_ms, "createTimeEnd": now_ms},
        ),
        (
            "5. 获取弱口令扫描项列表",
            "/api/scanSrv/weakPasswordController/listWeakPasswordItems",
            {"token": token},
        ),
        (
            "6. 查询 OneCall 任务结果（随机 taskUuid）",
            "/api/agentSettingSrv/protectManageController/oneCallTaskResult",
            {"token": token, "taskUuid": random_task},
        ),
    ]

    ok = 0
    for name, path, payload in cases:
        if call_one(name, path, payload, args.url, args.timeout):
            ok += 1

    print("\n" + "=" * 60)
    print(f"完成：{ok}/{len(cases)} 个只读接口返回 code=1")
    print("说明：第 6 项使用随机 taskUuid，返回业务错误只代表任务不存在，接口本身可达。")
    print("=" * 60)
    return 0 if ok >= 1 else 4


if __name__ == "__main__":
    raise SystemExit(main())
