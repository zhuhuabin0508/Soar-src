"""漏洞通报链接取 ID：从奇安信文章 URL 中提取文章 id（原 Dify detail 节点 _extract_id_from_url 的平台版）。"""


def main(url=""):
    """url 形如 https://ti.qianxin.com/vulnerability/notice-detail/4300?type=risk，返回 {"article_id": "4300"}。"""
    s = (url or "").strip().rstrip("/")
    for ch in ("`", "'", '"'):
        s = s.strip(ch)
    s = re.sub(r"\?type=risk$", "", s)
    aid = s.rsplit("/", 1)[-1]
    if not aid.isdigit():
        return {"article_id": ""}
    return {"article_id": aid}
