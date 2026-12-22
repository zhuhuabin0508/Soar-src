def main(query_result, current_url):
    # 打印调试信息（可在日志中查看）
    print(f"query_result: {query_result}")
    print(f"current_url: {current_url}")
    
    # 提取 records 列表
    records = []
    if isinstance(query_result, list) and len(query_result) > 0:
        # 取第一个元素（通常只有一个）
        first_item = query_result[0]
        if isinstance(first_item, dict) and "records" in first_item:
            records = first_item.get("records", [])
    
    # 判断 records 是否为空
    if records:  # 非空表示存在记录
        return {"result": ""}
    else:
        return {"result": current_url}