#!/usr/bin/env python3
"""椒图云锁 / NGSOC Token 处理脚本。

规则：
1. 原始 token + "&" + 毫秒时间戳；
2. 对拼接结果做 SHA-256；
3. 把毫秒时间戳追加到 SHA-256 结果后面。

用法：
    python scripts/jiaotu_token.py
    python scripts/jiaotu_token.py <原始token>
    python scripts/jiaotu_token.py <原始token> --timestamp 1680236396000
    python scripts/jiaotu_token.py <原始token> --test

只依赖 Python 标准库；`--test` 会调用一次椒图主机列表接口验证 token。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import ssl
import sys
import time
import urllib.error
import urllib.request

_PROCESSED_RE = re.compile(r"^[0-9a-fA-F]{64}\d{13}$")


def build_token(raw_token: str, timestamp_ms: int | None = None) -> tuple[str, int, str]:
    """返回 (最终 token, 毫秒时间戳, sha256 中间值)。"""
    token = (raw_token or "").strip()
    if not token:
        raise ValueError("原始 token 不能为空")
    if _PROCESSED_RE.match(token):
        raise ValueError(
            "输入值看起来已经是 77 位处理后的 token；"
            "请填写原始 NGSOC token（通常为 32 位）"
        )

    ts = int(timestamp_ms if timestamp_ms is not None else time.time() * 1000)
    to_sign = f"{token}&{ts}"
    digest = hashlib.sha256(to_sign.encode("utf-8")).hexdigest()
    return f"{digest}{ts}", ts, digest


def _post_json(url: str, payload: dict, timeout: float = 15) -> tuple[int, str]:
    """POST JSON，内部管理系统默认跳过 TLS 证书校验。"""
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
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return resp.status, resp.read().decode("utf-8", "replace")


def verify_token(token: str, base_url: str, timeout: float = 15) -> int:
    """调用主机列表接口验证 token，返回进程退出码。"""
    url = base_url.rstrip("/") + "/api/assetSrv/zcMachineController/listMachineBaseInfos"
    payload = {"token": token, "currentPage": 1, "maxResults": 10}
    print(f"管理中心   : {base_url}")
    print(f"验证地址   : {url}")
    print(f"请求方法   : POST")
    print(f"超时时间   : {timeout} 秒")
    try:
        status, text = _post_json(url, payload, timeout=timeout)
    except urllib.error.HTTPError as exc:
        print(f"验证失败：HTTP {exc.code}，地址 {url}")
        print(exc.read().decode("utf-8", "replace")[:500])
        return 3
    except Exception as exc:  # noqa: BLE001
        print(f"验证失败：{type(exc).__name__}: {exc}")
        print(f"访问地址   : {url}")
        print("请检查地址、网络、TLS 或防火墙是否可达。")
        return 3

    print(f"HTTP       : {status}")
    try:
        body = json.loads(text)
    except json.JSONDecodeError:
        print("返回非 JSON:", text[:500])
        return 3

    code = str(body.get("code") or "")
    msg = body.get("msg") or body.get("message") or ""
    print(f"code       : {code}")
    print(f"msg        : {msg}")
    if code == "1":
        data = body.get("data") or {}
        rows = data.get("list") or []
        print(f"验证结果   : 成功，主机总数 {data.get('total', 0)}")
        if rows:
            first = rows[0]
            print(
                "首台主机   : "
                f"{first.get('machineName', '')} / {first.get('intranetIp', '')}"
            )
        return 0
    if code == "10":
        print("验证结果   : 身份认证非法，token 不是该管理中心的有效授权")
        print(f"排查建议   : 确认授权码属于 {base_url}，且产品联动已启用、来源 IP 在授权范围内")
    else:
        print("验证结果   : 失败，请根据 code/msg 排查")
    return 4


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="椒图 NGSOC Token 处理脚本")
    parser.add_argument("token", nargs="?", help="原始 NGSOC token；不传则交互输入")
    parser.add_argument(
        "--timestamp",
        type=int,
        default=None,
        help="指定毫秒时间戳（默认当前时间，仅用于复现/验证）",
    )
    parser.add_argument(
        "--raw",
        action="store_true",
        help="不处理，直接把输入值作为 token 发送（用于对比验证）",
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help="生成 token 后调用一次椒图主机列表接口验证",
    )
    parser.add_argument(
        "--url",
        default="https://10.132.0.1:443",
        help="椒图管理中心地址（默认 https://10.132.0.1:443）",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=15,
        help="接口超时秒数（默认 15）",
    )
    args = parser.parse_args()

    raw = args.token if args.token else input("请输入原始 NGSOC token: ").strip()
    if args.raw:
        final_token, ts, digest = raw.strip(), 0, ""
        print("模式       : raw（不处理，直接发送）")
    else:
        try:
            final_token, ts, digest = build_token(raw, args.timestamp)
        except ValueError as exc:
            print(f"错误：{exc}")
            return 2

    masked = raw if len(raw) <= 12 else f"{raw[:6]}...{raw[-4:]}"
    print("原始 token :", masked)
    if not args.raw:
        print("毫秒时间戳 :", ts)
        print("sha256     :", digest)
        print("处理后token:", final_token)
    print("长度       :", len(final_token))
    if args.test:
        print("-" * 40)
        return verify_token(final_token, args.url, timeout=args.timeout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
