"""漏洞通报查重分流：按 check_sent_url 工具结果判断当前链接是否已发过（原 Dify match_sent 代码节点的平台版）。"""


def main(query_result=None, current_url="") -> dict:
    """query_result 为平台工具 check_sent_url 的返回；已发过返回空 result，否则透传 current_url。"""
    print(f"query_result: {query_result}")
    print(f"current_url: {current_url}")

    exists = False
    if isinstance(query_result, list) and len(query_result) > 0:
        first = query_result[0]
        if isinstance(first, dict):
            exists = bool(first.get("exists"))
    elif isinstance(query_result, dict):
        exists = bool(query_result.get("exists"))

    if exists:
        return {"result": ""}
    return {"result": current_url}
