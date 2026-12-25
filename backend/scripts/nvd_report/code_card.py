"""NVD 聚合：把单条漏洞 item（JSON 字符串）生成 HTML 卡片（severity 徽章配色 + CVE + 摘要 + NVD 链接）。"""


def main(item_json="") -> dict:
    try:
        s = (item_json or "").strip()
        if not s:
            return {"report": "", "url": ""}
        item = json.loads(s) if isinstance(s, str) else s
        if not isinstance(item, dict):
            return {"report": "", "url": ""}

        url = str(item.get("url") or "")
        title = str(item.get("title") or "")
        summary = str(item.get("summary") or "")
        cves = str(item.get("cves") or title)
        cvss = str(item.get("cvss") or "")
        severity = str(item.get("severity") or "").upper()
        published = str(item.get("published") or "")

        colors = {"CRITICAL": "#c0392b", "HIGH": "#e67e22", "MEDIUM": "#f1c40f", "LOW": "#27ae60"}
        color = colors.get(severity, "#7f8c8d")

        html = (
            '<div style="border:1px solid #e5e7eb;border-radius:10px;padding:14px 16px;margin:0 0 14px 0;'
            'font-family:Arial,\'Microsoft YaHei\',sans-serif;background:#ffffff;">'
            '<div style="margin-bottom:8px;">'
            '<span style="display:inline-block;padding:2px 10px;border-radius:12px;color:#ffffff;'
            'font-size:12px;font-weight:bold;background:%s;">%s</span>'
            '<span style="margin-left:10px;font-size:13px;color:#6b7280;">CVSS %s</span>'
            '<span style="margin-left:10px;font-size:13px;color:#6b7280;">%s</span>'
            '</div>'
            '<div style="font-size:15px;font-weight:bold;color:#111827;margin-bottom:6px;">%s</div>'
            '<div style="font-size:13px;color:#4b5563;line-height:1.6;margin-bottom:10px;">%s</div>'
            '<div style="font-size:13px;"><a href="%s" style="color:#2563eb;">NVD 详解：%s</a></div>'
            '</div>'
        ) % (color, severity or "N/A", cvss or "-", published or "-", title or cves, summary or "（无描述）", url, cves or title)
        return {"report": html, "url": url}
    except Exception:  # noqa: BLE001
        return {"report": "", "url": ""}
