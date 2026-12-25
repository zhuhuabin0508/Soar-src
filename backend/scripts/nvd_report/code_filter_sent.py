"""NVD 聚合：查重过滤——链接已登记为「已发送」则返回空串，否则返回整条 item 的 JSON（下游做卡片）。"""


def main(exists=None, item=None) -> dict:
    try:
        ok = False
        if isinstance(exists, bool):
            ok = exists
        elif isinstance(exists, dict):
            ok = bool(exists.get("exists"))
        elif isinstance(exists, list) and exists and isinstance(exists[0], dict):
            ok = bool(exists[0].get("exists"))
        if ok:
            return {"result": ""}
        return {"result": json.dumps(item, ensure_ascii=False)}
    except Exception:  # noqa: BLE001
        return {"result": ""}
