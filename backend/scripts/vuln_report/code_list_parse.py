"""漏洞通报列表解析：从「HTTP 请求」节点返回的列表 JSON 中提取文章链接（原 Dify qax_plugin 代码节点的平台版）。"""


def main(resp=None) -> dict:
    """resp 为列表接口返回的 JSON（形如 {"data": {"data": [{"id": "4300", ...}, ...]}}）。"""
    try:
        items = []
        if isinstance(resp, dict):
            data = resp.get("data")
            if isinstance(data, dict):
                inner = data.get("data")
                if isinstance(inner, list):
                    items = inner

        urls = []
        for item in items:
            if not isinstance(item, dict):
                continue
            article_id = str(item.get("id") or "").strip()
            if article_id:
                urls.append(f"https://ti.qianxin.com/vulnerability/notice-detail/{article_id}?type=risk")

        if not urls:
            return {
                "message": "未获取到数据",
                "urls": [],
                "count": 0,
            }

        return {
            "message": f"成功获取 {len(urls)} 条文章链接",
            "urls": urls,
            "count": len(urls),
        }
    except Exception as e:
        return {
            "message": f"错误: {str(e)}",
            "urls": [],
            "count": 0,
        }
