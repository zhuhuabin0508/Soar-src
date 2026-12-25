"""NVD 聚合：把卡片列表拼成一封 HTML 汇总邮件（大标题 + 生成时间 + 过滤条件 + 数据来源）。"""


def main(reports=None) -> dict:
    try:
        cards = []
        for r in reports or []:
            if isinstance(r, str) and r.strip():
                cards.append(r)
            elif isinstance(r, dict):
                t = r.get("report") or r.get("html") or ""
                if isinstance(t, str) and t.strip():
                    cards.append(t)
        n = len(cards)
        # 沙箱里 datetime.strftime 会因受限 __builtins__ 抛 KeyError，改用属性拼接
        _now = datetime.datetime.now(datetime.timezone.utc)
        now = "%04d-%02d-%02d %02d:%02d" % (_now.year, _now.month, _now.day, _now.hour, _now.minute)

        parts = []
        parts.append(
            '<div style="font-family:Arial,\'Microsoft YaHei\',sans-serif;max-width:720px;margin:0 auto;">'
        )
        parts.append(
            '<div style="font-size:20px;font-weight:bold;color:#111827;margin-bottom:8px;">NVD 高危漏洞汇总（%d 条）</div>' % n
        )
        parts.append(
            '<div style="font-size:13px;color:#6b7280;margin-bottom:4px;">生成时间：%s UTC</div>' % now
        )
        parts.append(
            '<div style="font-size:13px;color:#6b7280;margin-bottom:16px;">过滤条件：CVSS ≥ 7.0（最近 3 小时更新）</div>'
        )
        if n == 0:
            parts.append(
                '<div style="border:1px dashed #d1d5db;border-radius:10px;padding:20px;text-align:center;'
                'font-size:13px;color:#9ca3af;">本周期无新增高危漏洞</div>'
            )
        else:
            for c in cards:
                parts.append(c)
        parts.append(
            '<div style="font-size:12px;color:#9ca3af;margin-top:18px;border-top:1px solid #e5e7eb;padding-top:10px;">'
            '数据来源：<a href="https://nvd.nist.gov" style="color:#6b7280;">nvd.nist.gov</a></div>'
        )
        parts.append('</div>')

        html = "".join(parts)
        subject = "【NVD 漏洞通告】%d 条高危漏洞 · %s" % (n, now)
        return {"html": html, "subject": subject, "count": n}
    except Exception:  # noqa: BLE001
        return {"html": "", "subject": "【NVD 漏洞通告】汇总失败", "count": 0}
