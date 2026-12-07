from typing import Any

HERMES_BUILTIN_TOOLS: list[dict[str, Any]] = [
    {
        "name": "check_whitelist",
        "description": "检查源 IP 是否命中内网白名单（10/172.16/192.168 网段视为可信内网，不触发处置）",
        "parameters_schema": [
            {"name": "ip", "type": "String", "required": True, "description": "待检查的 IPv4/IPv6 地址"},
        ],
        "code": (
            "async def run(**kwargs):\n"
            "    ip = kwargs.get('ip') or ''\n"
            "    whitelist_nets = [\n"
            "        ipaddress.ip_network('10.0.0.0/8'),\n"
            "        ipaddress.ip_network('172.16.0.0/12'),\n"
            "        ipaddress.ip_network('192.168.0.0/16'),\n"
            "    ]\n"
            "    try:\n"
            "        addr = ipaddress.ip_address(ip)\n"
            "    except ValueError:\n"
            "        return {'ip': ip, 'in_whitelist': False, 'error': '无效的 IP 地址'}\n"
            "    result = any(addr in net for net in whitelist_nets)\n"
            "    return {'ip': ip, 'in_whitelist': result}\n"
        ),
        "tool_type": "code",
        "category": "security",
        "enabled": True,
    },
    {
        "name": "get_asset_info",
        "description": "查询 IP 对应资产归属信息（部门/负责人/是否关键资产）。优先查询智能体勾选的知识库，未命中时返回 found=false（可转用威胁情报工具）",
        "parameters_schema": [
            {"name": "ip", "type": "String", "required": True, "description": "待查询的 IP 地址"},
        ],
        "code": (
            "async def run(**kwargs):\n"
            "    ip = kwargs.get('ip') or ''\n"
            "    # 优先查询智能体勾选的知识库（引擎注入 enabled_kbs / search_kb）\n"
            "    kb_ids = list(enabled_kbs or [])\n"
            "    if kb_ids:\n"
            "        # 查询知识库名称映射 + 分段数（供返回标注来源 + 跳过大库避免超时）\n"
            "        kb_names = {}\n"
            "        kb_seg_counts = {}\n"
            "        try:\n"
            "            db = SessionLocal()\n"
            "            try:\n"
            "                for kb in db.query(KnowledgeBase).all():\n"
            "                    kb_names[kb.id] = kb.name\n"
            "                from sqlalchemy import func as _func\n"
            "                rows = db.query(KnowledgeSegment.kb_id, _func.count()).filter(\n"
            "                    KnowledgeSegment.kb_id.in_(kb_ids)\n"
            "                ).group_by(KnowledgeSegment.kb_id).all()\n"
            "                kb_seg_counts = {r[0]: r[1] for r in rows}\n"
            "            finally:\n"
            "                db.close()\n"
            "        except Exception:\n"
            "            pass\n"
            "        # ===== 精确 IP 匹配（直接 LIKE 查询，毫秒级）=====\n"
            "        # BM25/向量检索对 IP 地址效果差且大库超时，精确匹配优先。\n"
            "        exact_matches = []\n"
            "        try:\n"
            "            db = SessionLocal()\n"
            "            try:\n"
            "                segs = db.query(KnowledgeSegment).filter(\n"
            "                    KnowledgeSegment.kb_id.in_(kb_ids),\n"
            "                    KnowledgeSegment.content.like('%' + ip + '%')\n"
            "                ).limit(20).all()\n"
            "                for seg in segs:\n"
            "                    exact_matches.append({\n"
            "                        'kb_id': seg.kb_id,\n"
            "                        'kb_name': kb_names.get(seg.kb_id, f'知识库-{seg.kb_id}'),\n"
            "                        'title': '',\n"
            "                        'content': seg.content,\n"
            "                        'score': 1.0,\n"
            "                        'exact_match': True,\n"
            "                    })\n"
            "            finally:\n"
            "                db.close()\n"
            "        except Exception:\n"
            "            pass\n"
            "        # 精确匹配命中 → 直接返回，跳过慢速 BM25（避免大库超时）\n"
            "        if exact_matches:\n"
            "            return {'ip': ip, 'found': True, 'source': 'knowledge_base', 'count': len(exact_matches), 'matches': exact_matches[:10]}\n"
            "        # ===== BM25 / 向量检索（仅在精确匹配未命中时执行）=====\n"
            "        # 跳过分段数 > 1000 的大库（jieba 分词 + BM25 计算耗时数秒，导致超时）\n"
            "        bm25_matches = []\n"
            "        for kb_id in kb_ids:\n"
            "            if kb_seg_counts.get(kb_id, 0) > 1000:\n"
            "                continue\n"
            "            try:\n"
            "                segs = await search_kb(kb_id, ip, top_k=5)\n"
            "            except Exception:\n"
            "                segs = []\n"
            "            for s in segs:\n"
            "                if (s.get('score') or 0) > 0.1:\n"
            "                    bm25_matches.append({\n"
            "                        'kb_id': kb_id,\n"
            "                        'kb_name': kb_names.get(kb_id, f'知识库-{kb_id}'),\n"
            "                        'title': s.get('title', ''),\n"
            "                        'content': s.get('content', ''),\n"
            "                        'score': round(s.get('score', 0), 3),\n"
            "                        'exact_match': False,\n"
            "                    })\n"
            "        # 合并 + 去重 + 排序\n"
            "        all_matches = exact_matches + bm25_matches\n"
            "        seen = set()\n"
            "        deduped = []\n"
            "        for m in all_matches:\n"
            "            key = (m.get('content', '') or '')[:100]\n"
            "            if key not in seen:\n"
            "                seen.add(key)\n"
            "                deduped.append(m)\n"
            "        deduped.sort(key=lambda x: x.get('score', 0), reverse=True)\n"
            "        if deduped:\n"
            "            return {'ip': ip, 'found': True, 'source': 'knowledge_base', 'count': len(deduped), 'matches': deduped[:10]}\n"
            "        return {'ip': ip, 'found': False, 'source': 'knowledge_base', 'message': '勾选的知识库中未找到该IP，建议使用威胁情报工具查询'}\n"
            "    # 无 agent 上下文（工具测试等）：回退全库查询\n"
            "    try:\n"
            "        return await get_asset_info(ip)\n"
            "    except Exception:\n"
            "        return {'ip': ip, 'found': False, 'message': '未找到该IP的资产信息'}\n"
        ),
        "tool_type": "code",
        "category": "security",
        "enabled": True,
    },
    {
        "name": "search_assets",
        "description": (
            "资产检索：按 IP/名称/标识/部门查询资产清单（全部资产类型，含未分类）。"
            "传入单个 IP 会匹配包含该 IP 的 CIDR/范围资产，"
            "并同时在资产发现（云主机/裸金属/网络资源/弹性IP/青藤主机）中精确检索该 IP，"
            "命中以「资产发现」分组返回；「资产发现」是资产发现数据，其余按资产类型分组的是资产清单数据，二者应分开展示；"
            "按名称/部门等文本查询时仅检索资产清单。"
            "支持逗号/分号/空白分隔批量查询（如 '1.2.3.4,5.6.7.8'），"
            "一次调用返回每个 IP 各自的命中——批量研判多个 IP 时必须合并为一次调用，不要逐个查询。"
            "用于研判时对比告警 IP 是否属于已知资产。"
            "检索覆盖全部资产类型，不按类型过滤；同一 IP 若出现在主机/网段/出口等多类下会全部返回。"
            "不同资产类型的字段集不同：资产清单记录的 extra_fields 携带该类型模板的自定义字段，"
            "资产发现记录按资源类型模板列全量返回（顶层「资产发现_字段说明」为英文字段名→中文列名对照）；"
            "展示时应以重点字段为前列，再按记录实际拥有的字段补充类型特有字段，不要硬套固定一套字段。"
        ),
        "parameters_schema": [
            {"name": "keyword", "type": "String", "required": False, "description": "IP/名称/标识/负责人；单个 IP 会做网段包含匹配并同步精确查询资产发现（云主机/裸金属/网络资源/弹性IP/青藤主机，青藤主机按连接 IP 等 IP 字段匹配）；支持逗号/分号/空白分隔批量查询多个 IP"},
            {"name": "ip", "type": "String", "required": False, "description": "待查询 IP（与 keyword 二选一，优先 keyword）"},
            {"name": "department", "type": "String", "required": False, "description": "按使用单位/部门精确筛选"},
            {"name": "type_code", "type": "String", "required": False, "description": "忽略；检索覆盖全部资产类型，同一 IP 跨类型全部返回"},
            {"name": "limit", "type": "Number", "required": False, "description": "非 IP 查询条数上限；按 IP 查询会跨类型返回全部命中"},
        ],
        "code": (
            "async def run(**kwargs):\n"
            "    keyword = (kwargs.get('keyword') or kwargs.get('ip') or '').strip()\n"
            "    department = (kwargs.get('department') or '').strip()\n"
            "    type_code = kwargs.get('type_code') or None\n"
            "    if type_code:\n"
            "        type_code = str(type_code).strip() or None\n"
            "    limit = int(kwargs.get('limit') or 20)\n"
            "    return await run_search_assets(\n"
            "        keyword=keyword, department=department,\n"
            "        type_code=type_code, limit=limit,\n"
            "    )\n"
        ),
        "tool_type": "code",
        "category": "security",
        "enabled": True,
    },
    {
        "name": "search_discovered_assets",
        "description": (
            "查询资产发现数据（综合运管平台爬取的云主机、裸金属、网络资源、弹性IP，"
            "以及青藤 API 同步的主机资产）。"
            "不查询资产清单。约数十万行，IP 与 CMDB ID 走精确匹配；"
            "实例名、部门走模糊匹配，关键词至少 2 个字。"
            "支持逗号/分号/空白分隔批量查询，一次调用返回每个目标各自的命中。"
            "resource_type 可空；为空时全部类型都查。"
            "青藤主机按连接 IP 等 IP 字段精确匹配。"
            "按 IP 查询已由 search_assets 覆盖（其会同时检索资产清单与资产发现），"
            "本工具主要用于按 CMDB ID、实例名、部门或指定资源类型检索资产发现数据。"
        ),
        "parameters_schema": [
            {"name": "keyword", "type": "String", "required": True, "description": "IP、CMDB ID、实例名或部门；支持逗号/分号/空白分隔批量查询"},
            {"name": "ip", "type": "String", "required": False, "description": "待查询 IP（与 keyword 二选一，优先 keyword）"},
            {"name": "resource_type", "type": "String", "required": False, "description": "cloud_host / bare_metal / e_government_network / elastic_ip / qingteng_host；空表示全部类型都查"},
            {"name": "limit", "type": "Number", "required": False, "description": "每一类返回条数上限，默认 10，最大 20"},
        ],
        "code": (
            "async def run(**kwargs):\n"
            "    keyword = (kwargs.get('keyword') or kwargs.get('ip') or '').strip()\n"
            "    resource_type = (kwargs.get('resource_type') or '').strip()\n"
            "    limit = int(kwargs.get('limit') or 10)\n"
            "    return await run_search_discovered_assets(\n"
            "        keyword=keyword,\n"
            "        resource_type=resource_type,\n"
            "        limit=limit,\n"
            "    )\n"
        ),
        "tool_type": "code",
        "category": "security",
        "enabled": True,
    },
    {
        "name": "search_department_assets",
        "description": (
            "查询部门资产台账（系统/子系统、资产名称、IP、部署环境、分类、"
            "运维责任部门/负责人、网络安全责任部门/安全负责人、云资源、网段）。"
            "仅只读检索，不改数据；结果自动按调用人所属组织范围过滤，"
            "跨部门数据不可见。用于研判资产归属、责任部门与安全负责人。"
            "keyword 模糊匹配系统名/子系统/资产名/IP/运维负责人/安全负责人/部门；"
            "org_node_id 可按组织节点筛选（自动包含下级，且不会超出调用人可见范围）。"
        ),
        "parameters_schema": [
            {"name": "keyword", "type": "String", "required": False, "description": "关键字：系统名/子系统/资产名/IP/运维负责人/安全负责人/部门"},
            {"name": "system_name", "type": "String", "required": False, "description": "按系统名称模糊筛选"},
            {"name": "ip", "type": "String", "required": False, "description": "按 IP 模糊筛选（支持 IP 片段）"},
            {"name": "deploy_env", "type": "String", "required": False, "description": "按部署环境精确筛选（如 生产/测试/开发）"},
            {"name": "category_l1", "type": "String", "required": False, "description": "按一级分类精确筛选"},
            {"name": "category_l2", "type": "String", "required": False, "description": "按二级分类精确筛选"},
            {"name": "cloud", "type": "String", "required": False, "description": "按云资源/云环境精确筛选"},
            {"name": "org_node_id", "type": "Number", "required": False, "description": "按组织节点筛选（包含全部下级；超出调用人范围时不返回数据）"},
            {"name": "limit", "type": "Number", "required": False, "description": "返回条数上限，默认 20，最大 50"},
        ],
        "code": (
            "async def run(**kwargs):\n"
            "    return await run_search_department_assets(\n"
            "        keyword=(kwargs.get('keyword') or '').strip(),\n"
            "        system_name=(kwargs.get('system_name') or '').strip(),\n"
            "        ip=(kwargs.get('ip') or '').strip(),\n"
            "        deploy_env=(kwargs.get('deploy_env') or '').strip(),\n"
            "        category_l1=(kwargs.get('category_l1') or '').strip(),\n"
            "        category_l2=(kwargs.get('category_l2') or '').strip(),\n"
            "        cloud=(kwargs.get('cloud') or '').strip(),\n"
            "        org_node_id=kwargs.get('org_node_id'),\n"
            "        limit=int(kwargs.get('limit') or 20),\n"
            "    )\n"
        ),
        "tool_type": "code",
        "category": "asset",
        "enabled": True,
    },
    {
        "name": "check_subnet",
        "description": "查询 IP 所在子网信息（/24 网段 + 网关地址）",
        "parameters_schema": [
            {"name": "ip", "type": "String", "required": True, "description": "待查询的 IP 地址"},
        ],
        "code": (
            "async def run(**kwargs):\n"
            "    ip = kwargs.get('ip') or ''\n"
            "    try:\n"
            "        network = ipaddress.ip_network(f'{ip}/24', strict=False)\n"
            "        network_segment = str(network)\n"
            "        gateway = str(network.network_address + 1)\n"
            "    except ValueError:\n"
            "        network_segment = 'unknown'\n"
            "        gateway = 'unknown'\n"
            "    return {\n"
            "        'ip': ip,\n"
            "        'network_segment': network_segment,\n"
            "        'gateway': gateway,\n"
            "    }\n"
        ),
        "tool_type": "code",
        "category": "security",
        "enabled": True,
    },
    {
        "name": "block_ip_on_firewall",
        "description": "在防火墙上下发 IP 封禁规则（幂等：重复封禁同一 IP 不会重复下发）",
        "parameters_schema": [
            {"name": "ip", "type": "String", "required": True, "description": "待封禁的 IP 地址"},
            {"name": "duration", "type": "String", "required": False, "description": "封禁时长（如 24h / 1h），默认 24h"},
            {"name": "reason", "type": "String", "required": False, "description": "封禁原因说明，默认 'auto block by SOAR'"},
        ],
        # 调用 tool_runner 注入的 block_ip_on_firewall（来自 app.devices.firewall）。
        # 沙箱无 __import__，不能在工具代码内 import；函数已注入命名空间，直接调用即可。
        "code": (
            "async def run(**kwargs):\n"
            "    ip = kwargs.get('ip', '')\n"
            "    duration = kwargs.get('duration', '24h')\n"
            "    reason = kwargs.get('reason', 'auto block by SOAR')\n"
            "    return await block_ip_on_firewall(ip, duration, reason)\n"
        ),
        "tool_type": "code",
        "category": "security",
        "enabled": True,
    },
    {
        "name": "read_document",
        "description": (
            "读取用户上传的文件内容（支持 Excel/xlsx、Word/docx、PDF、CSV、TXT、JSON、Markdown）。"
            "用户在对话中上传文件后，可调用此工具按文件名读取文件全部内容。"
            "传入 file_name 参数（用户上传时的原始文件名），返回文件文本或结构化数据。"
            "按扩展名自动识别格式并返回对应字段（Excel 返回 sheets、Word 返回 paragraphs、"
            "PDF 返回 pages/page_count，其余返回 content），无需按格式切换其他读取工具。"
        ),
        "parameters_schema": [
            {"name": "file_name", "type": "String", "required": True, "description": "要读取的文件名（用户上传时的原始名，如 报表.xlsx）"},
        ],
        "code": (
            "async def run(**kwargs):\n"
            "    file_name = kwargs.get('file_name') or ''\n"
            "    if not file_name:\n"
            "        return {'error': '请提供 file_name 参数（要读取的文件名）'}\n"
            "    return read_uploaded_file(file_name)\n"
        ),
        "tool_type": "code",
        "category": "file_operations",
        "enabled": True,
    },
    {
        "name": "generate_document",
        "description": (
            "生成文档文件并保存到智能体文件库，供用户下载。支持 Word(.docx)、Excel(.xlsx)、"
            "Markdown(.md)、PPT 演示文稿(.pptx)、PDF(.pdf)、HTML 报告(.html) 六种格式。"
            "正文统一用 Markdown 语法书写并自动转换为目标格式：#/##/### 标题、- 与 1. 列表、"
            "**粗体**、|竖线|表格、```围栏```代码块；"
            "xlsx 中每个表格转为独立工作表（表头加粗+冻结），文字写入「文档」表；"
            "pptx 按一/二级标题自动分页（首个一级标题作封面），表格超 10 行自动拆页；"
            "pdf 使用内置中文字体排版，表格跨页自动重复表头；"
            "html 输出内联样式的单文件报告（含目录、表格斑马纹、A4 打印样式，无外部资源）。"
            "docx 传 options.style='gb9704' 时按党政机关公文格式（GB/T 9704）排版："
            "主标题二号方正小标宋居中；一至四级标题「一、」「（一）」「1.」「（1）」自动识别，"
            "依次用三号黑体、三号楷体_GB2312、三号仿宋_GB2312、三号仿宋_GB2312；"
            "正文三号仿宋_GB2312；全文 28 磅固定行距、首行缩进 2 字符，A4 页边距上3.7/下3.5/左2.8/右2.6 厘米。"
            "当用户要求『生成/导出文档、写一份报告、整理成 Word/Excel/PPT/PDF/网页文件』时调用本工具，"
            "把要写入文档的数据、分析结论直接填充到 content 中（支持结合工具查询结果与上下文动态生成）。"
            "调用时必须同时提供 file_name 与 content 两个参数：file_name 为输出文件名（可不含扩展名），"
            "content 为完整的 Markdown 正文，严禁传空字符串占位；格式由 format 指定"
            "（如演示稿 format='pptx'、网页报告 format='html'）。"
            "明细行数很多（上百行）时不要试图一次写完：先用本工具写入标题、表头和首批数据行（≤50 行）生成文件，"
            "再用 append_document 工具按返回的 file_id 分批追加剩余行（每批 ≤50 行）。"
            "返回 {ok, file_name, file_id, file_type, file_size, download_url}，用户可在对话工具卡片或智能体文件库下载。"
            "调用示例：generate_document(file_name='资产风险分析报告', format='docx', content='# 概况\\n本期共发现 3 个风险。\\n\\n## 风险清单\\n| IP | 等级 |\\n| --- | --- |\\n| 1.1.1.1 | 高 |', options={'title': '周报', 'font_size': 12})"
        ),
        "parameters_schema": [
            {"name": "file_name", "type": "String", "required": True, "description": "输出文件名（必填，可不含扩展名，如 '资产分析报告' 或 '主机清单.xlsx'；非法字符会被自动清洗；缺省时按 options.title 或时间戳自动生成）"},
            {"name": "content", "type": "String", "required": True, "description": "文档正文（Markdown 语法，必填）：把要写入文档的数据、结论、表格直接填充进来；明细很多时先写表头+首批行，剩余行用 append_document 追加"},
            {"name": "format", "type": "String", "required": False, "description": "目标格式：docx / xlsx / md / pptx / pdf / html；不传时按 file_name 扩展名推断，无扩展名默认 docx"},
            {"name": "options", "type": "Object", "required": False, "description": "可选格式配置对象：{title: 文档大标题, subtitle: HTML 报告副标题, style: docx 版式（'gb9704' 为党政机关公文格式，默认普通文档）, body_font: 正文字体（docx，默认微软雅黑，gb9704 模式下忽略）, font_size: 正文字号（docx 默认11，pdf 默认10.5）, header_bold: 表头加粗（xlsx，默认true）, freeze_header: 冻结表头（xlsx，默认true）}"},
        ],
        "code": (
            "async def run(**kwargs):\n"
            "    # 参数名兼容：模型偶尔用 filename / fileName / name 等别名传文件名\n"
            "    file_name = (\n"
            "        kwargs.get('file_name') or kwargs.get('filename') or kwargs.get('fileName')\n"
            "        or kwargs.get('name') or ''\n"
            "    )\n"
            "    file_name = str(file_name).strip()\n"
            "    content = kwargs.get('content')\n"
            "    if content is None:\n"
            "        content = kwargs.get('body') or kwargs.get('markdown') or ''\n"
            "    content = str(content)\n"
            "    fmt = str(kwargs.get('format') or '').strip().lower()\n"
            "    options = kwargs.get('options') or None\n"
            "    # 未显式指定格式时按文件名扩展名推断，避免 '主机清单.xlsx' 被写成 .docx\n"
            "    if not fmt:\n"
            "        lower = file_name.lower()\n"
            "        if lower.endswith('.xlsx') or lower.endswith('.xls'):\n"
            "            fmt = 'xlsx'\n"
            "        elif lower.endswith('.md') or lower.endswith('.markdown'):\n"
            "            fmt = 'md'\n"
            "        elif lower.endswith('.pptx') or lower.endswith('.ppt'):\n"
            "            fmt = 'pptx'\n"
            "        elif lower.endswith('.pdf'):\n"
            "            fmt = 'pdf'\n"
            "        elif lower.endswith('.html') or lower.endswith('.htm'):\n"
            "            fmt = 'html'\n"
            "        else:\n"
            "            fmt = 'docx'\n"
            "    # 文件名缺失时自动补全：优先 options.title，其次时间戳，避免直接报参数错误\n"
            "    if not file_name:\n"
            "        title = ''\n"
            "        if isinstance(options, dict):\n"
            "            title = str(options.get('title') or '').strip()\n"
            "        if title:\n"
            "            file_name = title\n"
            "        else:\n"
            "            now = datetime.now()\n"
            "            # 沙箱未开放 __import__，strftime 内部会触发导入，改用 % 格式化\n"
            "            file_name = '文档_%04d%02d%02d_%02d%02d%02d' % (\n"
            "                now.year, now.month, now.day, now.hour, now.minute, now.second\n"
            "            )\n"
            "    if not content.strip():\n"
            "        return {\n"
            "            'error': 'content 参数为空：严禁传空字符串占位，必须把要写入文档的 Markdown 正文直接填入 content',\n"
            "            'hint': (\n"
            "                '若明细行数很多：先用本工具写入表头+前 50 行生成文件，'\n"
            "                '再用 append_document(file_id, content) 分批追加剩余数据行（每批 ≤50 行），'\n"
            "                '不要因为数据量大而传空 content 或只给示例'\n"
            "            ),\n"
            "        }\n"
            "    return save_document_as_agent_file(content, file_name, fmt, options)\n"
        ),
        "tool_type": "code",
        "category": "file_operations",
        "enabled": True,
    },
    {
        "name": "append_document",
        "description": (
            "向已生成的文档（generate_document 的输出文件）追加内容并重新渲染，用于分批生成大文档。"
            "适用场景：完整明细行数很多（如上百行）时，单次 generate_document 会因 content 过长而失败——"
            "正确做法是先 generate_document 写入标题、表头和首批数据行（≤50 行），再多次调用本工具追加剩余行（每批 ≤50 行），"
            "直到全部行写完。"
            "追加同一张表的数据行时：content 直接以 | 数据行 | 开头逐行追加，不要重复表头；"
            "要新开章节或新表时：先空一行，再加 #/## 标题或新表头。"
            "file_id 为 generate_document 返回的文件 ID。"
            "返回 {ok, file_id, file_name, file_type, file_size, appended_chars, total_chars, download_url}。"
            "调用示例：append_document(file_id=123, content='| 10.0.0.2 | 8.0 | 业务A |\\n| 10.0.0.3 | 5.7 | 业务B |')"
        ),
        "parameters_schema": [
            {"name": "file_id", "type": "Number", "required": True, "description": "目标文件 ID（generate_document 返回的 file_id，追加内容写入该文件）"},
            {"name": "content", "type": "String", "required": True, "description": "要追加的 Markdown 片段（必填）：延续表格时直接以 | 数据行 | 开头，不要重复表头"},
        ],
        "code": (
            "async def run(**kwargs):\n"
            "    file_id = kwargs.get('file_id') or kwargs.get('fileId')\n"
            "    content = kwargs.get('content')\n"
            "    if content is None:\n"
            "        content = kwargs.get('body') or ''\n"
            "    content = str(content)\n"
            "    if not content.strip():\n"
            "        return {\n"
            "            'error': '追加内容不能为空：请把要追加的 Markdown 片段（如后续数据行）直接填入 content',\n"
            "            'hint': '延续表格时直接以 | 数据行 | 开头逐行追加，不要重复表头，也不要传空字符串',\n"
            "        }\n"
            "    return append_document_as_agent_file(file_id, content)\n"
        ),
        "tool_type": "code",
        "category": "file_operations",
        "enabled": True,
    },
    {
        "name": "save_memory",
        "description": (
            "将一条键值对信息保存到智能体长期记忆中，供后续对话或 recall_memory 工具检索。"
            "适用于记住用户偏好、任务上下文、中间结果等。"
        ),
        "parameters_schema": [
            {"name": "key", "type": "String", "required": True, "description": "记忆键名（如 user_preference_color）"},
            {"name": "value", "type": "String", "required": True, "description": "记忆值（要记住的内容）"},
        ],
        "code": (
            "async def run(**kwargs):\n"
            "    key = kwargs.get('key') or ''\n"
            "    value = kwargs.get('value') or ''\n"
            "    if not key:\n"
            "        return {'error': '请提供 key 参数'}\n"
            "    return save_agent_memory(key, value)\n"
        ),
        "tool_type": "code",
        "category": "memory",
        "enabled": True,
    },
    {
        "name": "recall_memory",
        "description": (
            "从智能体长期记忆中检索之前保存的信息。传入 key 返回对应的值；"
            "不传 key 时列出所有已保存的记忆键。"
        ),
        "parameters_schema": [
            {"name": "key", "type": "String", "required": False, "description": "要检索的记忆键名（不传则列出所有键）"},
        ],
        "code": (
            "async def run(**kwargs):\n"
            "    key = kwargs.get('key') or ''\n"
            "    return recall_agent_memory(key)\n"
        ),
        "tool_type": "code",
        "category": "memory",
        "enabled": True,
    },
    {
        "name": "query_banned_ip",
        "description": (
            "查询某个 IP 是否已被封禁，返回其封禁状态、等级、时长、过期时间、违规次数等。"
            "在封禁工作流中应先调用此工具判断是否已封禁，避免重复处置。"
            "数据来自 BannedIP 表（封禁工作台与工单封禁同步写入，前端「已封禁 IP」页面展示）。"
        ),
        "parameters_schema": [
            {"name": "ip", "type": "String", "required": True, "description": "待查询的 IP 地址"},
        ],
        "code": (
            "async def run(**kwargs):\n"
            "    ip = kwargs.get('ip') or ''\n"
            "    if not ip:\n"
            "        return {'error': '请提供 ip 参数'}\n"
            "    db = SessionLocal()\n"
            "    try:\n"
            "        record = db.query(BannedIP).filter(BannedIP.ip == ip).first()\n"
            "        if record is None:\n"
            "            return {'ip': ip, 'banned': False, 'message': '该 IP 未被封禁'}\n"
            "        # 自动检查是否过期：active 且已过 expired_at 视为 expired\n"
            "        # 北京时间（UTC+8）：数据库内统一存北京时间，与前端显示一致\n"
            "        now = datetime.utcnow() + timedelta(hours=8)\n"
            "        is_active = record.status == 'active' and record.expired_at > now\n"
            "        if record.status == 'active' and record.expired_at <= now:\n"
            "            record.status = 'expired'\n"
            "            db.commit()\n"
            "        return {\n"
            "            'ip': ip,\n"
            "            'banned': is_active,\n"
            "            'ban_level': record.ban_level,\n"
            "            'ban_duration': record.ban_duration,\n"
            "            'expired_at': record.expired_at.isoformat() if record.expired_at else None,\n"
            "            'region': record.region,\n"
            "            'violation_count': record.violation_count,\n"
            "            'reason': record.reason,\n"
            "            'status': record.status,\n"
            "            'created_at': record.created_at.isoformat() if record.created_at else None,\n"
            "        }\n"
            "    finally:\n"
            "        db.close()\n"
        ),
        "tool_type": "code",
        "category": "security",
        "enabled": True,
    },
    {
        "name": "calculate_ban_duration",
        "description": (
            "依据地域（深圳/国内非深圳/境外）与违规次数，按规则矩阵计算封禁等级与时长。"
            "规则：深圳[首次3天/二次7天/三次30天]；国内非深圳[首次7天/二次30天/三次365天]；"
            "境外[首次30天/二次365天/三次永久]。确认为 C2服务器/勒索软件通信/APT攻击时直接永久封禁。"
            "返回等级、时长、是否永久、过期时间，供封禁处置决策使用。"
        ),
        "parameters_schema": [
            {"name": "region", "type": "String", "required": True, "description": "IP 归属地（含'深圳'/'中国'/'境外'等关键字，用于地域分类）"},
            {"name": "violation_count", "type": "Number", "required": True, "description": "历史违规次数（0=首次，1=二次，≥2=三次及以上，来自 query_banned_ip）"},
            {"name": "tags", "type": "Array", "required": False, "description": "威胁情报标签列表（含 C2/勒索/APT 时触发永久封禁）"},
        ],
        "code": (
            "async def run(**kwargs):\n"
            "    region = (kwargs.get('region') or '').strip()\n"
            "    violation_count = int(kwargs.get('violation_count') or 0)\n"
            "    raw_tags = kwargs.get('tags') or []\n"
            "    tags = [str(t).lower() for t in raw_tags] if isinstance(raw_tags, list) else [str(raw_tags).lower()]\n"
            "    DAY = 86400\n"
            "    # 地域分类：深圳 / 国内（非深圳）/ 境外\n"
            "    if '深圳' in region or 'shenzhen' in region.lower():\n"
            "        area = 'shenzhen'\n"
            "    elif '境外' in region or '海外' in region or '国外' in region or 'foreign' in region.lower() or 'overseas' in region.lower():\n"
            "        area = 'overseas'\n"
            "    elif '中国' in region or '国内' in region or 'china' in region.lower() or '北京' in region or '上海' in region or '广东' in region:\n"
            "        area = 'domestic'\n"
            "    else:\n"
            "        area = 'overseas'  # 无法判断地域时按境外从严\n"
            "    # 违规次数分级：0=首次, 1=二次, >=2=三次及以上\n"
            "    if violation_count <= 0:\n"
            "        offense = 1\n"
            "    elif violation_count == 1:\n"
            "        offense = 2\n"
            "    else:\n"
            "        offense = 3\n"
            "    # 封禁时长矩阵（秒）：[首次, 二次, 三次及以上]\n"
            "    MATRIX = {\n"
            "        'shenzhen': [3 * DAY, 7 * DAY, 30 * DAY],\n"
            "        'domestic': [7 * DAY, 30 * DAY, 365 * DAY],\n"
            "        'overseas': [30 * DAY, 365 * DAY, 0],\n"
            "    }\n"
            "    duration = MATRIX[area][offense - 1]\n"
            "    # 高危标签：C2 / 勒索 / APT → 永久（无论地域）\n"
            "    is_high_risk = any(('c2' in t or 'ransom' in t or 'apt' in t or '勒索' in t) for t in tags)\n"
            "    is_permanent = False\n"
            "    if is_high_risk:\n"
            "        is_permanent = True\n"
            "    elif area == 'overseas' and offense >= 3:\n"
            "        is_permanent = True\n"
            "    if is_permanent:\n"
            "        duration = 0\n"
            "        level = 'serious'\n"
            "        desc = '永久'\n"
            "        expired_at = '9999-12-31T23:59:59'\n"
            "    else:\n"
            "        expired_at = (datetime.utcnow() + timedelta(hours=8, seconds=duration)).isoformat()\n"
            "        if duration <= DAY:\n"
            "            level = 'low'\n"
            "        elif duration <= 7 * DAY:\n"
            "            level = 'medium'\n"
            "        elif duration <= 30 * DAY:\n"
            "            level = 'high'\n"
            "        else:\n"
            "            level = 'serious'\n"
            "        def _humanize(sec):\n"
            "            if sec >= DAY:\n"
            "                return f'{sec // DAY} 天'\n"
            "            if sec >= 3600:\n"
            "                return f'{sec // 3600} 小时'\n"
            "            return f'{sec // 60} 分钟'\n"
            "        desc = _humanize(duration)\n"
            "    return {\n"
            "        'ban_level': level,\n"
            "        'ban_duration': duration,\n"
            "        'is_permanent': is_permanent,\n"
            "        'ban_duration_desc': desc,\n"
            "        'expired_at': expired_at,\n"
            "        'area': area,\n"
            "        'offense': offense,\n"
            "        'violation_count': violation_count,\n"
            "    }\n"
        ),
        "tool_type": "code",
        "category": "security",
        "enabled": True,
    },
    # ===== 资产管理智能体专用工具（category='asset'） =====
    # 依赖沙箱注入：current_agent_id / Asset / SessionLocal / KnowledgeBase / KnowledgeSegment / enabled_kbs
    # 注意：沙箱禁止 import / setattr / getattr，故用直接属性赋值 + SQLAlchemy | 运算符构造 OR 条件
    {
        "name": "discover_new_kbs",
        "description": (
            "发现当前资产智能体已勾选但尚未梳理到资产表的知识库。"
            "用于智能体主动检查是否有新增知识库需要录入资产。"
            "返回 discovered 列表（每个元素含 kb_id/kb_name），count 为新发现的数量。"
        ),
        "parameters_schema": [],
        "code": (
            "async def run(**kwargs):\n"
            "    agent_id = current_agent_id\n"
            "    if not agent_id:\n"
            "        return {'error': '未找到当前智能体上下文（current_agent_id 为空），无法确定资产作用域'}\n"
            "    kb_ids = list(enabled_kbs or [])\n"
            "    if not kb_ids:\n"
            "        return {'discovered': [], 'count': 0, 'message': '当前智能体未勾选任何知识库，请先在智能体配置中勾选知识库'}\n"
            "    db = SessionLocal()\n"
            "    try:\n"
            "        ingested_rows = db.query(Asset.kb_id).filter(\n"
            "            Asset.agent_id == agent_id,\n"
            "            Asset.kb_id.in_(kb_ids),\n"
            "        ).distinct().all()\n"
            "        ingested_kb_ids = set(r[0] for r in ingested_rows)\n"
            "        kbs = db.query(KnowledgeBase).filter(KnowledgeBase.id.in_(kb_ids)).all()\n"
            "        kb_name_map = {kb.id: kb.name for kb in kbs}\n"
            "        new_kbs = []\n"
            "        for kb_id in kb_ids:\n"
            "            if kb_id not in ingested_kb_ids:\n"
            "                new_kbs.append({\n"
            "                    'kb_id': kb_id,\n"
            "                    'kb_name': kb_name_map.get(kb_id, '知识库-' + str(kb_id)),\n"
            "                })\n"
            "        return {\n"
            "            'agent_id': agent_id,\n"
            "            'enabled_kbs': kb_ids,\n"
            "            'ingested_kbs': sorted(ingested_kb_ids),\n"
            "            'discovered': new_kbs,\n"
            "            'count': len(new_kbs),\n"
            "            'message': '发现 ' + str(len(new_kbs)) + ' 个尚未梳理的知识库' if new_kbs else '所有勾选的知识库均已梳理到资产表',\n"
            "        }\n"
            "    except Exception as exc:\n"
            "        return {'error': '发现新知识库失败: ' + str(exc)}\n"
            "    finally:\n"
            "        db.close()\n"
        ),
        "tool_type": "code",
        "category": "asset",
        "enabled": True,
    },
    {
        "name": "fetch_kb_content",
        "description": (
            "拉取指定知识库的分段文本内容，供智能体梳理资产信息。"
            "返回 segments 列表（每个元素含 id/seq/content）。"
            "支持分页：用 limit 控制每批拉取数量（建议 30），用 offset 控制起始位置（从 0 开始）。"
            "当 truncated=true 时表示还有更多分段，需增大 offset 继续拉取。"
            "建议梳理流程：先 discover_new_kbs 发现新知识库，再用本工具分批拉取内容（limit=30），"
            "每批提取资产信息调用 add_asset 录入，然后增大 offset 拉取下一批。"
        ),
        "parameters_schema": [
            {"name": "kb_id", "type": "Number", "required": True, "description": "知识库 ID"},
            {"name": "limit", "type": "Number", "required": False, "description": "每批最多拉取的分段数，建议 30，默认 30，最大 500"},
            {"name": "offset", "type": "Number", "required": False, "description": "分页偏移量（从第几条开始），默认 0。拉取下一批时设为 offset+limit"},
        ],
        "code": (
            "async def run(**kwargs):\n"
            "    kb_id = kwargs.get('kb_id')\n"
            "    if not kb_id:\n"
            "        return {'error': '请提供 kb_id 参数指定要拉取的知识库'}\n"
            "    kb_id = int(kb_id)\n"
            "    limit = int(kwargs.get('limit') or 30)\n"
            "    if limit < 1:\n"
            "        limit = 1\n"
            "    if limit > 500:\n"
            "        limit = 500\n"
            "    offset = int(kwargs.get('offset') or 0)\n"
            "    if offset < 0:\n"
            "        offset = 0\n"
            "    db = SessionLocal()\n"
            "    try:\n"
            "        kb = db.query(KnowledgeBase).filter(KnowledgeBase.id == kb_id).first()\n"
            "        if not kb:\n"
            "            return {'error': '知识库不存在: ' + str(kb_id)}\n"
            "        query = db.query(KnowledgeSegment).filter(\n"
            "            KnowledgeSegment.kb_id == kb_id\n"
            "        ).order_by(KnowledgeSegment.id)\n"
            "        # 先查总数，供智能体判断是否需要继续翻页\n"
            "        total = query.count()\n"
            "        segs = query.offset(offset).limit(limit).all()\n"
            "        segments = []\n"
            "        for s in segs:\n"
            "            segments.append({\n"
            "                'id': s.id,\n"
            "                'seq': s.seq,\n"
            "                'content': s.content or '',\n"
            "            })\n"
            "        return {\n"
            "            'kb_id': kb_id,\n"
            "            'kb_name': kb.name,\n"
            "            'total_segments': total,\n"
            "            'segment_count': len(segments),\n"
            "            'offset': offset,\n"
            "            'limit': limit,\n"
            "            'has_more': (offset + len(segments)) < total,\n"
            "            'next_offset': offset + len(segments) if (offset + len(segs)) < total else None,\n"
            "            'segments': segments,\n"
            "        }\n"
            "    except Exception as exc:\n"
            "        return {'error': '拉取知识库内容失败: ' + str(exc)}\n"
            "    finally:\n"
            "        db.close()\n"
        ),
        "tool_type": "code",
        "category": "asset",
        "enabled": True,
    },
    {
        "name": "query_asset",
        "description": (
            "查询当前资产智能体资产表中是否已存在某资产。"
            "支持按 identifier（唯一标识）/ ip / name / keyword（模糊匹配 identifier+name+ip+owner）查询。"
            "返回 found/count/assets 列表。用于对话录入资产前判断是新增还是更新。"
        ),
        "parameters_schema": [
            {"name": "identifier", "type": "String", "required": False, "description": "资产唯一标识（精确匹配，如 IP/主机名/工号）"},
            {"name": "ip", "type": "String", "required": False, "description": "按 IP 地址精确匹配"},
            {"name": "name", "type": "String", "required": False, "description": "按资产名称模糊匹配"},
            {"name": "keyword", "type": "String", "required": False, "description": "关键词模糊匹配 identifier/name/ip/owner"},
            {"name": "limit", "type": "Number", "required": False, "description": "返回上限，默认 20，最大 100"},
        ],
        "code": (
            "async def run(**kwargs):\n"
            "    agent_id = current_agent_id\n"
            "    if not agent_id:\n"
            "        return {'error': '未找到当前智能体上下文'}\n"
            "    scope = get_asset_scope()\n"
            "    if scope.get('error'):\n"
            "        return {'found': False, 'count': 0, 'assets': [], 'error': scope['error']}\n"
            "    identifier = (kwargs.get('identifier') or '').strip()\n"
            "    ip = (kwargs.get('ip') or '').strip()\n"
            "    name = (kwargs.get('name') or '').strip()\n"
            "    keyword = (kwargs.get('keyword') or '').strip()\n"
            "    limit = int(kwargs.get('limit') or 20)\n"
            "    if limit < 1:\n"
            "        limit = 1\n"
            "    if limit > 100:\n"
            "        limit = 100\n"
            "    db = SessionLocal()\n"
            "    try:\n"
            "        q = db.query(Asset).filter(Asset.agent_id == agent_id)\n"
            "        if not scope.get('all'):\n"
            "            if not scope.get('node_ids'):\n"
            "                return {'found': False, 'count': 0, 'assets': [],\n"
            "                        'scope': {'user_id': scope.get('user_id'), 'all': False,\n"
            "                                  'node_ids': [], 'roles': scope.get('roles') or []}}\n"
            "            q = q.filter(Asset.org_node_id.in_(scope['node_ids']))\n"
            "        if identifier:\n"
            "            q = q.filter(Asset.identifier == identifier)\n"
            "        elif ip:\n"
            "            q = q.filter(Asset.ip == ip)\n"
            "        elif name:\n"
            "            q = q.filter(Asset.name.like('%' + name + '%'))\n"
            "        elif keyword:\n"
            "            q = q.filter(\n"
            "                Asset.identifier.like('%' + keyword + '%') |\n"
            "                Asset.name.like('%' + keyword + '%') |\n"
            "                Asset.ip.like('%' + keyword + '%') |\n"
            "                Asset.owner.like('%' + keyword + '%')\n"
            "            )\n"
            "        else:\n"
            "            return {'error': '请提供 identifier / ip / name / keyword 之一作为查询条件'}\n"
            "        rows = q.limit(limit).all()\n"
            "        assets = []\n"
            "        for a in rows:\n"
            "            assets.append({\n"
            "                'id': a.id, 'kb_id': a.kb_id, 'kb_name': a.kb_name,\n"
            "                'identifier': a.identifier, 'identifier_type': a.identifier_type,\n"
            "                'name': a.name, 'asset_type': a.asset_type, 'department': a.department,\n"
            "                'owner': a.owner, 'location': a.location, 'ip': a.ip,\n"
            "                'org_node_id': a.org_node_id,\n"
            "                'org_name': (scope.get('org_names') or {}).get(a.org_node_id),\n"
            "                'criticality': a.criticality, 'extra_fields': a.extra_fields or {},\n"
            "                'source': a.source, 'raw_content': a.raw_content or '',\n"
            "                'created_at': str(a.created_at) if a.created_at else '',\n"
            "                'updated_at': str(a.updated_at) if a.updated_at else '',\n"
            "            })\n"
            "        return {\n"
            "            'agent_id': agent_id,\n"
            "            'found': len(assets) > 0,\n"
            "            'count': len(assets),\n"
            "            'assets': assets,\n"
            "            'scope': {'user_id': scope.get('user_id'), 'all': scope.get('all'),\n"
            "                      'node_ids': scope.get('node_ids'),\n"
            "                      'roles': scope.get('roles') or []},\n"
            "        }\n"
            "    except Exception as exc:\n"
            "        return {'error': '查询资产失败: ' + str(exc)}\n"
            "    finally:\n"
            "        db.close()\n"
        ),
        "tool_type": "code",
        "category": "asset",
        "enabled": True,
    },
    {
        "name": "add_asset",
        "description": (
            "向当前资产智能体的资产表新增一条资产记录。"
            "若 identifier 已存在则拒绝新增（返回 action=exists），提示改用 update_asset。"
            "extra_fields 接收 JSON 对象，存储知识库中特有但标准字段未覆盖的属性（灵活字段）。"
            "录入来源：对话录入用 source=agent_add，KB 梳理用 source=kb_ingest。"
        ),
        "parameters_schema": [
            {"name": "identifier", "type": "String", "required": True, "description": "资产唯一标识（IP/主机名/工号/资产编号等，由智能体判断）"},
            {"name": "identifier_type", "type": "String", "required": False, "description": "标识类型：ip/hostname/asset_name/employee_id/mac/custom，默认 custom"},
            {"name": "name", "type": "String", "required": False, "description": "资产名称（展示用）"},
            {"name": "asset_type", "type": "String", "required": False, "description": "资产类型：服务器/工作站/网络设备/应用/账号等"},
            {"name": "department", "type": "String", "required": False, "description": "归属部门"},
            {"name": "owner", "type": "String", "required": False, "description": "负责人"},
            {"name": "location", "type": "String", "required": False, "description": "物理位置"},
            {"name": "ip", "type": "String", "required": False, "description": "IP 地址（支持 IPv4/IPv6、CIDR、范围、末段通配、多值；不接受主机名/待定/N/A 等文本）"},
            {"name": "criticality", "type": "String", "required": False, "description": "重要性：low/medium/high/critical，默认 medium"},
            {"name": "kb_id", "type": "Number", "required": False, "description": "来源知识库 ID（对话录入可不传）"},
            {"name": "kb_name", "type": "String", "required": False, "description": "来源知识库名称"},
            {"name": "source", "type": "String", "required": False, "description": "来源：agent_add（对话录入）/ kb_ingest（KB 梳理）/ manual（手动），默认 agent_add"},
            {"name": "raw_content", "type": "String", "required": False, "description": "LLM 提取时的原始 KB 片段（溯源审计）"},
            {"name": "extra_fields", "type": "Object", "required": False, "description": "灵活字段（JSON 对象），存储标准字段未覆盖的属性"},
        ],
        "code": (
            "async def run(**kwargs):\n"
            "    agent_id = current_agent_id\n"
            "    if not agent_id:\n"
            "        return {'error': '未找到当前智能体上下文'}\n"
            "    identifier = (kwargs.get('identifier') or '').strip()\n"
            "    if not identifier:\n"
            "        return {'error': '请提供 identifier 参数（资产唯一标识，如 IP/主机名/工号/资产编号）'}\n"
            "    identifier_type = (kwargs.get('identifier_type') or 'custom').strip()\n"
            "    extra = kwargs.get('extra_fields')\n"
            "    if not isinstance(extra, dict):\n"
            "        extra = {}\n"
            "    # 写入前硬拦截：ip / identifier(type=ip) / extra_fields 中的 IP 类字段\n"
            "    # 统一按平台规则校验（IPv4/IPv6/CIDR/范围/通配/多值，拒绝主机名等文本）。\n"
            "    # 沙箱禁止 import，校验函数由 tool_runner 注入命名空间。\n"
            "    ip_value = (kwargs.get('ip') or '').strip()\n"
            "    try:\n"
            "        if ip_value:\n"
            "            ip_value = validate_ip_expression(ip_value, 'IP')\n"
            "        if identifier_type == 'ip':\n"
            "            identifier = validate_ip_expression(identifier, 'identifier', allow_multi=False)\n"
            "        extra = validate_extra_ip_fields(extra)\n"
            "    except IPValidationError as exc:\n"
            "        return {'ok': False, 'error': 'IP 格式不合法: ' + str(exc)}\n"
            "    write = resolve_asset_write_node_id()\n"
            "    if write.get('error'):\n"
            "        return {'ok': False, 'error': write['error']}\n"
            "    db = SessionLocal()\n"
            "    try:\n"
            "        existing = db.query(Asset).filter(\n"
            "            Asset.agent_id == agent_id,\n"
            "            Asset.identifier == identifier,\n"
            "            Asset.org_node_id == write['node_id'],\n"
            "        ).first()\n"
            "        if existing:\n"
            "            return {\n"
            "                'ok': False,\n"
            "                'action': 'exists',\n"
            "                'message': '资产已存在（identifier=' + identifier + '，id=' + str(existing.id) + '），如需修改请改用 update_asset 工具',\n"
            "                'existing_id': existing.id,\n"
            "            }\n"
            "        record = Asset(\n"
            "            agent_id=agent_id,\n"
            "            org_node_id=write['node_id'],\n"
            "            identifier=identifier,\n"
            "            identifier_type=identifier_type,\n"
            "            kb_id=int(kwargs.get('kb_id') or 0),\n"
            "            kb_name=(kwargs.get('kb_name') or '').strip(),\n"
            "            name=(kwargs.get('name') or '').strip(),\n"
            "            asset_type=(kwargs.get('asset_type') or '').strip(),\n"
            "            department=(kwargs.get('department') or '').strip(),\n"
            "            owner=(kwargs.get('owner') or '').strip(),\n"
            "            location=(kwargs.get('location') or '').strip(),\n"
            "            ip=ip_value,\n"
            "            criticality=(kwargs.get('criticality') or 'medium').strip(),\n"
            "            source=(kwargs.get('source') or 'agent_add').strip(),\n"
            "            raw_content=kwargs.get('raw_content') or '',\n"
            "            extra_fields=extra,\n"
            "        )\n"
            "        db.add(record)\n"
            "        db.commit()\n"
            "        db.refresh(record)\n"
            "        return {\n"
            "            'ok': True,\n"
            "            'action': 'created',\n"
            "            'asset_id': record.id,\n"
            "            'org_node_id': record.org_node_id,\n"
            "            'org_name': write.get('org_name'),\n"
            "            'identifier': identifier,\n"
            "            'message': '资产已新增: ' + identifier,\n"
            "        }\n"
            "    except Exception as exc:\n"
            "        db.rollback()\n"
            "        return {'error': '新增资产失败: ' + str(exc)}\n"
            "    finally:\n"
            "        db.close()\n"
        ),
        "tool_type": "code",
        "category": "asset",
        "enabled": True,
    },
    {
        "name": "update_asset",
        "description": (
            "更新当前资产智能体资产表中已存在的资产记录（按 identifier 定位）。"
            "若 identifier 不存在则返回 action=not_found，提示改用 add_asset。"
            "extra_fields 传入的键值会与已有 extra_fields 合并（不覆盖整个对象）。"
            "仅更新传入的非空字段，未传字段保持不变。"
        ),
        "parameters_schema": [
            {"name": "identifier", "type": "String", "required": True, "description": "要更新的资产唯一标识（定位记录）"},
            {"name": "name", "type": "String", "required": False, "description": "资产名称"},
            {"name": "asset_type", "type": "String", "required": False, "description": "资产类型"},
            {"name": "department", "type": "String", "required": False, "description": "归属部门"},
            {"name": "owner", "type": "String", "required": False, "description": "负责人"},
            {"name": "location", "type": "String", "required": False, "description": "物理位置"},
            {"name": "ip", "type": "String", "required": False, "description": "IP 地址（支持 IPv4/IPv6、CIDR、范围、末段通配、多值；不接受主机名/待定/N/A 等文本）"},
            {"name": "criticality", "type": "String", "required": False, "description": "重要性：low/medium/high/critical"},
            {"name": "identifier_type", "type": "String", "required": False, "description": "标识类型"},
            {"name": "kb_id", "type": "Number", "required": False, "description": "来源知识库 ID"},
            {"name": "kb_name", "type": "String", "required": False, "description": "来源知识库名称"},
            {"name": "raw_content", "type": "String", "required": False, "description": "原始 KB 片段"},
            {"name": "extra_fields", "type": "Object", "required": False, "description": "灵活字段（JSON 对象），与已有 extra_fields 合并"},
        ],
        "code": (
            "async def run(**kwargs):\n"
            "    agent_id = current_agent_id\n"
            "    if not agent_id:\n"
            "        return {'error': '未找到当前智能体上下文'}\n"
            "    identifier = (kwargs.get('identifier') or '').strip()\n"
            "    if not identifier:\n"
            "        return {'error': '请提供 identifier 参数定位要更新的资产'}\n"
            "    scope = get_asset_scope()\n"
            "    if scope.get('error'):\n"
            "        return {'ok': False, 'error': scope['error']}\n"
            "    # 写入前硬拦截：ip 与 extra_fields 中的 IP 类字段按统一规则校验\n"
            "    # （沙箱禁止 import，校验函数由 tool_runner 注入命名空间）\n"
            "    ip_value = kwargs.get('ip')\n"
            "    if ip_value is not None and str(ip_value).strip():\n"
            "        try:\n"
            "            ip_value = validate_ip_expression(ip_value, 'IP')\n"
            "        except IPValidationError as exc:\n"
            "            return {'ok': False, 'error': 'IP 格式不合法: ' + str(exc)}\n"
            "    extra = kwargs.get('extra_fields')\n"
            "    if isinstance(extra, dict) and extra:\n"
            "        try:\n"
            "            extra = validate_extra_ip_fields(extra)\n"
            "        except IPValidationError as exc:\n"
            "            return {'ok': False, 'error': 'IP 格式不合法: ' + str(exc)}\n"
            "    db = SessionLocal()\n"
            "    try:\n"
            "        q = db.query(Asset).filter(\n"
            "            Asset.agent_id == agent_id,\n"
            "            Asset.identifier == identifier,\n"
            "        )\n"
            "        if not scope.get('all'):\n"
            "            if not scope.get('node_ids'):\n"
            "                return {\n"
            "                    'ok': False,\n"
            "                    'action': 'not_found',\n"
            "                    'message': '未找到资产（identifier=' + identifier + '），如需新建请改用 add_asset 工具',\n"
            "                    'scope': {'user_id': scope.get('user_id'), 'all': False,\n"
            "                              'node_ids': [], 'roles': scope.get('roles') or []},\n"
            "                }\n"
            "            q = q.filter(Asset.org_node_id.in_(scope['node_ids']))\n"
            "        record = q.first()\n"
            "        if not record:\n"
            "            return {\n"
            "                'ok': False,\n"
            "                'action': 'not_found',\n"
            "                'message': '未找到资产（identifier=' + identifier + '），如需新建请改用 add_asset 工具',\n"
            "            }\n"
            "        changed = []\n"
            "        v = kwargs.get('name')\n"
            "        if v is not None and str(v).strip():\n"
            "            record.name = v; changed.append('name')\n"
            "        v = kwargs.get('asset_type')\n"
            "        if v is not None and str(v).strip():\n"
            "            record.asset_type = v; changed.append('asset_type')\n"
            "        v = kwargs.get('department')\n"
            "        if v is not None and str(v).strip():\n"
            "            record.department = v; changed.append('department')\n"
            "        v = kwargs.get('owner')\n"
            "        if v is not None and str(v).strip():\n"
            "            record.owner = v; changed.append('owner')\n"
            "        v = kwargs.get('location')\n"
            "        if v is not None and str(v).strip():\n"
            "            record.location = v; changed.append('location')\n"
            "        v = kwargs.get('ip')\n"
            "        if v is not None and str(v).strip():\n"
            "            record.ip = ip_value; changed.append('ip')\n"
            "        v = kwargs.get('criticality')\n"
            "        if v is not None and str(v).strip():\n"
            "            record.criticality = v; changed.append('criticality')\n"
            "        v = kwargs.get('identifier_type')\n"
            "        if v is not None and str(v).strip():\n"
            "            record.identifier_type = v; changed.append('identifier_type')\n"
            "        v = kwargs.get('kb_name')\n"
            "        if v is not None and str(v).strip():\n"
            "            record.kb_name = v; changed.append('kb_name')\n"
            "        v = kwargs.get('kb_id')\n"
            "        if v is not None and v:\n"
            "            record.kb_id = int(v); changed.append('kb_id')\n"
            "        v = kwargs.get('raw_content')\n"
            "        if v is not None and str(v).strip():\n"
            "            record.raw_content = v; changed.append('raw_content')\n"
            "        extra = kwargs.get('extra_fields')\n"
            "        if isinstance(extra, dict) and extra:\n"
            "            cur = dict(record.extra_fields or {})\n"
            "            cur.update(extra)\n"
            "            record.extra_fields = cur\n"
            "            changed.append('extra_fields')\n"
            "        db.commit()\n"
            "        db.refresh(record)\n"
            "        msg = '资产已更新: ' + identifier\n"
            "        if changed:\n"
            "            msg = msg + '（变更字段: ' + ', '.join(changed) + '）'\n"
            "        return {\n"
            "            'ok': True,\n"
            "            'action': 'updated',\n"
            "            'asset_id': record.id,\n"
            "            'identifier': identifier,\n"
            "            'org_node_id': record.org_node_id,\n"
            "            'org_name': (scope.get('org_names') or {}).get(record.org_node_id),\n"
            "            'changed_fields': changed,\n"
            "            'message': msg,\n"
            "        }\n"
            "    except Exception as exc:\n"
            "        db.rollback()\n"
            "        return {'error': '更新资产失败: ' + str(exc)}\n"
            "    finally:\n"
            "        db.close()\n"
        ),
        "tool_type": "code",
        "category": "asset",
        "enabled": True,
    },
    {
        "name": "list_assets",
        "description": (
            "列出当前资产智能体的全部资产（分页+筛选）。"
            "支持按 kb_id / asset_type / department / criticality 精确筛选，"
            "以及 keyword 模糊匹配 identifier/name/ip/owner。"
            "返回 total/count/assets 列表，按 id 倒序排列。"
        ),
        "parameters_schema": [
            {"name": "keyword", "type": "String", "required": False, "description": "模糊匹配关键词（identifier/name/ip/owner）"},
            {"name": "kb_id", "type": "Number", "required": False, "description": "按来源知识库筛选"},
            {"name": "asset_type", "type": "String", "required": False, "description": "按资产类型筛选"},
            {"name": "department", "type": "String", "required": False, "description": "按部门筛选"},
            {"name": "criticality", "type": "String", "required": False, "description": "按重要性筛选：low/medium/high/critical"},
            {"name": "page", "type": "Number", "required": False, "description": "页码，默认 1"},
            {"name": "page_size", "type": "Number", "required": False, "description": "每页条数，默认 20，最大 100"},
        ],
        "code": (
            "async def run(**kwargs):\n"
            "    agent_id = current_agent_id\n"
            "    if not agent_id:\n"
            "        return {'error': '未找到当前智能体上下文'}\n"
            "    scope = get_asset_scope()\n"
            "    if scope.get('error'):\n"
            "        return {'total': 0, 'count': 0, 'assets': [], 'error': scope['error']}\n"
            "    keyword = (kwargs.get('keyword') or '').strip()\n"
            "    kb_id = kwargs.get('kb_id')\n"
            "    asset_type = (kwargs.get('asset_type') or '').strip()\n"
            "    department = (kwargs.get('department') or '').strip()\n"
            "    criticality = (kwargs.get('criticality') or '').strip()\n"
            "    page = int(kwargs.get('page') or 1)\n"
            "    if page < 1:\n"
            "        page = 1\n"
            "    page_size = int(kwargs.get('page_size') or 20)\n"
            "    if page_size < 1:\n"
            "        page_size = 1\n"
            "    if page_size > 100:\n"
            "        page_size = 100\n"
            "    db = SessionLocal()\n"
            "    try:\n"
            "        q = db.query(Asset).filter(Asset.agent_id == agent_id)\n"
            "        if not scope.get('all'):\n"
            "            if not scope.get('node_ids'):\n"
            "                return {'total': 0, 'count': 0, 'assets': [],\n"
            "                        'scope': {'user_id': scope.get('user_id'), 'all': False,\n"
            "                                  'node_ids': [], 'roles': scope.get('roles') or []}}\n"
            "            q = q.filter(Asset.org_node_id.in_(scope['node_ids']))\n"
            "        if kb_id:\n"
            "            q = q.filter(Asset.kb_id == int(kb_id))\n"
            "        if asset_type:\n"
            "            q = q.filter(Asset.asset_type == asset_type)\n"
            "        if department:\n"
            "            q = q.filter(Asset.department == department)\n"
            "        if criticality:\n"
            "            q = q.filter(Asset.criticality == criticality)\n"
            "        if keyword:\n"
            "            like = '%' + keyword + '%'\n"
            "            q = q.filter(\n"
            "                Asset.identifier.like(like) |\n"
            "                Asset.name.like(like) |\n"
            "                Asset.ip.like(like) |\n"
            "                Asset.owner.like(like)\n"
            "            )\n"
            "        total = q.count()\n"
            "        rows = q.order_by(Asset.id.desc()).offset((page - 1) * page_size).limit(page_size).all()\n"
            "        assets = []\n"
            "        for a in rows:\n"
            "            assets.append({\n"
            "                'id': a.id, 'kb_id': a.kb_id, 'kb_name': a.kb_name,\n"
            "                'identifier': a.identifier, 'identifier_type': a.identifier_type,\n"
            "                'name': a.name, 'asset_type': a.asset_type, 'department': a.department,\n"
            "                'owner': a.owner, 'location': a.location, 'ip': a.ip,\n"
            "                'org_node_id': a.org_node_id,\n"
            "                'org_name': (scope.get('org_names') or {}).get(a.org_node_id),\n"
            "                'criticality': a.criticality, 'extra_fields': a.extra_fields or {},\n"
            "                'source': a.source, 'raw_content': a.raw_content or '',\n"
            "                'created_at': str(a.created_at) if a.created_at else '',\n"
            "                'updated_at': str(a.updated_at) if a.updated_at else '',\n"
            "            })\n"
            "        return {\n"
            "            'agent_id': agent_id,\n"
            "            'page': page,\n"
            "            'page_size': page_size,\n"
            "            'total': total,\n"
            "            'count': len(assets),\n"
            "            'assets': assets,\n"
            "            'scope': {'user_id': scope.get('user_id'), 'all': scope.get('all'),\n"
            "                      'node_ids': scope.get('node_ids'),\n"
            "                      'roles': scope.get('roles') or []},\n"
            "        }\n"
            "    except Exception as exc:\n"
            "        return {'error': '列出资产失败: ' + str(exc)}\n"
            "    finally:\n"
            "        db.close()\n"
        ),
        "tool_type": "code",
        "category": "asset",
        "enabled": True,
    },
    {
        "name": "expand_risk_detail",
        "description": (
            "模板驱动地解析主机风险 Excel（青藤/盾立方导出）中「风险详情」列的 JSON 内容，"
            "输出表的列定义取自模板 Excel 首个 Sheet 第 1 行的表头；未传模板时回退到技能标准 22 列白名单"
            "（业务组名/IP/内网IP/外网IP/主机名/弱密码应用(仅linux)/弱密码类型/用户名/密码/账号状态/"
            "应用版本号(仅linux)/应用路径(仅linux)/ssh账号登录方式(仅linux,ssh)/密码状态(仅linux,ssh)/"
            "第一次发现该弱密码的时间(仅linux)/绑定ip(仅linux)/绑定端口(仅linux)/进程id(仅linux)/"
            "是否root权限运行/是否对外访问/shell登录性/mysql帐号允许访问的主机(仅linux mysql)）。"
            "映射规则：模板列名为 IP 时取源表该行「IP」列的值；其他列名作为键，从该行"
            "「风险详情」JSON 解析出的 dict 中取同名键的值（JSON 缺键或值 null→空字符串；"
            "JSON 解析失败的行其 JSON 来源列留空但 IP 列仍填充；「风险详情」与「IP」均为空的行跳过）。"
            "文件需先上传到智能体文件库，本工具按文件名读取（不接收文件内容/绝对路径）。"
            "源文件按文件头 8 字节识别真实格式：真 OLE2 旧版 .xls（xlrd 自动读取，无需转换）；"
            ".xls 后缀但 OOXML 内容→从字节流正常加载。模板无效（不存在/打不开/表头为空）→“模板无效：xxx”，不启动解析。"
            "输出样式：全边框、表头加粗居中、行高表头20/数据15、列宽自适应（中文按 2 宽计算，最小 8），Sheet 名 sheet1。"
            "纯本地处理，无任何网络请求。返回 {output_file, rows, columns, template_columns}。"
            "可选参数 save_template：传入文件名时把输出列定义持久化为 JSON 文件（上传库）。"
        ),
        "parameters_schema": [
            {"name": "source_file_path", "type": "String", "required": True, "description": "源 Excel 文件名（已上传到智能体文件库，可用 read_document 列出可用文件）"},
            {"name": "template_file_path", "type": "String", "required": False, "description": "可选：标准模板 Excel 文件名（已上传到智能体文件库），读取其首个 Sheet 第 1 行作为输出列定义；省略时使用技能标准 22 列白名单（业务组名/IP/内网IP/外网IP/主机名/弱密码应用(仅linux)/弱密码类型/用户名/密码/账号状态/应用版本号(仅linux)/应用路径(仅linux)/ssh账号登录方式(仅linux,ssh)/密码状态(仅linux,ssh)/第一次发现该弱密码的时间(仅linux)/绑定ip(仅linux)/绑定端口(仅linux)/进程id(仅linux)/是否root权限运行/是否对外访问/shell登录性/mysql帐号允许访问的主机(仅linux mysql)）"},
            {"name": "output_file_path", "type": "String", "required": False, "description": "输出文件名，省略时默认 <源文件名>_展开.xlsx（自动去重避免覆盖）"},
            {"name": "save_template", "type": "String", "required": False, "description": "可选：传入一个文件名时，把模板的输出列定义持久化为 JSON 文件保存到上传库（供 compare 校验参考）；不传则不保存"},
        ],
        "code": (
            "async def run(**kwargs):\n"
            "    source = (kwargs.get('source_file_path') or kwargs.get('source_file_name') or '').strip()\n"
            "    template = (kwargs.get('template_file_path') or kwargs.get('template_file_name') or '').strip()\n"
            "    out = (kwargs.get('output_file_path') or kwargs.get('output_file_name') or '').strip()\n"
            "    save_tpl = (kwargs.get('save_template') or '').strip()\n"
            "    if not source:\n"
            "        return {'error': '请提供 source_file_path（上传文件库中源 Excel 的文件名）'}\n"
            "    # 1) 确定输出列定义：传模板则取模板首个 Sheet 第 1 行；未传则用标准 22 列白名单\n"
            "    header = None\n"
            "    if template:\n"
            "        tpl = load_excel_workbook(template)\n"
            "        if not tpl.get('ok'):\n"
            "            return {'error': f\"模板无效：{tpl.get('error')}\"}\n"
            "        tpl_ws = tpl['wb'].worksheets[0]\n"
            "        for row in tpl_ws.iter_rows(values_only=True):\n"
            "            header = [str(c).strip() if c is not None else '' for c in row]\n"
            "            header = [h for h in header if h]\n"
            "            break\n"
            "        if not header:\n"
            "            return {'error': '模板无效：表头为空'}\n"
            "    else:\n"
            "        header = list(DEFAULT_RISK_COLUMNS)\n"
            "    # 2) 加载源文件并定位「风险详情」与「IP」列\n"
            "    loaded = load_excel_workbook(source)\n"
            "    if not loaded.get('ok'):\n"
            "        return loaded\n"
            "    wb = loaded['wb']\n"
            "    target_ws = None\n"
            "    src_ip_col = src_risk_col = -1\n"
            "    for ws in wb.worksheets:\n"
            "        hdr = None\n"
            "        for row in ws.iter_rows(values_only=True):\n"
            "            if any(c is not None for c in row):\n"
            "                hdr = [str(c).strip() if c is not None else '' for c in row]\n"
            "                break\n"
            "        if hdr is None:\n"
            "            continue\n"
            "        ip_i = find_col(hdr, 'IP')\n"
            "        risk_i = find_col(hdr, '风险详情')\n"
            "        if ip_i >= 0 and risk_i >= 0:\n"
            "            target_ws = ws\n"
            "            src_ip_col = ip_i\n"
            "            src_risk_col = risk_i\n"
            "            break\n"
            "    if target_ws is None:\n"
            "        return {'error': '表头不匹配：源文件未找到「风险详情」或「IP」列'}\n"
            "    # 3) 逐行映射：IP 列取源 IP 值；其余列名作为键从风险详情 JSON dict 取值\n"
            "    out_rows = []\n"
            "    first = True\n"
            "    for row in target_ws.iter_rows(values_only=True):\n"
            "        if first:\n"
            "            first = False\n"
            "            continue\n"
            "        ip_val = str(row[src_ip_col]).strip() if src_ip_col < len(row) and row[src_ip_col] is not None else ''\n"
            "        raw = row[src_risk_col] if src_risk_col < len(row) else None\n"
            "        if not ip_val and (raw is None or str(raw).strip() == ''):\n"
            "            continue\n"
            "        detail = {}\n"
            "        if raw:\n"
            "            try:\n"
            "                parsed = json.loads(raw) if isinstance(raw, str) else raw\n"
            "            except Exception:\n"
            "                parsed = None\n"
            "            if isinstance(parsed, list):\n"
            "                detail = parsed[0] if parsed and isinstance(parsed[0], dict) else {}\n"
            "            elif isinstance(parsed, dict):\n"
            "                detail = parsed\n"
            "        row_out = []\n"
            "        for col_name in header:\n"
            "            if col_name == 'IP':\n"
            "                row_out.append(ip_val)\n"
            "            else:\n"
            "                v = detail.get(col_name)\n"
            "                row_out.append('' if v is None else str(v))\n"
            "        out_rows.append(row_out)\n"
            "    # 4) 生成输出：全边框、表头加粗居中、行高 20/15、自适应列宽（中文按 2 宽）\n"
            "    nwb = openpyxl.Workbook()\n"
            "    ws = nwb.active\n"
            "    ws.title = 'sheet1'\n"
            "    ws.append(header)\n"
            "    for r in out_rows:\n"
            "        ws.append(r)\n"
            "    thin = openpyxl.styles.Side(style='thin', color='000000')\n"
            "    border = openpyxl.styles.Border(left=thin, right=thin, top=thin, bottom=thin)\n"
            "    center = openpyxl.styles.Alignment(horizontal='center', vertical='center')\n"
            "    for row in ws.iter_rows(min_row=1, max_row=ws.max_row, min_col=1, max_col=len(header)):\n"
            "        for cell in row:\n"
            "            cell.border = border\n"
            "            if cell.row == 1:\n"
            "                cell.font = openpyxl.styles.Font(bold=True)\n"
            "                cell.alignment = center\n"
            "    ws.row_dimensions[1].height = 20\n"
            "    for r in range(2, ws.max_row + 1):\n"
            "        ws.row_dimensions[r].height = 15\n"
            "    for col_cells in ws.columns:\n"
            "        width = 8\n"
            "        for c in col_cells:\n"
            "            if c.value is None:\n"
            "                continue\n"
            "            s = str(c.value)\n"
            "            w = sum(2 if ord(ch) > 0x2E7F else 1 for ch in s)\n"
            "            if w + 2 > width:\n"
            "                width = w + 2\n"
            "        letter = openpyxl.utils.get_column_letter(col_cells[0].column)\n"
            "        ws.column_dimensions[letter].width = width\n"
            "    if not out:\n"
            "        base = source.rsplit('.', 1)[0] if '.' in source else source\n"
            "        out = base + '_展开.xlsx'\n"
            "    saved = save_workbook_as_agent_file(nwb, out)\n"
            "    if not saved.get('ok'):\n"
            "        return saved\n"
            "    result = {\n"
            "        'output_file': saved['file_name'],\n"
            "        'rows': len(out_rows),\n"
            "        'columns': len(header),\n"
            "        'template_columns': header,\n"
            "    }\n"
            "    if save_tpl:\n"
            "        tfile = save_json_as_agent_file({'template_columns': header}, save_tpl)\n"
            "        if tfile.get('ok'):\n"
            "            result['template_file'] = tfile['file_name']\n"
            "        else:\n"
            "            result['template_save_error'] = tfile.get('error')\n"
            "    return result\n"
        ),
        "tool_type": "code",
        "category": "security",
        "enabled": True,
    },
    {
        "name": "compare_risk_exports",
        "description": (
            "对比两个由 expand_risk_detail 产出的展开表（需先在智能体文件库上传）。"
            "前置校验：两文件表头列集合必须一致（顺序可不同），不一致→“两文件表头不一致，无法对比：新增列 X / 缺少列 Y”，不执行对比。"
            "记录身份 (IP, 用户名, 绑定端口) 按表头名称定位：IP 精确匹配；用户名精确匹配；"
            "绑定端口(仅linux) 模糊匹配（容忍「绑定端口」等变体列名）。任一缺失→“记录身份字段缺失：xxx”。"
            "按记录身份去重后计算新增/减少/保留，rec_id 中 None/空统一归一为空字符串，输出明细以 IP 为第一段。"
            "源表列序变化、模板字段增减不影响对比正确性。返回 {new_count, gone_count, common_count, details}。"
        ),
        "parameters_schema": [
            {"name": "old_file_path", "type": "String", "required": True, "description": "旧批次展开表文件名（expand_risk_detail 的输出文件）"},
            {"name": "new_file_path", "type": "String", "required": True, "description": "新批次展开表文件名（expand_risk_detail 的输出文件）"},
        ],
        "code": (
            "async def run(**kwargs):\n"
            "    old = (kwargs.get('old_file_path') or kwargs.get('old_file_name') or '').strip()\n"
            "    new = (kwargs.get('new_file_path') or kwargs.get('new_file_name') or '').strip()\n"
            "    if not old or not new:\n"
            "        return {'error': '请提供 old_file_path 与 new_file_path（均为 expand_risk_detail 的输出文件）'}\n"
            "    old_loaded = load_excel_workbook(old)\n"
            "    if not old_loaded.get('ok'):\n"
            "        return old_loaded\n"
            "    new_loaded = load_excel_workbook(new)\n"
            "    if not new_loaded.get('ok'):\n"
            "        return new_loaded\n"
            "\n"
            "    def read_header(wb):\n"
            "        ws = wb.worksheets[0] if wb.worksheets else None\n"
            "        if ws is None:\n"
            "            return []\n"
            "        for row in ws.iter_rows(values_only=True):\n"
            "            if any(c is not None for c in row):\n"
            "                return [str(c).strip() if c is not None else '' for c in row]\n"
            "        return []\n"
            "\n"
            "    old_header = read_header(old_loaded['wb'])\n"
            "    new_header = read_header(new_loaded['wb'])\n"
            "    # 1) 表头一致性校验：列集合必须一致（顺序可不同）\n"
            "    old_set = {h for h in old_header if h}\n"
            "    new_set = {h for h in new_header if h}\n"
            "    if old_set != new_set:\n"
            "        added_cols = sorted(new_set - old_set)\n"
            "        missing_cols = sorted(old_set - new_set)\n"
            "        parts = []\n"
            "        if added_cols:\n"
            "            parts.append('新增列 ' + '、'.join(added_cols))\n"
            "        if missing_cols:\n"
            "            parts.append('缺少列 ' + '、'.join(missing_cols))\n"
            "        return {'error': '两文件表头不一致，无法对比：' + '；'.join(parts)}\n"
            "    # 2) 按表头名称定位记录身份字段（以旧文件表头校验；每个文件在 collect 内按自身表头定位）\n"
            "    ip_i = find_col(old_header, 'IP')\n"
            "    user_i = find_col(old_header, '用户名')\n"
            "    port_i = find_col(old_header, '绑定端口(仅linux)')\n"
            "    if port_i < 0:\n"
            "        port_i = find_col(old_header, '绑定端口', fuzzy=True)\n"
            "    missing = []\n"
            "    if ip_i < 0:\n"
            "        missing.append('IP')\n"
            "    if user_i < 0:\n"
            "        missing.append('用户名')\n"
            "    if port_i < 0:\n"
            "        missing.append('绑定端口')\n"
            "    if missing:\n"
            "        return {'error': '记录身份字段缺失：' + '、'.join(missing)}\n"
            "\n"
            "    def rec_id(row, ip_i, user_i, port_i):\n"
            "        # None/空统一归一为空字符串\n"
            "        def norm(v):\n"
            "            return '' if v is None else str(v).strip()\n"
            "        parts = []\n"
            "        for idx in (ip_i, user_i, port_i):\n"
            "            parts.append(norm(row[idx] if idx < len(row) else None))\n"
            "        return '|'.join(parts)\n"
            "\n"
            "    def collect(wb):\n"
            "        # 每个文件按自身表头定位列（列序可不同，索引不得跨文件复用）\n"
            "        ws = wb.worksheets[0] if wb.worksheets else None\n"
            "        if ws is None:\n"
            "            return set()\n"
            "        s = set()\n"
            "        first = True\n"
            "        ip_i = user_i = port_i = -1\n"
            "        for row in ws.iter_rows(values_only=True):\n"
            "            if first:\n"
            "                first = False\n"
            "                if any(c is not None for c in row):\n"
            "                    hdr = [str(c).strip() if c is not None else '' for c in row]\n"
            "                    ip_i = find_col(hdr, 'IP')\n"
            "                    user_i = find_col(hdr, '用户名')\n"
            "                    port_i = find_col(hdr, '绑定端口(仅linux)')\n"
            "                    if port_i < 0:\n"
            "                        port_i = find_col(hdr, '绑定端口', fuzzy=True)\n"
            "                continue\n"
            "            if all(c is None or str(c).strip() == '' for c in row):\n"
            "                continue\n"
            "            s.add(rec_id(list(row), ip_i, user_i, port_i))\n"
            "        return s\n"
            "\n"
            "    old_set_ids = collect(old_loaded['wb'])\n"
            "    new_set_ids = collect(new_loaded['wb'])\n"
            "    common = old_set_ids & new_set_ids\n"
            "    gone = old_set_ids - new_set_ids\n"
            "    added = new_set_ids - old_set_ids\n"
            "    return {\n"
            "        'new_count': len(added),\n"
            "        'gone_count': len(gone),\n"
            "        'common_count': len(common),\n"
            "        'details': {\n"
            "            'added': sorted(list(added)),\n"
            "            'gone': sorted(list(gone)),\n"
            "            'common': sorted(list(common)),\n"
            "        },\n"
            "    }\n"
        ),
        "tool_type": "code",
        "category": "security",
        "enabled": True,
    },
    {
        "name": "query_anbotong_blacklist",
        "description": (
            "批量判断目标是否已被安博通阻断器封禁（查询设备侧黑名单，不是平台封禁台账）。"
            "支持单 IP、域名、CIDR 网段（如 10.0.0.0/24）、IP 范围（如 10.0.0.1-10.0.0.50、"
            "10.0.0.1-100）与末段通配（如 10.0.0.*）；多个目标用逗号/分号/换行分隔一次传入，"
            "禁止逐个目标重复调用。"
            "单 IP/域名走设备精确查询（同批含网段/范围时复用已拉取的黑名单列表），"
            "网段/范围返回与查询区间重叠的黑名单条目，"
            "并给出 coverage（full=区间全部被覆盖，partial=仅部分覆盖）。"
            "返回 {success, total, banned_count, clean_count, error_count, items, note}；"
            "items 每项含 target / query_type / banned / match_type / coverage / matched_count / entries："
            "banned=true 已封禁、false 未封禁、null 查询失败（error 说明原因，不能当作未封禁）；"
            "entries 含 blist / reason / effectTime / leftTime（剩余秒数，-1 表示永久）/ permanent 等。"
            "该工具只查安博通设备黑名单，不做资产归属、威胁情报等其他分析。"
        ),
        "parameters_schema": [
            {
                "name": "targets",
                "type": "String",
                "required": True,
                "description": (
                    "查询目标表达式，多目标用逗号/分号/空白分隔。"
                    "每项支持单 IP、域名、CIDR 网段、IP 范围（含末段简写）与末段通配"
                ),
            },
        ],
        "code": (
            "async def run(**kwargs):\n"
            "    targets = kwargs.get('targets') or kwargs.get('ip') or ''\n"
            "    if not str(targets).strip():\n"
            "        return {'success': False, 'error': '请提供 targets 参数（IP/CIDR/范围/域名，多值用逗号分隔）'}\n"
            "    return await query_anbotong_blacklist(targets)\n"
        ),
        "tool_type": "code",
        "category": "blocking",
        "tags": ["安博通", "黑名单", "封禁查询", "IP封禁"],
        "enabled": True,
    },
]
