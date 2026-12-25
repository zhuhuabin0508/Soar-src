"""周报 HTML 邮件排版：把详情节点输出的标题/摘要/正文排版成 QQ 邮箱兼容的 HTML（原 Dify format 代码节点的平台版）。

沙箱版改动：去掉 import re / import traceback（re 已注入全局名、traceback 不可用）。
"""


def main(title: str = "", content: str = "", summary: str = "",
         author: str = "", published_at: str = "", url: str = "") -> dict:
    """
    输入参数：
        title (String): 文章标题
        content (String): 文章内容
        summary (String): 摘要（可选）
        author (String): 作者（可选）
        published_at (String): 发布时间（可选）
        url (String): 文章链接（可选）
    输出参数：
        message (String): 状态信息
        report (String): QQ邮箱兼容的HTML邮件
    """

    def _esc(text):
        if not text:
            return ""
        return text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')

    def _clean_html(html):
        if not html:
            return ""
        html = re.sub(r'<!--.*?-->', '', html, flags=re.DOTALL)
        html = re.sub(r'<p[^>]*>\s*</p>', '', html, flags=re.DOTALL)
        html = re.sub(r'<div[^>]*>\s*</div>', '', html, flags=re.DOTALL)
        return html

    def _remove_promo(html):
        if not html:
            return ""
        # 删除奇安信CERT段（HTML和纯文本两种格式）
        html = re.sub(
            r'(<p[^>]*>)?\s*奇安信\s*CERT\s*(</p>)?.*?(<p[^>]*>)?\s*【微信公众号】.*?(</p>)?',
            '', html, flags=re.DOTALL | re.IGNORECASE
        )
        # 删除所有"奇安信"三个字
        html = re.sub(r'奇安信', '', html)
        return html

    def _style_html(html):
        if not html:
            return ""
        html = _clean_html(html)
        # 表格样式（保留原有HTML表格）
        html = re.sub(
            r'<table[^>]*>',
            '<table cellpadding="5" cellspacing="0" border="1" style="border-collapse:collapse;border-color:#ddd;width:100%;font-size:13px;margin:10px 0;">',
            html, flags=re.IGNORECASE)
        html = re.sub(
            r'<th([^>]*)>',
            r'<th\1 style="background:#f5f5f5;font-weight:bold;text-align:center;padding:6px 10px;border:1px solid #ddd;">',
            html, flags=re.IGNORECASE)
        html = re.sub(
            r'<td([^>]*)>',
            r'<td\1 style="padding:6px 10px;border:1px solid #ddd;">',
            html, flags=re.IGNORECASE)
        # 标题
        html = re.sub(
            r'<h1[^>]*>(.*?)</h1>',
            r'<div style="font-size:18px;color:#1565c0;font-weight:bold;border-left:4px solid #1565c0;padding-left:10px;margin:20px 0 10px;">\1</div>',
            html, flags=re.DOTALL)
        html = re.sub(
            r'<h2[^>]*>(.*?)</h2>',
            r'<div style="font-size:16px;color:#1565c0;font-weight:bold;border-left:4px solid #1565c0;padding-left:10px;margin:18px 0 8px;">\1</div>',
            html, flags=re.DOTALL)
        html = re.sub(
            r'<h3[^>]*>(.*?)</h3>',
            r'<div style="font-size:15px;color:#333;font-weight:bold;margin:14px 0 6px;">\1</div>',
            html, flags=re.DOTALL)
        html = re.sub(
            r'<h4[^>]*>(.*?)</h4>',
            r'<div style="font-size:14px;color:#444;font-weight:bold;margin:12px 0 4px;">\1</div>',
            html, flags=re.DOTALL)
        # 段落
        html = re.sub(
            r'<p[^>]*>(.*?)</p>',
            r'<p style="margin:6px 0;font-size:14px;line-height:1.8;color:#444;">\1</p>',
            html, flags=re.DOTALL)
        # 加粗
        html = re.sub(r'<strong[^>]*>(.*?)</strong>', r'<strong style="color:#333;">\1</strong>', html, flags=re.DOTALL)
        html = re.sub(r'<b[^>]*>(.*?)</b>', r'<b style="color:#333;">\1</b>', html, flags=re.DOTALL)
        # 链接
        html = re.sub(
            r'<a[^>]*href="([^"]*)"[^>]*>(.*?)</a>',
            r'<a href="\1" target="_blank" style="color:#1a73e8;text-decoration:none;">\2</a>',
            html, flags=re.DOTALL)
        # 列表
        html = re.sub(r'<ul[^>]*>', '<ul style="margin:6px 0;padding-left:20px;font-size:14px;line-height:1.8;color:#444;">', html)
        html = re.sub(r'<ol[^>]*>', '<ol style="margin:6px 0;padding-left:20px;font-size:14px;line-height:1.8;color:#444;">', html)
        html = re.sub(r'<li[^>]*>', '<li style="margin:3px 0;">', html)
        # 图片
        html = re.sub(
            r'<img([^>]*?)src="([^"]*)"([^>]*?)/?>',
            r'<img\1src="\2"\3 style="max-width:100%;height:auto;border-radius:6px;margin:8px 0;display:block;" />',
            html)
        # 引用
        html = re.sub(
            r'<blockquote[^>]*>(.*?)</blockquote>',
            r'<div style="margin:10px 0;padding:10px 14px;background:#f7f7f7;border-left:4px solid #ddd;border-radius:4px;font-size:14px;color:#666;">\1</div>',
            html, flags=re.DOTALL)
        # 清理
        html = re.sub(r'<script[^>]*>.*?</script>', '', html, flags=re.DOTALL)
        html = re.sub(r'<style[^>]*>.*?</style>', '', html, flags=re.DOTALL)
        html = re.sub(r'<iframe[^>]*>.*?</iframe>', '', html, flags=re.DOTALL)
        html = re.sub(r'class="[^"]*"', '', html)
        return html

    def format_single_article_email(article):
        if not isinstance(article, dict):
            return f'<p style="font-size:14px;">{_esc(str(article))}</p>'
        parts = []
        title = article.get("title", "")
        if title and not title.startswith("<"):
            parts.append(
                f'<div style="font-size:20px;color:#1565c0;font-weight:bold;'
                f'border-bottom:2px solid #1565c0;padding-bottom:8px;margin-top:10px;">'
                f'{_esc(title)}</div>'
            )
        meta_items = []
        if article.get("author"):
            meta_items.append(f'<b>作者：</b>{_esc(article["author"])}')
        if article.get("published_at"):
            meta_items.append(f'<b>发布时间：</b>{_esc(article["published_at"])}')
        if article.get("url"):
            meta_items.append(
                f'<b>原文链接：</b><a href="{article["url"]}" target="_blank" '
                f'style="color:#1a73e8;text-decoration:none;">{_esc(article["url"])}</a>'
            )
        if meta_items:
            meta_cell = '<br>'.join(meta_items)
            parts.append(
                f'<div style="background:#f0f4ff;border-radius:6px;padding:10px 14px;'
                f'font-size:14px;margin:10px 0;border-left:4px solid #1565c0;">{meta_cell}</div>'
            )
        summary = article.get("summary", "")
        if summary:
            parts.append(
                f'<div style="background:#fffde7;border-radius:6px;padding:10px 14px;'
                f'font-size:14px;color:#666;margin:10px 0;border-left:4px solid #f9a825;">'
                f'<b style="color:#e65100;">摘要：</b>{_esc(summary)}</div>'
            )
        raw_content = article.get("content", "")
        if raw_content:
            # 删除奇安信CERT段和"奇安信"三个字
            raw_content = _remove_promo(raw_content)
            styled_content = _style_html(raw_content)
            parts.append(f'<div style="margin:10px 0;">{styled_content}</div>')
        return '\n'.join(parts)

    try:
        title = (title or "").strip()
        content = (content or "").strip()
        summary = (summary or "").strip()
        author = (author or "").strip()
        published_at = (published_at or "").strip()
        url = (url or "").strip()

        if not title and not content:
            return {"message": "未提供输入数据（title 和 content 都为空）", "report": ""}

        article = {
            "title": title, "content": content, "summary": summary,
            "author": author, "published_at": published_at, "url": url,
        }
        body = format_single_article_email(article)
        report = (
            f'<div style="font-family:\'Microsoft YaHei\',\'PingFang SC\',sans-serif;'
            f'color:#333;line-height:1.8;max-width:900px;margin:0 auto;padding:20px;background:#fff;">'
            f'{body}'
            f'</div>'
        )
        if len(report) > 79000:
            report = report[:79000] + "</div>"

        return {
            "message": f"格式化完成，输出 {len(report)} 字符",
            "report": report,
        }
    except Exception as e:
        return {
            "message": f"格式化失败: {str(e)}",
            "report": f"格式化失败: {_esc(str(e))}",
        }
