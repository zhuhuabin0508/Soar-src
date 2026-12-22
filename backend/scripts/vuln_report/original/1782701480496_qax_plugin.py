def main(count: int = 5) -> dict:
    """
    Dify 代码节点：奇安信文章列表爬取
    输入参数：
        count (Number): 获取文章数量，默认5
    输出参数：
        message (String): 状态信息
        urls (Array[String]): 文章URL列表
        count (Number): 实际获取数量
    """
    import re
    import json
    import requests

    BASE_URL = "https://ti.qianxin.com"
    API_NOTICE_LIST = f"{BASE_URL}/alpha-api/v2/vuln/article-notice"

    HEADERS = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "lang": "zh-CN",
        "Referer": f"{BASE_URL}/vulnerability/notice-list",
    }

    try:
        max_count = int(count) if count else 5

        payload = {"page_no": 1, "page_size": max_count, "category": "风险通告"}
        resp = requests.post(API_NOTICE_LIST, json=payload, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        items = resp.json().get("data", {}).get("data", [])

        urls = []
        for item in items:
            article_id = item.get("id", "")
            if article_id:
                urls.append(f"{BASE_URL}/vulnerability/notice-detail/{article_id}?type=risk")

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
