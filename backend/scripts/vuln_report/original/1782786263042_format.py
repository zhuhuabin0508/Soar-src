def main(title: str = "", content: str = "", summary: str = "", author: str = "",
         published_at: str = "", url: str = "") -> dict:
    """
    Dify 代码节点：奇安信风险通告HTML格式化（增强版）
    输入参数：
        title (String): 文章标题
        content (String): 文章内容（含HTML表格、章节标题、Markdown混合）
        summary (String): 摘要（可选）
        author (String): 作者（可选）
        published_at (String): 发布时间（可选）
        url (String): 文章链接（可选）
    输出参数：
        message (String): 状态信息
        report (String): QQ邮箱兼容的HTML邮件
    """
    import re
    from html.parser import HTMLParser

    # ========== 工具函数 ==========

    def _esc(text):
        if not text:
            return ""
        return text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')

    def _decode_entities(text):
        text = re.sub(r'&nbsp;', ' ', text)
        text = re.sub(r'&lt;', '<', text)
        text = re.sub(r'&gt;', '>', text)
        text = re.sub(r'&amp;', '&', text)
        text = re.sub(r'&quot;', '"', text)
        text = re.sub(r'&#39;', "'", text)
        text = re.sub(r'&#(\d+);', lambda m: chr(int(m.group(1))), text)
        return text

    # ========== 删除奇安信CERT段 ==========

    def _remove_promo(text):
        if not text:
            return ""
        text = re.sub(r'奇安信\s*CERT\s*\n+\s*【我们是谁】.*?【微信公众号】\s*\n+\s*奇安信\s*CERT', '', text, flags=re.DOTALL)
        text = re.sub(r'奇安信', '', text)
        return text

    # ========== 表格重建 ==========

    def _rebuild_table(table_html):
        """用HTMLParser提取表格数据，重建为美观的内联样式表格"""
        rows = []
        current_row = []
        current_cell = ""
        in_cell = False
        in_table = False
        cell_tag = ""
        colspan = 1

        class TableParser(HTMLParser):
            nonlocal rows, current_row, current_cell, in_cell, in_table, cell_tag, colspan

            def handle_starttag(self, tag, attrs):
                nonlocal in_cell, in_table, cell_tag, colspan, current_cell
                tag = tag.lower()
                if tag == "table":
                    in_table = True
                elif tag == "tr":
                    current_row = []
                elif tag in ("td", "th"):
                    in_cell = True
                    cell_tag = tag
                    current_cell = ""
                    colspan = 1
                    for k, v in attrs:
                        if k.lower() == "colspan":
                            try:
                                colspan = int(v)
                            except ValueError:
                                colspan = 1

            def handle_endtag(self, tag):
                nonlocal in_cell, in_table, current_row, current_cell
                tag = tag.lower()
                if tag == "tr" and current_row is not None:
                    if current_row:
                        rows.append(list(current_row))
                    current_row = []
                elif tag in ("td", "th"):
                    text = current_cell.strip()
                    text = _decode_entities(text)
                    # 清理内部HTML标签
                    text = re.sub(r'<[^>]+>', '', text).strip()
                    current_row.append({"text": text, "tag": cell_tag, "colspan": colspan})
                    in_cell = False
                    current_cell = ""
                elif tag == "table":
                    in_table = False

            def handle_data(self, data):
                nonlocal current_cell
                if in_cell:
                    current_cell += data

        try:
            parser = TableParser()
            parser.feed(table_html)
        except Exception:
            return table_html

        if not rows:
            return ""

        # 计算最大列数（考虑colspan）
        max_cols = 0
        for row in rows:
            cols = sum(c.get("colspan", 1) for c in row)
            max_cols = max(max_cols, cols)

        # 重建HTML表格
        lines = ['<table style="border-collapse:collapse;width:100%;table-layout:fixed;font-size:13px;margin:10px 0;border:1px solid #ddd;border-radius:4px;overflow:hidden;">']

        for ri, row in enumerate(rows):
            lines.append('<tr>')
            for ci, cell in enumerate(row):
                text = cell.get("text", "")
                cs = cell.get("colspan", 1)
                is_header = (cell.get("tag") == "th")

                # 动态计算列宽，cs==1时生效以防合并单元格干扰
                extra_w = ""
                if ri == 0 and cs == 1:
                    if max_cols <= 2:
                        extra_w = f"width:{100//max_cols}%;"
                    elif max_cols == 3:
                        extra_w = "width:20%;" if ci == 0 else "width:40%;"
                    else:
                        extra_w = f"width:{100//max_cols}%;"

                if is_header:
                    # 表头：深蓝背景白字
                    lines.append(
                        f'<th colspan="{cs}" style="background:#f0f4f8;color:#1a3b5d;'
                        f'font-weight:bold;text-align:center;padding:8px 12px;'
                        f'border:1px solid #ddd;font-size:13px;{extra_w}word-break:break-all;">{_esc(text)}</th>'
                    )
                elif ri % 2 == 0 and ri > 0:
                    # 偶数行：浅灰背景（隔行变色）
                    is_label = (ci % 2 == 0)
                    if is_label:
                        lines.append(
                            f'<td colspan="{cs}" style="background:#f9f9f9;font-weight:bold;'
                            f'padding:6px 12px;border:1px solid #ddd;color:#333;word-break:break-all;">{_esc(text)}</td>'
                        )
                    else:
                        lines.append(
                            f'<td colspan="{cs}" style="background:#f9f9f9;padding:6px 12px;'
                            f'border:1px solid #ddd;color:#444;word-break:break-all;">{_esc(text)}</td>'
                        )
                else:
                    # 奇数行：白色背景
                    is_label = (ci % 2 == 0)
                    if is_label:
                        lines.append(
                            f'<td colspan="{cs}" style="background:#fff;font-weight:bold;'
                            f'padding:6px 12px;border:1px solid #ddd;color:#333;word-break:break-all;">{_esc(text)}</td>'
                        )
                    else:
                        lines.append(
                            f'<td colspan="{cs}" style="background:#fff;padding:6px 12px;'
                            f'border:1px solid #ddd;color:#444;word-break:break-all;">{_esc(text)}</td>'
                        )
            lines.append('</tr>')
        lines.append('</table>')
        return '\n'.join(lines)

    # ========== Markdown表格转HTML ==========

    def _md_table_to_html(md_table):
        lines = md_table.strip().split('\n')
        if len(lines) < 2:
            return _esc(md_table)
        rows = []
        for line in lines:
            if re.match(r'^\|[\s\-:|]+\|$', line.strip()):
                continue
            cells = [c.strip() for c in line.strip().strip('|').split('|')]
            rows.append([{"text": c, "tag": "td", "colspan": 1} for c in cells])
        if not rows:
            return _esc(md_table)
        # 第一行作为表头
        for c in rows[0]:
            c["tag"] = "th"
        max_cols = max(len(r) for r in rows)
        for r in rows:
            while len(r) < max_cols:
                r.append({"text": " ", "tag": "td", "colspan": 1})

        html_lines = ['<table style="border-collapse:collapse;width:100%;table-layout:fixed;font-size:13px;margin:10px 0;border:1px solid #ddd;border-radius:4px;overflow:hidden;">']
        for ri, row in enumerate(rows):
            html_lines.append('<tr>')
            for ci, cell in enumerate(row):
                text = cell["text"]
                is_header = (cell["tag"] == "th")
                
                # 动态计算列宽
                extra_w = ""
                if ri == 0:
                    if max_cols <= 2:
                        extra_w = f"width:{100//max_cols}%;"
                    elif max_cols == 3:
                        extra_w = "width:20%;" if ci == 0 else "width:40%;"
                    else:
                        extra_w = f"width:{100//max_cols}%;"
                        
                if is_header:
                    html_lines.append(
                        f'<th style="background:#f0f4f8;color:#1a3b5d;font-weight:bold;'
                        f'text-align:center;padding:8px 12px;border:1px solid #ddd;{extra_w}word-break:break-all;">{_esc(text)}</th>'
                    )
                elif ri % 2 == 0 and ri > 0:
                    bg = "#f9f9f9"
                    is_label = (ci % 2 == 0)
                    style = f'background:{bg};{"font-weight:bold;" if is_label else ""}padding:6px 12px;border:1px solid #ddd;color:#{"333" if is_label else "444"};word-break:break-all;'
                    html_lines.append(f'<td style="{style}">{_esc(text)}</td>')
                else:
                    is_label = (ci % 2 == 0)
                    style = f'background:#fff;{"font-weight:bold;" if is_label else ""}padding:6px 12px;border:1px solid #ddd;color:#{"333" if is_label else "444"};word-break:break-all;'
                    html_lines.append(f'<td style="{style}">{_esc(text)}</td>')
            html_lines.append('</tr>')
        html_lines.append('</table>')
        return '\n'.join(html_lines)

    # ========== 内容处理：表格保护 + 重建 ==========

    def _process_tables(html):
        """保护并重建所有表格（HTML表格和Markdown表格）"""
        # 先处理HTML表格
        table_blocks = re.findall(r'<table[^>]*>.*?</table>', html, re.DOTALL | re.IGNORECASE)
        table_map = {}
        for i, tbl in enumerate(table_blocks):
            ph = f'\n@@HTABLE_{i}@@\n'
            table_map[ph] = _rebuild_table(tbl)
            html = html.replace(tbl, ph, 1)

        # 再处理Markdown表格
        md_pattern = r'(\|[^\n]+\|\n)(\|[\s\-:|]+\|\n)((?:\|[^\n]+\|\n?)+)'
        md_tables_raw = []
        def capture_md(m):
            full = m.group(1) + m.group(2) + m.group(3)
            ph = f'\n@@MDTABLE_{len(table_map) + len(md_tables_raw)}@@\n'
            md_tables_raw.append((ph, full))
            return ph
        html = re.sub(md_pattern, capture_md, html)
        for ph, raw in md_tables_raw:
            table_map[ph] = _md_table_to_html(raw)

        return html, table_map

    def _restore_tables(html, table_map):
        for ph, tbl_html in table_map.items():
            html = html.replace(ph, '\n' + tbl_html + '\n')
        return html

    # ========== 风险等级标签 ==========

    def _style_risk_levels(html):
        """高危/超危/严重 → 红色标签，中危 → 橙色标签，低危 → 绿色标签"""
        risk_styles = {
            "超危": "#b71c1c",
            "严重": "#b71c1c",
            "高危": "#d32f2f",
            "中危": "#e65100",
            "低危": "#2e7d32",
        }
        for word, color in risk_styles.items():
            # 匹配独立的风险等级文字（不在标签属性中）
            html = re.sub(
                rf'(?<![">])({word})(?![^<]*>)(?![^"]*")',
                f'<span style="display:inline-block;background:{color};color:#fff;padding:2px 10px;border-radius:12px;font-size:12px;font-weight:bold;margin:0 2px;">{word}</span>',
                html
            )
        return html

    # ========== 威胁状态标记 ==========

    def _style_threat_status(html):
        """已公开 → 🟢已公开，未发现 → ⚪未发现，在野利用 → 🔴在野利用"""
        html = re.sub(r'(?<![">])已公开(?![^<]*>)', '🟢 已公开', html)
        html = re.sub(r'(?<![">])未发现(?![^<]*>)(?!利用)', '⚪ 未发现', html)
        html = re.sub(r'(?<![">])在野利用(?![^<]*>)', '🔴 在野利用', html)
        return html

    # ========== 代码/路径等宽字体 ==========

    def _style_code_paths(html):
        """补丁地址、文件路径、代码片段 → monospace灰色背景"""
        # 匹配常见补丁URL模式
        html = re.sub(
            r'(?<![">])(https?://[^\s<"]+(?:patch|commit|advisory|security|update|release)[^\s<"]*)',
            r'<span style="font-family:Consolas,monospace;background:#f0f0f0;padding:1px 4px;border-radius:3px;font-size:12px;word-break:break-all;">\1</span>',
            html
        )
        # 匹配文件路径
        html = re.sub(
            r'(?<![">])(/[a-zA-Z0-9_./\-]+\.(?:py|js|c|cpp|h|java|sh|conf|cfg|xml|json|yml))',
            r'<span style="font-family:Consolas,monospace;background:#f0f0f0;padding:1px 4px;border-radius:3px;font-size:12px;">\1</span>',
            html
        )
        return html

    # ========== 章节标题样式 ==========

    def _style_chapter_headings(html):
        """第X章标题 → 深蓝色 + 底部分割线"""
        # Markdown格式章节标题 (修改 \S+ 为 .* 以捕获整行)
        html = re.sub(
            r'^#+\s*(第[一二三四五六七八九十]+章.*?)$',
            r'<div style="font-size:17px;color:#1a3b5d;font-weight:bold;padding:10px 0 6px;border-bottom:1px solid #e0e0e0;margin:20px 0 10px;">\1</div>',
            html, flags=re.MULTILINE
        )
        # 纯文本格式章节标题 (修改 \S+ 为 .* 以捕获整行，增加中间允许的空格)
        html = re.sub(
            r'^\s*(第[一二三四五六七八九十]+章.*?)$',
            r'<div style="font-size:17px;color:#1a3b5d;font-weight:bold;padding:10px 0 6px;border-bottom:1px solid #e0e0e0;margin:20px 0 10px;">\1</div>',
            html, flags=re.MULTILINE
        )
        return html

    # ========== 综合内容处理 ==========

    def _process_content(raw_content):
        """处理文章内容：删除推广、保护表格、应用样式"""
        if not raw_content:
            return ""

        # 1. 删除奇安信CERT段
        raw_content = _remove_promo(raw_content)

        # 2. 清理无用HTML
        raw_content = re.sub(r'<script[^>]*>.*?</script>', '', raw_content, flags=re.DOTALL | re.IGNORECASE)
        raw_content = re.sub(r'<style[^>]*>.*?</style>', '', raw_content, flags=re.DOTALL | re.IGNORECASE)
        raw_content = re.sub(r'<iframe[^>]*>.*?</iframe>', '', raw_content, flags=re.DOTALL | re.IGNORECASE)
        raw_content = re.sub(r'<!--.*?-->', '', raw_content, flags=re.DOTALL)
        raw_content = re.sub(r'data:image/[^"\'>\s]+', '', raw_content, flags=re.IGNORECASE)

        # 3. 判断内容格式
        is_html = bool(re.search(r'<(p|div|h[1-6]|table|tr|td|th|br|ul|ol|li|span|strong|b|a)\b', raw_content, re.IGNORECASE))

        # 4. 保护并重建表格
        raw_content, table_map = _process_tables(raw_content)

        if is_html:
            # HTML内容 → 清理标签样式
            raw_content = re.sub(r'<h1[^>]*>(.*?)</h1>', r'\1', raw_content, flags=re.DOTALL | re.IGNORECASE)
            raw_content = re.sub(r'<h3[^>]*>(.*?)</h3>', r'<b>\1</b>', raw_content, flags=re.DOTALL | re.IGNORECASE)
            raw_content = re.sub(r'<h4[^>]*>(.*?)</h4>', r'<b>\1</b>', raw_content, flags=re.DOTALL | re.IGNORECASE)
            raw_content = re.sub(r'<p[^>]*>', '\n', raw_content, flags=re.IGNORECASE)
            raw_content = re.sub(r'</p>', '\n', raw_content, flags=re.IGNORECASE)
            raw_content = re.sub(r'<br\s*/?>', '\n', raw_content, flags=re.IGNORECASE)
            raw_content = re.sub(r'<strong[^>]*>(.*?)</strong>', r'**\1**', raw_content, flags=re.DOTALL | re.IGNORECASE)
            raw_content = re.sub(r'<b[^>]*>(.*?)</b>', r'**\1**', raw_content, flags=re.DOTALL | re.IGNORECASE)
            raw_content = re.sub(r'<a[^>]*href="([^"]*)"[^>]*>(.*?)</a>', r'[\2](\1)', raw_content, flags=re.DOTALL | re.IGNORECASE)
            raw_content = re.sub(r'<li[^>]*>', '\n- ', raw_content, flags=re.IGNORECASE)
            raw_content = re.sub(r'<[^>]+>', '', raw_content)
            raw_content = _decode_entities(raw_content)

        # 5. 恢复表格
        raw_content = _restore_tables(raw_content, table_map)

        # 6. 章节标题
        raw_content = _style_chapter_headings(raw_content)

        # 7. Markdown语法转HTML
        raw_content = re.sub(r'\*\*(.+?)\*\*', r'<strong style="color:#333;">\1</strong>', raw_content)
        raw_content = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', r'<a href="\2" target="_blank" style="color:#1a73e8;text-decoration:none;">\1</a>', raw_content)
        raw_content = re.sub(r'^- (.+)$', r'<li style="margin:3px 0;font-size:14px;line-height:1.8;color:#444;">\1</li>', raw_content, flags=re.MULTILINE)

        # 8. 逐行转HTML
        lines = raw_content.split('\n')
        html_lines = []
        in_list = False
        in_remediation_div = False # 用于追踪修复解决方案的 div 是否闭合
        
        for line in lines:
            stripped = line.strip()
            if not stripped:
                if in_list:
                    html_lines.append('</ul>')
                    in_list = False
                html_lines.append('')
                continue
            
            # 拦截修复解决方案 & 临时缓解措施，手动开启和闭合 div，确保标题和内容在同一行
            if stripped.startswith('修复解决方案') or stripped.startswith('临时缓解措施'):
                if in_remediation_div:
                    html_lines.append('</div>')
                # 抽取标题和后面的内容
                title_match = re.match(r'((?:修复解决方案|临时缓解措施)[：:]?\s*)(.*)', stripped)
                if title_match:
                    title_text = title_match.group(1).strip()
                    content_text = title_match.group(2).strip()
                    
                    div_line = (
                        f'<div style="margin:10px 0;padding:10px 14px;background:#fffde7;'
                        f'border-left:4px solid #f1c40f;border-radius:4px;font-size:14px;">'
                        f'<b style="color:#e65100;margin-right:8px;">{title_text}</b>{content_text}'
                    )
                    html_lines.append(div_line)
                    in_remediation_div = True
                continue
            
            # 遇到章节标题、新表格或新块时，如果之前在 remediation div 中，则关闭它
            if stripped.startswith('<div style="font-size:17px') or stripped.startswith('<table') or stripped.startswith('@@'):
                if in_remediation_div:
                    html_lines.append('</div>')
                    in_remediation_div = False
                html_lines.append(stripped)
                continue
            
            if stripped.startswith('<li'):
                if not in_list:
                    html_lines.append('<ul style="margin:6px 0;padding-left:20px;font-size:14px;line-height:1.8;color:#444;">')
                    in_list = True
                html_lines.append(stripped)
            else:
                html_lines.append(f'<p style="margin:6px 0;font-size:14px;line-height:1.8;color:#444;">{stripped}</p>')
        
        if in_remediation_div:
            html_lines.append('</div>')
        if in_list:
            html_lines.append('</ul>')

        result = '\n'.join(html_lines)

        # 9. 应用视觉增强
        result = _style_risk_levels(result)
        result = _style_threat_status(result)
        result = _style_code_paths(result)
        # 废弃旧的 _style_remediation，因为已在生成行时完美包装

        # 10. 清理多余空行
        result = re.sub(r'\n{3,}', '\n\n', result)
        return result

    # ========== 主逻辑 ==========

    try:
        # 调试：记录收到的参数长度
        title_raw = title or ""
        content_raw = content or ""
        summary_raw = summary or ""
        author_raw = author or ""
        published_at_raw = published_at or ""
        url_raw = url or ""

        title = title_raw.strip()
        content = content_raw.strip()
        summary = summary_raw.strip()
        author = author_raw.strip()
        published_at = published_at_raw.strip()
        url = url_raw.strip()

        debug_info = f"title={len(title)}字符, content={len(content)}字符, summary={len(summary)}字符, author={len(author)}字符, published_at={len(published_at)}字符, url={len(url)}字符"

        if not title and not content:
            return {"message": f"未提供输入数据。收到的参数: {debug_info}", "report": ""}

        parts = []

        # 标题
        if title:
            title = re.sub(r'^【[^】]+】', '', title).strip()
            parts.append(
                f'<div style="font-size:22px;color:#1a3b5d;font-weight:bold;'
                f'border-bottom:2px solid #1a3b5d;padding-bottom:10px;margin:0 0 16px;">'
                f'{_esc(title)}</div>'
            )

        # 元信息卡片
        meta_items = []
        if author:
            meta_items.append(f'<b>作者：</b>{_esc(author)}')
        if published_at:
            meta_items.append(f'<b>发布时间：</b>{_esc(published_at)}')
        if url:
            meta_items.append(
                f'<b>原文链接：</b><a href="{url}" target="_blank" '
                f'style="color:#1a73e8;text-decoration:none;">{_esc(url)}</a>'
            )
        if meta_items:
            meta_cell = '<br>'.join(meta_items)
            parts.append(
                f'<div style="background:#f0f4ff;border-radius:6px;padding:10px 14px;'
                f'font-size:14px;margin:10px 0;border-left:4px solid #1a3b5d;">{meta_cell}</div>'
            )

        # 摘要
        if summary:
            parts.append(
                f'<div style="background:#fffde7;border-radius:6px;padding:10px 14px;'
                f'font-size:14px;color:#666;margin:10px 0;border-left:4px solid #f9a825;">'
                f'<b style="color:#e65100;">摘要：</b>{_esc(summary)}</div>'
            )

        # 正文
        if content:
            styled = _process_content(content)
            parts.append(f'<div style="margin:10px 0;">{styled}</div>')

        body = '\n'.join(parts)
        report = (
            f'<div style="font-family:\'Microsoft YaHei\',\'PingFang SC\',sans-serif;'
            f'color:#333;line-height:1.8;max-width:900px;margin:0 auto;padding:24px;'
            f'background:#fff;border-radius:8px;box-shadow:0 1px 4px rgba(0,0,0,0.08);">'
            f'{body}'
            f'</div>'
        )
        if len(report) > 79000:
            report = report[:79000] + "</div>"

        return {
            "message": f"格式化完成，输出 {len(report)} 字符。输入: {debug_info}",
            "report": report,
        }
    except Exception as e:
        import traceback
        return {
            "message": f"格式化失败: {str(e)}",
            "report": f"<p>格式化失败: {_esc(str(e))}</p><pre>{_esc(traceback.format_exc())}</pre>",
        }