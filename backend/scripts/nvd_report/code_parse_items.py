"""NVD 聚合：解析 NVD API 2.0 响应，取 CVSS≥7.0 的漏洞（英文描述截断 300 字，按 published 倒序最多 25 条）。"""


def main(body) -> dict:
    try:
        if isinstance(body, str):
            body = json.loads(body)
        vulns = []
        if isinstance(body, dict):
            vulns = body.get("vulnerabilities") or []

        items = []
        for it in vulns:
            if not isinstance(it, dict):
                continue
            cve = it.get("cve")
            if not isinstance(cve, dict):
                continue
            cid = str(cve.get("id") or "").strip()
            if not cid:
                continue

            # 英文描述，截断 300 字
            desc = ""
            for d in cve.get("descriptions") or []:
                if isinstance(d, dict) and d.get("lang") == "en":
                    desc = str(d.get("value") or "")
                    break
            if len(desc) > 300:
                desc = desc[:300] + "…"

            published = str(cve.get("published") or "")

            # CVSS 分数 + severity：V4.0 → V3.1 → V3.0 → V2.0 顺序取第一个有 baseScore 的
            score = None
            severity = ""
            metrics = cve.get("metrics")
            if isinstance(metrics, dict):
                for mk in ("cvssMetricV40", "cvssMetricV31", "cvssMetricV30", "cvssMetricV2"):
                    for m in metrics.get(mk) or []:
                        cd = m.get("cvssData") if isinstance(m, dict) else None
                        if not isinstance(cd, dict):
                            continue
                        bs = cd.get("baseScore")
                        if bs is None:
                            continue
                        score = bs
                        severity = str(cd.get("baseSeverity") or "")
                        break
                    if score is not None:
                        break

            if score is None:
                continue
            try:
                if float(score) < 7.0:
                    continue
            except (TypeError, ValueError):
                continue

            items.append({
                "url": "https://nvd.nist.gov/vuln/detail/" + cid,
                "title": cid,
                "summary": desc,
                "cves": cid,
                "cvss": str(score),
                "severity": severity,
                "published": published,
            })

        items.sort(key=lambda x: str(x.get("published") or ""), reverse=True)
        items = items[:25]
        message = "解析到 %d 条 CVSS≥7.0 高危漏洞" % len(items) if items else "本窗口无 CVSS≥7.0 的漏洞"
        return {"items": items, "count": len(items), "message": message}
    except Exception as e:  # noqa: BLE001
        return {"items": [], "count": 0, "message": "错误: %s" % e}
