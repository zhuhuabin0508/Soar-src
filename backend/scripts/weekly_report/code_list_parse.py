"""周报列表解析：从「HTTP 请求」节点返回的列表 JSON 中提取一篇热点周报文章（原 Dify weekly_crawler 代码节点的平台版）。"""


def main(resp=None, category="") -> dict:
    """resp 为列表接口返回的 JSON（形如 {"status": 10000, "data": {"data": [{...}, ...]}}）。

    category 为空取第一条；否则取第一条 item["category"] == category 的文章。始终只取 1 篇。
    """
    try:
        data = resp if isinstance(resp, dict) else {}
        if data.get("status") != 10000:
            msg = data.get("message") or "API 请求失败"
            return {
                "message": f"错误: {msg}",
                "articles": "[]",
                "urls": [],
                "count": 0,
            }

        records = []
        inner = data.get("data")
        if isinstance(inner, dict) and isinstance(inner.get("data"), list):
            records = inner["data"]

        category_filter = (category or "").strip()
        picked = None
        if not category_filter:
            if records:
                picked = records[0]
        else:
            for item in records:
                if isinstance(item, dict) and item.get("category") == category_filter:
                    picked = item
                    break

        if picked is None:
            return {
                "message": "未获取到匹配的文章",
                "articles": "[]",
                "urls": [],
                "count": 0,
            }

        article_id = str(picked.get("id") or "").strip()
        if not article_id:
            return {
                "message": "文章缺少 id，跳过",
                "articles": "[]",
                "urls": [],
                "count": 0,
            }

        article = {
            "id": article_id,
            "title": picked.get("title", ""),
            "category": picked.get("category", ""),
            "author": picked.get("author", ""),
            "digest": picked.get("digest", ""),
            "level": picked.get("level", ""),
            "read_num": picked.get("read_num", 0),
            "update_time": picked.get("update_time", ""),
            "url": f"https://ti.qianxin.com/vulnerability/notice-detail/{article_id}",
        }
        return {
            "message": "成功获取 1 篇文章",
            "articles": json.dumps([article], ensure_ascii=False),
            "urls": [article["url"]],
            "count": 1,
        }
    except Exception as e:
        return {
            "message": f"错误: {str(e)}",
            "articles": "[]",
            "urls": [],
            "count": 0,
        }
