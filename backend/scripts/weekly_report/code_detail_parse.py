"""周报详情解析：从「HTTP 请求」节点返回的详情 JSON 中提取标题/摘要/正文并清洗（原 Dify detail 代码节点的平台版）。"""


def main(resp=None, url="") -> dict:
    """resp 为文章详情接口返回的 JSON（形如 {"data": {title/digest/author/update_time/content}}）。"""
    KEEP_SECTIONS = ["安全通告", "漏洞信息", "威胁评估", "处置建议"]
    MAX_CONTENT_SIZE = 70000  # 字符串限制 80000，留余量

    def _decode_entities(text):
        text = re.sub(r'&nbsp;', ' ', text)
        text = re.sub(r'&lt;', '<', text)
        text = re.sub(r'&gt;', '>', text)
        text = re.sub(r'&amp;', '&', text)
        text = re.sub(r'&quot;', '"', text)
        text = re.sub(r'&#39;', "'", text)
        text = re.sub(r'&#(\d+);', lambda m: "%c" % int(m.group(1)), text)
        return text

    def _extract_images(html):
        if not html:
            return []
        all_imgs = re.findall(r'<img[^>]+src="([^"]+)"', html)
        return [img for img in all_imgs if not img.startswith("data:")]

    def _clean_html(html):
        if not html:
            return ""
        html = re.sub(r'<script[^>]*>.*?</script>', '', html, flags=re.DOTALL | re.IGNORECASE)
        html = re.sub(r'<style[^>]*>.*?</style>', '', html, flags=re.DOTALL | re.IGNORECASE)
        html = re.sub(r'<svg[^>]*>.*?</svg>', '', html, flags=re.DOTALL | re.IGNORECASE)
        html = re.sub(r'<img[^>]*>', '', html, flags=re.IGNORECASE)
        html = re.sub(r'<!--.*?-->', '', html, flags=re.DOTALL)
        html = re.sub(r'data:image/[^"\'>\s]+', '', html, flags=re.IGNORECASE)
        return html

    def _remove_promo(text):
        if not text:
            return ""
        text = re.sub(r'奇安信\s*CERT\s*\n+\s*【我们是谁】.*?【微信公众号】\s*\n+\s*奇安信\s*CERT', '', text, flags=re.DOTALL)
        text = re.sub(r'奇安信', '', text)
        return text

    def _extract_table_html(tbl):
        rows_html = re.findall(r'<tr[^>]*>(.*?)</tr>', tbl, re.DOTALL | re.IGNORECASE)
        if not rows_html:
            return ""
        rows = []
        max_cols = 0
        for row_html in rows_html:
            cells = re.findall(r'<t[hd][^>]*>(.*?)</t[hd]>', row_html, re.DOTALL | re.IGNORECASE)
            cells_clean = []
            for c in cells:
                c = re.sub(r'<[^>]+>', '', c).strip()
                c = _decode_entities(c)
                if c:
                    cells_clean.append(c)
            if cells_clean:
                rows.append(cells_clean)
                if len(cells_clean) > max_cols:
                    max_cols = len(cells_clean)
        if not rows:
            return ""
        lines = ['<table cellpadding="5" cellspacing="0" border="1" style="border-collapse:collapse;border-color:#ddd;width:100%;font-size:13px;">']
        for i, cells in enumerate(rows):
            is_header = (i == 0)
            is_span_row = (len(cells) == 1 and max_cols > 1)
            row_parts = ['<tr>']
            for ci, c in enumerate(cells):
                if is_header:
                    tag = 'th'
                    style = ' style="background:#f5f5f5;font-weight:bold;text-align:center;"'
                elif is_span_row:
                    tag = 'td'
                    style = f' style="background:#f9f9f9;font-weight:bold;text-align:center;" colspan="{max_cols}"'
                else:
                    tag = 'td'
                    style = ' style="background:#f9f9f9;font-weight:bold;"' if ci % 2 == 0 else ''
                c_esc = c.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
                row_parts.append(f'<{tag}{style}>{c_esc}</{tag}>')
            row_parts.append('</tr>')
            lines.append(''.join(row_parts))
        lines.append('</table>')
        return '\n'.join(lines)

    def _extract_sections_with_content(html):
        html = _clean_html(html)

        table_blocks = re.findall(r'<table[^>]*>.*?</table>', html, re.DOTALL | re.IGNORECASE)
        table_map = {}
        for i, tbl in enumerate(table_blocks):
            ph = f'@@TABLE_{i}@@'
            table_map[ph] = _extract_table_html(tbl)
            html = html.replace(tbl, ph, 1)

        html = re.sub(r'<br\s*/?>', '\n', html, flags=re.IGNORECASE)
        html = re.sub(r'<p[^>]*>', '\n', html, flags=re.IGNORECASE)
        html = re.sub(r'</p>', '\n', html, flags=re.IGNORECASE)
        html = re.sub(r'<li[^>]*>', '\n- ', html, flags=re.IGNORECASE)
        html = re.sub(r'<strong[^>]*>(.*?)</strong>', r'\1', html, flags=re.DOTALL | re.IGNORECASE)
        html = re.sub(r'<b[^>]*>(.*?)</b>', r'\1', html, flags=re.DOTALL | re.IGNORECASE)
        html = re.sub(r'<a[^>]*href="([^"]*)"[^>]*>(.*?)</a>', r'\2', html, flags=re.DOTALL | re.IGNORECASE)
        html = re.sub(r'<[^>]+>', '', html)
        html = _decode_entities(html)

        for ph, tbl_html in table_map.items():
            html = html.replace(ph, '\n' + tbl_html + '\n')

        html = re.sub(r'[ \t]+', ' ', html)
        html = re.sub(r'\n{3,}', '\n\n', html.strip())
        html = _remove_promo(html)

        sections = []
        pattern = r'(第[一二三四五六七八九十]+章\s+\S+)'
        parts = re.split(pattern, html)
        for i in range(1, len(parts), 2):
            title = parts[i].strip()
            content = parts[i + 1].strip() if i + 1 < len(parts) else ""
            content = re.sub(r'\n{3,}', '\n\n', content)
            sections.append({"title": title, "content": content})
        return sections, html

    try:
        url = (url or "").strip()
        if not url:
            return {
                "message": "错误: 未提供文章链接",
                "title": "", "content": "", "summary": "",
                "author": "", "published_at": "", "url": "",
                "content_images": [],
            }

        data = {}
        if isinstance(resp, dict):
            inner = resp.get("data")
            if isinstance(inner, dict):
                data = inner

        title_raw = str(data.get("title") or "")
        title = re.sub(r"^【.+?】", "", title_raw).strip()
        summary = str(data.get("digest") or "")
        author = str(data.get("author") or "")
        published_at = str(data.get("update_time") or "")
        content = str(data.get("content") or "")

        content_images = _extract_images(content)
        sections, full_text = _extract_sections_with_content(content)

        lines = []
        for sec in sections:
            lines.append(f"### {sec['title']}")
            if sec['content']:
                lines.append(sec['content'])
            lines.append("")

        detail_content = '\n'.join(lines).strip()
        if not detail_content:
            detail_content = full_text
        if len(detail_content) > MAX_CONTENT_SIZE:
            detail_content = detail_content[:MAX_CONTENT_SIZE] + "\n\n... (内容过长已截断)"

        return {
            "message": "成功获取文章详情",
            "title": title,
            "content": detail_content,
            "summary": summary,
            "author": author,
            "published_at": published_at,
            "url": url,
            "content_images": content_images,
        }
    except Exception as e:
        return {
            "message": f"错误: {str(e)}",
            "title": "", "content": "", "summary": "",
            "author": "", "published_at": "", "url": "",
            "content_images": [],
        }
