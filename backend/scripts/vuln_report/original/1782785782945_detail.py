def main(url: str) -> dict:
    """
    Dify 代码节点：奇安信文章详情爬取
    输入参数：
        url (String): 文章URL
    输出参数：
        message (String): 状态信息
        title (String): 标题
        content (String): 内容（已删除奇安信CERT段和奇安信三字，移除base64图片）
        summary (String): 摘要
        author (String): 作者
        published_at (String): 发布时间
        url (String): 文章链接
        content_images (Array[String]): 图片URL列表
    """
    import re
    import json
    import requests

    BASE_URL = "https://ti.qianxin.com"
    API_NOTICE_LIST = f"{BASE_URL}/alpha-api/v2/vuln/article-notice"
    API_NOTICE_DETAIL = f"{BASE_URL}/alpha-api/v2/vuln/article-detail"
    HEADERS = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "lang": "zh-CN",
        "Referer": f"{BASE_URL}/vulnerability/notice-list",
    }
    KEEP_SECTIONS = ["安全通告", "漏洞信息", "威胁评估", "处置建议"]
    MAX_CONTENT_SIZE = 70000  # Dify 字符串限制 80000，留余量

    def _decode_entities(text):
        text = re.sub(r'&nbsp;', ' ', text)
        text = re.sub(r'&lt;', '<', text)
        text = re.sub(r'&gt;', '>', text)
        text = re.sub(r'&amp;', '&', text)
        text = re.sub(r'&quot;', '"', text)
        text = re.sub(r'&#39;', "'", text)
        text = re.sub(r'&#(\d+);', lambda m: chr(int(m.group(1))), text)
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
        pattern = r'(第[一二三四五六七八九十]+章\s+(' + '|'.join(KEEP_SECTIONS) + r'))'
        parts = re.split(pattern, html)
        for i in range(1, len(parts), 3):
            if i + 2 < len(parts):
                title = parts[i].strip()
                content = parts[i + 2].strip() if parts[i + 2] else ""
                content = re.sub(r'\n{3,}', '\n\n', content)
                sections.append({"title": title, "content": content})
        return sections

    def _extract_id_from_url(url_str):
        url_str = url_str.strip().rstrip("/").strip("`").strip("'").strip('"')
        url_str = re.sub(r'\?type=risk$', '', url_str)
        article_id = url_str.rsplit("/", 1)[-1]
        if not article_id.isdigit():
            raise Exception(f"无法从URL中提取文章ID: {url_str}")
        return article_id

    try:
        url = (url or "").strip()
        if not url:
            return {
                "message": "错误: 未提供文章链接",
                "title": "", "content": "", "summary": "",
                "author": "", "published_at": "", "url": "",
                "content_images": [],
            }

        article_id = _extract_id_from_url(url)

        # 获取元信息
        payload = {"page_no": 1, "page_size": 50, "category": "风险通告"}
        resp = requests.post(API_NOTICE_LIST, json=payload, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        items = resp.json().get("data", {}).get("data", [])
        meta = {"title": "", "summary": "", "author": "", "published_at": ""}
        for item in items:
            if str(item.get("id", "")) == article_id:
                title = item.get("title", "")
                meta = {
                    "title": re.sub(r"^【.+?】", "", title).strip(),
                    "summary": item.get("digest", ""),
                    "author": item.get("author", ""),
                    "published_at": item.get("update_time", ""),
                }
                break

        # 获取详情
        resp2 = requests.get(API_NOTICE_DETAIL, params={"id": article_id}, headers=HEADERS, timeout=15)
        resp2.raise_for_status()
        content = resp2.json().get("data", {}).get("content", "")

        content_images = _extract_images(content)
        sections = _extract_sections_with_content(content)

        lines = []
        for sec in sections:
            lines.append(f"### {sec['title']}")
            if sec['content']:
                lines.append(sec['content'])
            lines.append("")

        detail_content = '\n'.join(lines).strip()
        if len(detail_content) > MAX_CONTENT_SIZE:
            detail_content = detail_content[:MAX_CONTENT_SIZE] + "\n\n... (内容过长已截断)"

        return {
            "message": "成功获取文章详情",
            "title": meta["title"],
            "content": detail_content,
            "summary": meta["summary"],
            "author": meta["author"],
            "published_at": meta["published_at"],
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
