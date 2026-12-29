"""资产模块 V7 API：批量导入中心（PG-A04）。

对应《资产模块开发需求说明书 V7.0》第 7 章与第 9 章 API-A29~A31：

- ``GET  /asset/v7/imports/templates``                        模板元数据列表
- ``GET  /asset/v7/imports/templates/{template_code}/download`` 下载模板 xlsx
- ``POST /asset/v7/imports``                                  上传文件并校验（生成批次 + 行）
- ``GET  /asset/v7/imports``                                  批次列表
- ``GET  /asset/v7/imports/{batch_no}``                       批次详情与行（分页/筛选）
- ``POST /asset/v7/imports/{batch_no}/confirm``               确认写入业务表
- ``GET  /asset/v7/imports/{batch_no}/errors``                下载错误行 CSV
- ``POST /asset/v7/imports/{batch_no}/revalidate``            用原文件重新校验
- ``GET  /asset/v7/imports/dept-bindings``                    部门与组织节点的对应关系
- ``PUT  /asset/v7/imports/dept-bindings``                    指定 / 取消一条对应关系

覆盖 8 个模板（TPL-01 ~ TPL-08）。上传的文件不要求与下载的模板一致：每个工作表在文件里
自动找「列名匹配最多」的那张表，列名按标准名称和常用别名对应到内置字段，列的顺序可以不同，
「格式要求 / 示例 / 提示说明」等说明行自动跳过。业务方 Excel 里的部门优先按编码或完整路径对应到组织节点；只填名称时，名称必须能唯一对应。
对应不到时，由管理员在部门对应关系里指定一次组织节点，之后重新校验即可，不需要改 Excel。

确认写入按「逐行保存点」处理：单行失败只回滚该行，其余行照常提交，结果逐行回传（V7 §8.10）。

权限沿用 ``asset_list:edit``（与 V7 其他写接口一致，见 asset_v7.py 说明）。
"""
from __future__ import annotations

import csv
import hashlib
import io
import ipaddress
import re
from datetime import date, datetime

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.api.v1.asset_v7 import (
    CATEGORY_LABELS,
    _next_asset_code,
    _next_system_code,
    find_ledger_duplicate_by_dept_ip,
    is_terminal_category,
)
from app.core.asset_pool_status import sync_pool_inbound_status_safely
from app.core.audit import log_audit
from app.core.timezone import beijing_now, to_beijing_iso
from app.database import get_db
from app.dependencies import get_current_user, require_permission
from app.models.asset_v7 import (
    ApiAsset,
    AssetImportBatch,
    AssetImportDeptBinding,
    AssetImportRow,
    AssetTagDict,
    AssetTagRel,
    AssetSystemRel,
    BusinessSubsystem,
    BusinessSystem,
    BusinessSystemAlias,
    NetworkSegment,
    NetworkSegmentSystem,
    ServerRoom,
)
from app.models.department_asset import DepartmentAsset
from app.models.org_node import OrgNode
from app.models.user import User

router = APIRouter(
    prefix="/asset/v7",
    tags=["asset-v7-import"],
    dependencies=[Depends(get_current_user)],
)

TEMPLATE_VERSION = "v2.0"
MAX_FILE_BYTES = 10 * 1024 * 1024

# ============ 模板定义 ============
#
# 三份业务模板按 2026-12-21 版原件：第 1 行表头，第 2 行格式要求，第 3 行示例，第 4 行说明，
# 正式数据从第 5 行开始；首列「序号」是行号，不导入。列名以原件表头为准。

# 信息系统列表：信息系统信息
SYS_SHEET1_COLUMNS = [
    "系统名称", "立项年份", "系统分类", "系统二级分类", "部署环境", "部署位置", "系统状态",
    "系统类型", "等保级别", "等保名称", "是否关基", "等保备案编号", "等保测评情况",
    "访问地址/域名", "所属单位/部门", "业务负责人", "运维单位/部门", "运维负责人",
    "网络资产安全责任单位/部门", "安全责任人", "备注",
]
SYS_SHEET1_REQUIRED = [
    "系统名称", "立项年份", "系统分类", "系统二级分类", "部署环境", "系统状态", "系统类型",
    "等保级别", "等保名称", "等保备案编号", "等保测评情况", "访问地址/域名", "所属单位/部门",
    "业务负责人", "运维单位/部门", "运维负责人", "网络资产安全责任单位/部门", "安全责任人",
]
SYS_SHEET1_NOTES = {
    "系统名称": "必填，不可重复填写",
    "立项年份": "必填，选择立项年份，默认为CLXT",
    "系统分类": "必选，选择公众平台类, 办公系统类, 基础设施及网络安全类, 生产系统类, 经营管理类",
    "系统二级分类": "必填，系统二级分类，没有可填暂无",
    "部署环境": "必选，多选，可选项包括生产、靶场、测试、灾备，中间用“、”隔开",
    "部署位置": "非必填单选，可选项包括 政务网、互联网、公有云、教育网、卫健网、自建机房、其他",
    "系统状态": "必填 系统状态：生产，测试，关停，下线",
    "系统类型": "必选，单选，可选项包括统建、自建",
    "等保级别": "必选，单选，可选项包括等保三级、等保二级、等保一级、未定级、无需定级",
    "等保名称": "必填，等保名称",
    "是否关基": "非必填",
    "等保备案编号": "必填，等保备案编号",
    "等保测评情况": "必填，等保测评情况",
    "访问地址/域名": "必填，添加多个访问地址/域名时换行输入",
    "所属单位/部门": "必填，从下拉选择，选项含组织路径和部门编码",
    "业务负责人": "必填，填写姓名，不对应平台账号",
    "运维单位/部门": "必填，从下拉选择，选项含组织路径和部门编码",
    "运维负责人": "必填，填写姓名，不对应平台账号",
    "网络资产安全责任单位/部门": "必填，从下拉选择，选项含组织路径和部门编码",
    "安全责任人": "必填，填写姓名，不对应平台账号",
    "备注": "非必填",
}
SYS_SHEET1_EXAMPLE = [
    "ERP系统", "CLXT", "公众平台类", "其他", "生产、测试", "政务网", "生产", "统建", "等保三级",
    "ERP信息系统", "是", "44000-00-00", "已测评", "http://mh.com.cn", "区政务服务和数据管理局",
    "张三", "区政务服务和数据管理局", "李四", "区政务服务和数据管理局", "王五", "",
]

# 信息系统列表：子系统信息
SYS_SHEET2_COLUMNS = [
    "系统名称", "子系统名称", "系统二级分类", "部署环境", "子系统状态", "访问地址/域名",
    "所属单位/部门", "业务负责人", "运维单位/部门", "运维负责人",
    "网络资产安全责任单位/部门", "安全责任人", "备注",
]
SYS_SHEET2_REQUIRED = [
    "系统名称", "子系统名称", "系统二级分类", "部署环境", "子系统状态", "访问地址/域名",
    "所属单位/部门", "业务负责人", "运维单位/部门", "运维负责人",
    "网络资产安全责任单位/部门", "安全责任人",
]
SYS_SHEET2_NOTES = {
    "系统名称": "必填，填写“信息系统信息”sheet中已有的系统名称，或平台已有的系统名称",
    "子系统名称": "必填，不可重复填写",
    "系统二级分类": "必填，系统二级分类，没有可填暂无",
    "部署环境": "必选，多选，只能选择该系统已填的部署环境，中间用“、”隔开",
    "子系统状态": "必填：生产在用、未上线、测试",
    "访问地址/域名": "必填，添加多个访问地址/域名时换行输入",
    "所属单位/部门": "必填，从下拉选择，选项含组织路径和部门编码",
    "业务负责人": "必填，填写姓名，不对应平台账号",
    "运维单位/部门": "必填，从下拉选择，选项含组织路径和部门编码",
    "运维负责人": "必填，填写姓名，不对应平台账号",
    "网络资产安全责任单位/部门": "必填，从下拉选择，选项含组织路径和部门编码",
    "安全责任人": "必填，填写姓名，不对应平台账号",
    "备注": "非必填",
}
SYS_SHEET2_EXAMPLE = [
    "ERP系统", "ERP子系统", "其他", "生产、测试", "生产在用", "http://mh.com.cn",
    "区政务服务和数据管理局", "张三", "区政务服务和数据管理局", "李四",
    "区政务服务和数据管理局", "王五", "",
]

# 信息系统列表：关联IP资产信息
SYS_SHEET3_COLUMNS = [
    "系统名称", "子系统名称", "部署环境", "资产名称", "内网IP", "资产一级分类", "资产二级分类",
    "互联网出口IP", "EIP", "机柜", "U位", "MAC地址", "标签", "域名",
    "系统运维单位/部门", "系统运维单位运维负责人",
    "网络资产安全责任单位/部门", "安全责任人", "设备厂商", "设备型号", "所属机房", "备注", "所属云",
]
SYS_SHEET3_REQUIRED = [
    "系统名称", "部署环境", "资产名称", "内网IP", "资产一级分类", "资产二级分类", "互联网出口IP",
    "网络资产安全责任单位/部门", "安全责任人", "所属云",
]
SYS_SHEET3_NOTES = {
    "系统名称": "必填，填写“信息系统信息”sheet中已有的系统名称，或平台已有的系统名称",
    "子系统名称": "该系统在“子系统信息”中填了子系统的必填，且须是已有的子系统名称；没有填子系统的可以空",
    "部署环境": "必选，单选，只能选该子系统的部署环境；没有子系统时选该系统的部署环境",
    "资产名称": "必填，建议清晰标明资产类型和用途，不可重复",
    "内网IP": "必填，内网IP地址，不可重复填写",
    "资产一级分类": "必选，参考“资产分类”中的一级分类",
    "资产二级分类": "必选，选择一级分类对应的二级分类",
    "互联网出口IP": "必填，互联网出口IP地址",
    "EIP": "非必填",
    "机柜": "非必填",
    "U位": "非必填",
    "MAC地址": "非必填，该资产的MAC地址",
    "标签": "非必选，APP/Web应用",
    "域名": "非必填，该资产的域名信息，仅当标签为Web应用时填写",
    "系统运维单位/部门": "非必填，从下拉选择，选项含组织路径和部门编码",
    "系统运维单位运维负责人": "非必填，填写姓名，不对应平台账号",
    "网络资产安全责任单位/部门": "必填，从下拉选择，选项含组织路径和部门编码",
    "安全责任人": "必填，填写姓名，不对应平台账号",
    "设备厂商": "非必填，该资产的设备厂商名称",
    "设备型号": "非必填，该资产的设备型号",
    "所属机房": "非必填，填机房信息管理里已有的机房名称；停用机房带（停用）后缀，导入时需确认",
    "备注": "非必填",
    "所属云": "必填，按实际填写，不校验可选值",
}
SYS_SHEET3_EXAMPLE = [
    "ERP系统", "", "生产", "ERP系统服务器1", "192.168.11.12", "虚拟服务器", "应用服务器",
    "192.166.11.11", "192.166.11.12", "A01", "12U", "5A:FB:36:29:18:E1", "Web应用",
    "http://10.66.10.2/web/", "区政务服务和数据管理局", "张三", "区政务服务和数据管理局", "王五",
    "中枢", "1011.5.13", "方大城", "", "云下",
]

# 终端资产模板：IP资产信息
TERMINAL_COLUMNS = [
    "资产一级分类", "资产二级分类", "资产名称", "内网IP", "所属单位/部门", "MAC地址", "终端分组", "终端使用人",
]
TERMINAL_REQUIRED = ["资产一级分类", "资产二级分类", "资产名称", "内网IP", "所属单位/部门", "终端分组"]
TERMINAL_NOTES = {
    "资产一级分类": "必填，填终端资产",
    "资产二级分类": "必填，可选信创、非信创",
    "资产名称": "必填，建议写终端品牌+终端类型+IP",
    "内网IP": "必填，政务云内网IP地址",
    "所属单位/部门": "必填，从下拉选择，选项含组织路径和部门编码",
    "MAC地址": "非必填，该资产的MAC地址",
    "终端分组": "必填",
    "终端使用人": "非必填，填写姓名，不对应平台账号",
}
TERMINAL_EXAMPLE = [
    "终端资产", "信创", "华为台式电脑10.200.111.11", "10.200.111.11", "总部-运营中心",
    "5A:FB:36:29:18:E1", "运营中心", "李响",
]

# 设备资产模板：IP资产信息
DEVICE_COLUMNS = [
    "资产一级分类", "资产二级分类", "资产名称", "内网IP", "互联网出口IP", "EIP", "机柜", "U位",
    "MAC地址", "应用运维单位/部门", "应用运维单位运维负责人",
    "网络资产安全责任单位/部门", "安全责任人", "设备厂商", "设备型号", "所属机房", "备注",
]
DEVICE_REQUIRED = [
    "资产一级分类", "资产二级分类", "资产名称", "内网IP", "互联网出口IP",
    "应用运维单位/部门", "应用运维单位运维负责人",
    "网络资产安全责任单位/部门", "安全责任人",
]
DEVICE_NOTES = {
    "资产一级分类": "必填，从“资产分类”中选择",
    "资产二级分类": "必填，从“资产分类”中选择",
    "资产名称": "必填，建议清晰标明资产类型和用途，不可重复",
    "内网IP": "必填，政务云内网IP地址，不可重复填写",
    "互联网出口IP": "必填，互联网出口IP地址",
    "EIP": "非必填",
    "机柜": "非必填",
    "U位": "非必填",
    "MAC地址": "非必填，该资产的MAC地址",
    "应用运维单位/部门": "必填，从下拉选择，选项含组织路径和部门编码",
    "应用运维单位运维负责人": "必填，填写姓名，不对应平台账号",
    "网络资产安全责任单位/部门": "必填，从下拉选择，选项含组织路径和部门编码",
    "安全责任人": "必填，填写姓名，不对应平台账号",
    "设备厂商": "非必填，该资产的设备厂商名称",
    "设备型号": "非必填，该资产的设备型号",
    "所属机房": "非必填，填机房信息管理里已有的机房名称；停用机房带（停用）后缀，导入时需确认",
    "备注": "非必填",
}
DEVICE_EXAMPLE = [
    "安全设备", "防火墙", "ERP系统服务器1", "192.168.11.12", "192.166.11.11", "", "A01", "12U",
    "5A:FB:36:29:18:E1", "运营中心", "李响", "运营中心", "李响", "北信源", "1011.5.13", "", "",
]

# 资产导入：服务器 / 安全 / 网络 / 存储 / 终端等全部资产类别通用
TPL08_COLUMNS = [
    "资产名称", "IP", "所属单位", "资产一级分类", "资产二级分类", "部署环境",
    "系统名称", "子系统名称", "外网IP", "云内IP", "机柜", "U位", "MAC地址",
    "标签", "域名",
    "应用运维单位/部门", "应用运维负责人",
    "中间件运维单位/部门", "中间件运维负责人",
    "数据库运维单位/部门", "数据库运维负责人",
    "系统运维单位/部门", "系统运维负责人",
    "网络安全责任单位", "安全责任人", "业务负责人",
    "设备厂商", "设备型号", "序列号", "所属机房", "所属云", "告警标签", "备注",
    # 终端类资产会填写的字段
    "操作系统", "使用人", "终端分组", "使用人手机号", "地理位置", "风险标签",
]
TPL08_EXAMPLE = [
    "ERP系统服务器1", "192.168.11.12", "区政务服务和数据管理局",
    "虚拟服务器", "应用服务器", "生产",
    "ERP系统", "ERP子系统", "192.166.11.11", "192.168.11.12",
    "A01", "12U", "5A:FB:36:29:18:E1",
    "Web应用", "http://10.66.10.2/web/",
    "区政务服务和数据管理局", "张三", "区政务服务和数据管理局", "张三",
    "区政务服务和数据管理局", "张三", "区政务服务和数据管理局", "李四",
    "区政务服务和数据管理局", "李四", "王五",
    "华为", "RH2288", "SN20260001", "方大城", "云下", "APP", "示例行",
    "CentOS 7.9", "", "", "", "", "中",
]

# 三张表：信息系统列表（TPL-01、TPL-02 共用同一组列）
TPL03_COLUMNS = TERMINAL_COLUMNS

TPL04_COLUMNS = DEVICE_COLUMNS

TPL05_COLUMNS = ["网段名称", "CIDR", "所属单位", "部门", "关联业务系统", "VLAN", "网关", "状态", "备注"]

TPL06_COLUMNS = ["机房编码", "机房名称", "地理位置", "状态", "备注", "添加人", "添加时间"]

TPL07_COLUMNS = [
    "API名称", "描述", "业务系统", "URL", "请求方式", "传输协议", "开放范围", "调用对象",
    "调用方数量", "日均调用", "认证方式", "鉴权粒度", "未授权风险", "敏感数据", "敏感级别",
    "脱敏", "WAF网关", "限流", "调用日志", "日志时长", "审计告警", "安全测试", "上线时间",
    "责任人", "电话", "备注",
]

SYSTEM_TEMPLATE = {
    "name": "信息系统列表",
    "page": "PG-A04",
    "target": "business_systems、business_subsystems、department_assets",
    "max_rows": 5000,
    "sheets": {
        "信息系统信息": SYS_SHEET1_COLUMNS,
        "子系统信息": SYS_SHEET2_COLUMNS,
        "关联IP资产信息": SYS_SHEET3_COLUMNS,
    },
    "example": {
        "信息系统信息": SYS_SHEET1_EXAMPLE,
        "子系统信息": SYS_SHEET2_EXAMPLE,
        "关联IP资产信息": SYS_SHEET3_EXAMPLE,
    },
    "notes": {
        "信息系统信息": SYS_SHEET1_NOTES,
        "子系统信息": SYS_SHEET2_NOTES,
        "关联IP资产信息": SYS_SHEET3_NOTES,
    },
    "row_required": {
        "信息系统信息": SYS_SHEET1_REQUIRED,
        "子系统信息": SYS_SHEET2_REQUIRED,
        "关联IP资产信息": SYS_SHEET3_REQUIRED,
    },
    # 后两张表可以没有；「子系统信息」需含系统名称与子系统名称，「关联IP资产信息」需含资产名称与内网IP
    "sheet_required": {"子系统信息": ["系统名称", "子系统名称"], "关联IP资产信息": ["系统名称", "资产名称", "内网IP"]},
    "required": SYS_SHEET1_REQUIRED,
    "hint": "三张表的正式数据从第 5 行开始；系统名称不可重复，部门从下拉选择，选项含组织路径和部门编码，负责人只填姓名",
}

TEMPLATES: dict[str, dict] = {
    "TPL-01": SYSTEM_TEMPLATE,
    # TPL-02 是 TPL-01 的历史编码：已上传的旧批次仍按它确认写入，导入中心不再单独列出
    "TPL-02": {**SYSTEM_TEMPLATE, "legacy": True},
    "TPL-03": {
        "name": "终端资产模板",
        "page": "PG-A04",
        "target": "department_assets",
        "max_rows": 10000,
        "sheets": {"IP资产信息": TPL03_COLUMNS},
        "example": TERMINAL_EXAMPLE,
        "notes": {"IP资产信息": TERMINAL_NOTES},
        "row_required": {"IP资产信息": TERMINAL_REQUIRED},
        "required": TERMINAL_REQUIRED,
        "hint": "二级分类只能填信创、非信创；MAC 可以不填，不填的按 IP 只保留一条待补全记录",
    },
    "TPL-04": {
        "name": "设备资产模板",
        "page": "PG-A04",
        "target": "department_assets",
        "max_rows": 10000,
        "sheets": {"IP资产信息": TPL04_COLUMNS},
        "example": DEVICE_EXAMPLE,
        "notes": {"IP资产信息": DEVICE_NOTES},
        "row_required": {"IP资产信息": DEVICE_REQUIRED},
        "required": DEVICE_REQUIRED,
        "hint": "分类只能是安全设备、网络设备、存储设备、办公外设、物联网设备及其二级分类",
    },
    "TPL-05": {
        "name": "部门业务网段导入",
        "page": "PG-A12 / PG-A04",
        "target": "network_segments、network_segment_systems",
        "max_rows": 2000,
        "sheets": {"Sheet1": TPL05_COLUMNS},
        "example": [
            "市政务服务和数据管理局业务网段", "10.134.200.0/24", "深圳市政务服务和数据管理局",
            "大数据资源管理中心", "深圳市统一身份认证平台", "200", "10.134.200.1", "启用", "示例行",
        ],
        "required": ["网段名称", "CIDR", "所属单位"],
    },
    "TPL-06": {
        "name": "机房台账导入",
        "page": "PG-A10 / PG-A04",
        "target": "server_rooms",
        "max_rows": 1000,
        "sheets": {"Sheet1": TPL06_COLUMNS},
        "example": [
            "ROOM-001", "深业上城机房", "深圳市福田区深业上城", "在用",
            "示例行", "张三", "2024-01-01 10:00:00",
        ],
        "required": ["机房编码", "机房名称"],
    },
    "TPL-07": {
        "name": "API 资产自查表导入",
        "page": "PG-A11 / PG-A04",
        "target": "api_assets",
        "max_rows": 5000,
        "sheets": {"Sheet1": TPL07_COLUMNS + ["扩展列1（原表第27列）", "扩展列2（原表第28列）"]},
        "extra_columns_allowed": 2,
        "example": [
            "统一身份认证-登录接口", "统一身份认证登录", "深圳市统一身份认证平台",
            "https://pass.sz.gov.cn/api/login", "POST", "HTTPS", "内网", "各业务系统",
            "12", "50000", "OAuth2", "接口级", "中", "是", "高", "是", "是", "是",
            "是", "180天", "是", "已测", "2024-06-01", "张三", "13800138000", "示例行",
        ],
        "required": ["API名称", "业务系统", "URL", "请求方式"],
    },
    "TPL-08": {
        "name": "通用资产导入（旧版列）",
        "page": "PG-A04",
        "target": "department_assets、asset_system_rel",
        "max_rows": 10000,
        "sheets": {"Sheet1": TPL08_COLUMNS},
        "example": TPL08_EXAMPLE,
        # 必填列：资产名称 / IP / 资产一级分类，以及「所属单位」或其替代列之一
        "required": ["资产名称", "IP", "资产一级分类"],
        "required_any": [["所属单位", "应用运维单位/部门", "系统运维单位/部门", "网络安全责任单位"]],
        "hint": "按旧版列名导入服务器 / 设备 / 终端；信息系统、终端、设备请分别使用对应的三份模板",
    },
}

# ============ 枚举映射 ============

# 资产一级分类：中文名 / 编码 → 编码（与台账口径一致）
ASSET_CATEGORY_MAP = {
    **{name: code for code, name in CATEGORY_LABELS.items()},
    **{code: code for code in CATEGORY_LABELS},
    "服务器": "PHYSICAL",
}

SYSTEM_CATEGORY_MAP = {
    "公众平台类": "PUBLIC",
    "办公系统类": "OFFICE",
    "基础设施及网络安全类": "INFRA",
    "生产系统类": "PROD",
    "经营管理类": "BIZ",
    "PUBLIC": "PUBLIC",
    "OFFICE": "OFFICE",
    "INFRA": "INFRA",
    "PROD": "PROD",
    "BIZ": "BIZ",
}
MLPS_MAP = {"一级": "1", "二级": "2", "三级": "3", "四级": "4", "五级": "5", "1": "1", "2": "2", "3": "3", "4": "4", "5": "5"}
DEPLOY_ENV_MAP = {
    "生产": "PROD", "测试": "TEST", "灾备": "DR", "靶场": "RANGE",
    "PROD": "PROD", "TEST": "TEST", "DR": "DR", "RANGE": "RANGE",
}
_DEPLOY_ENV_OPTIONS = ["生产", "靶场", "测试", "灾备"]
SYSTEM_TYPE_MAP = {"统建": "CENTRAL", "自建": "SELF", "CENTRAL": "CENTRAL", "SELF": "SELF"}
_SYSTEM_CATEGORY_OPTIONS = [k for k in SYSTEM_CATEGORY_MAP if not k.isascii()]
SYSTEM_STATUS_OPTIONS = ["生产", "测试", "关停", "下线"]
SUBSYSTEM_STATUS_OPTIONS = ["生产在用", "未上线", "测试"]
DEPLOY_LOCATION_MAP = {name: name for name in ("政务网", "互联网", "公有云", "教育网", "卫健网", "自建机房", "其他")}
MLPS_LEVEL_MAP = {"等保三级": "3", "等保二级": "2", "等保一级": "1"}
MLPS_UNRATED = ("未定级", "无需定级")
# 资产分类：一级分类 → 可选的二级分类（业务方模板「资产分类」参考页）
ASSET_CATEGORY_L2 = {
    "虚拟服务器": ["应用服务器", "数据库服务器", "中间件服务器", "其他"],
    "实体服务器": ["存储备份服务器", "数据库服务器", "中间件服务器", "其他"],
    "安全设备": [
        "防火墙", "数据库审计", "IDS/IPS", "上网行为管理（AC）", "VPN", "防病毒", "WAF", "安全网关",
        "数据脱敏", "网闸", "网页防篡改", "流量采集分析", "终端准入", "零信任", "探针", "资产发现",
        "漏洞扫描", "其他",
    ],
    "网络设备": ["交换机", "路由设备", "网关", "其他"],
    "终端资产": ["信创", "非信创", "其他"],
    "存储设备": ["视频存储", "业务存储", "云存储", "其他"],
    "办公外设": ["多功能一体机", "打印机", "复印机", "扫描仪", "传真机", "其他"],
    "物联网设备": ["视频监控", "智能家居", "语音视频", "门禁系统", "工业控制", "防盗报警", "其他"],
    "未知": ["未知"],
}
# 设备资产模板只覆盖这五类。范围按编码判断，名称以分类标签当前值为准。
DEVICE_CATEGORY_CODES = ("SECURITY", "NETWORK", "STORAGE", "PERIPHERAL", "IOT")
# 终端二级分类只接受信创、非信创
TERMINAL_L2 = ("信创", "非信创")
ASSET_TAG_OPTIONS = ("APP", "Web应用")
TERMINAL_SUBTYPE_MAP = {
    "台式机": "TERM_DESKTOP",
    "笔记本": "TERM_LAPTOP",
    "一体机": "TERM_AIO",
    "终端盒子": "TERM_BOX",
}
TERMINAL_SUBTYPE_TAGS = {
    "TERM_DESKTOP": "终端资产-台式机",
    "TERM_LAPTOP": "终端资产-笔记本",
    "TERM_AIO": "终端资产-一体机",
    "TERM_BOX": "终端资产-终端盒子",
}
RISK_MAP = {"高": "RISK_HIGH", "中": "RISK_MEDIUM", "低": "RISK_LOW"}
DEVICE_TYPE_ENUM = ["路由器", "交换机", "防火墙", "负载均衡", "其他"]
ROOM_STATUS_MAP = {
    "在用": "ACTIVE", "停用": "DISABLED", "启用": "ACTIVE",
    "ACTIVE": "ACTIVE", "DISABLED": "DISABLED",
}
STATUS_MAP = {"启用": "ACTIVE", "停用": "DISABLED", "ACTIVE": "ACTIVE", "DISABLED": "DISABLED"}
API_METHOD_ENUM = ["GET", "POST", "PUT", "DELETE", "PATCH", "OTHER"]
API_SCOPE_MAP = {"互联网": "INTERNET", "政务外网": "EGOV", "内网": "INTRANET", "其他": "OTHER", "INTERNET": "INTERNET", "EGOV": "EGOV", "INTRANET": "INTRANET", "OTHER": "OTHER"}
API_AUTH_MAP = {"无": "NONE", "TOKEN": "TOKEN", "Token": "TOKEN", "OAUTH2": "OAUTH2", "OAuth2": "OAUTH2", "AK-SK": "AKSK", "AKSK": "AKSK", "其他": "OTHER", "NONE": "NONE", "OTHER": "OTHER"}
API_GRANULARITY_MAP = {"无": "NONE", "接口级": "API", "字段级": "FIELD", "行级": "ROW", "其他": "OTHER", "NONE": "NONE", "API": "API", "FIELD": "FIELD", "ROW": "ROW", "OTHER": "OTHER"}
API_RISK_MAP = {"高": "HIGH", "中": "MEDIUM", "低": "LOW", "未知": "UNKNOWN"}
DESENSITIZED_MAP = {"已脱敏": "YES", "未脱敏": "NO", "不适用": "NA"}
SECURITY_TESTED_MAP = {"已测": "DONE", "未测": "NOT_DONE", "不适用": "NA"}

_LANDLINE_RE = re.compile(r"^[0-9+\-\s]{7,24}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SYS_CODE_RE = re.compile(r"^[A-Z0-9-]{2,32}$")
_ROOM_CODE_RE = re.compile(r"^[A-Z0-9-]{1,32}$")


class RowError(Exception):
    """行级校验错误（携带 V7 错误码）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _err(status: int, detail: str) -> HTTPException:
    return HTTPException(status_code=status, detail=detail)


def _audit(db: Session, current: User, action: str, resource_id: str, detail: dict) -> None:
    log_audit(
        db,
        user_id=current.id,
        username=current.username,
        action=action,
        resource_type="asset_import",
        resource_id=resource_id,
        detail=detail,
    )


# ============ 通用解析工具 ============

def _cell_str(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _decode_text(raw: bytes) -> str:
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _sheet_requirements(template: dict) -> dict[str, list[list[str]]]:
    """每个内置工作表必须识别到的列：外层每一项至少命中一个（内层是可互替的列名）。"""
    needs: dict[str, list[list[str]]] = {name: [] for name in template["sheets"]}
    first = next(iter(template["sheets"]))
    needs[first].extend([col] for col in template["required"])
    needs[first].extend(list(group) for group in template.get("required_any", []))
    for name, cols in template.get("sheet_required", {}).items():
        needs[name].extend([col] for col in cols)
    return needs


def _parse_upload(filename: str, raw: bytes, template: dict) -> tuple[dict[str, list[dict]], dict]:
    """解析上传文件 → ``(行数据, 识别结果)``。

    行数据：``{内置工作表: [{row_no, values}]}``。
    识别结果按内置工作表给出：取自文件的哪张表、列名在第几行、哪些列被识别成什么字段、
    哪些列没有识别出来。
    """
    sheets = _read_matrices(filename, raw)
    standard_sheets: dict[str, list[str]] = template["sheets"]
    if len(standard_sheets) > 1 and len(sheets) == 1:
        raise _err(400, "该数据类型包含多个工作表，请使用 Excel（.xlsx）文件上传")

    needs = _sheet_requirements(template)
    candidates = []
    best_missing: dict[str, list[str]] = {}
    for standard_name, columns in standard_sheets.items():
        lookup = _column_matcher(columns)
        best_score = -1
        for source_name, matrix in sheets:
            header_index, mapping = _best_header_row(matrix, lookup)
            if header_index is None:
                continue
            mapped = set(mapping.values())
            missing = [group for group in needs[standard_name] if not any(c in mapped for c in group)]
            # 只有必填列都识别到了，这张表才算对应这个内置工作表
            if not missing:
                candidates.append((len(mapping), standard_name, source_name, matrix, header_index, mapping))
            elif len(mapping) > best_score:
                best_score = len(mapping)
                best_missing[standard_name] = [" 或 ".join(group) for group in missing]

    # 每个内置工作表与文件中各工作表两两计算「可识别的列数」，从高到低配对
    candidates.sort(key=lambda item: (-item[0], list(standard_sheets).index(item[1])))
    parsed: dict[str, list[dict]] = {}
    detection: dict[str, dict] = {}
    taken_source: set[str] = set()
    for _, standard_name, source_name, matrix, header_index, mapping in candidates:
        if standard_name in parsed or source_name in taken_source:
            continue
        taken_source.add(source_name)
        parsed[standard_name] = _extract_rows(matrix, header_index, mapping)
        header_cells = matrix[header_index]
        detection[standard_name] = {
            "source_sheet": source_name,
            "header_row": header_index + 1,
            "mapped": {_cell_str(header_cells[i]).strip(): std for i, std in mapping.items()},
            "unrecognized": [
                _cell_str(cell).strip()
                for idx, cell in enumerate(header_cells)
                if idx not in mapping and _cell_str(cell).strip()
            ],
            "rows": len(parsed[standard_name]),
        }

    first = next(iter(standard_sheets))
    if first not in parsed:
        missing = "、".join(best_missing.get(first) or [])
        raise _err(
            400,
            f"文件中没有识别到可导入的数据列（缺少必填列：{missing or '、'.join(template['required'])}），"
            f"请确认选择的数据类型「{template['name']}」与文件内容相符",
        )
    # 其余工作表可以没有：没有识别到的在识别结果里标记为未找到
    for standard_name in standard_sheets:
        if standard_name not in detection:
            detection[standard_name] = {"source_sheet": None, "header_row": None, "mapped": {}, "unrecognized": [], "rows": 0}
    return parsed, detection


# ============ 智能识别：列名别名、表头定位与说明行跳过 ============
#
# 业务方的 Excel 不要求工作表名、表头行位置、列顺序与内置模板一致：
# - 每个工作表在文件里自动选择「列名匹配最多」的那张表；
# - 在前几行中自动定位列名行；
# - 列名按「标准列名 → 常用别名」映射到内置字段，顺序可不同，多余列忽略；
# - 列名行之后的「格式要求 / 示例 / 提示说明」等说明行自动跳过。

# 标准列名 ← 业务方常用写法（比较前做归一化；只在本工作表的标准列范围内生效）
COLUMN_ALIASES: dict[str, list[str]] = {
    "资产名称": ["资产名", "名称", "资源名称"],
    "IP": ["内网IP", "IP地址", "内网IP地址"],
    "MAC地址": ["MAC"],
    "资产一级分类": ["一级分类", "资产类别"],
    "资产二级分类": ["二级分类"],
    "外网IP": ["外网IP地址"],
    "U位": ["U 位"],
    "所属单位": ["所属单位/部门", "单位", "所属部门", "归属单位"],
    "所属机房": ["机房", "机房名称"],
    "设备厂商": ["厂商", "设备厂商名称"],
    "设备型号": ["型号"],
    "安全责任人": ["网络安全责任人"],
    "责任人": ["业务负责人"],
    "使用人": ["终端使用人"],
    "终端子类": ["资产二级分类", "二级分类"],
    "终端分组": ["分组"],
    "使用人手机号": ["使用人电话", "终端使用人手机号"],
    "地理位置": ["位置"],
    "机房编码": ["机房id", "机房ID"],
    "系统分类": ["系统一级分类"],
    "所属单位/部门（业务归属）": ["所属单位/部门", "业务归属单位"],
    "网络安全责任单位": ["网络资产安全责任单位/部门", "网络安全责任单位/部门"],
    "运维单位": ["运维单位/部门"],
    "资产信息维护单位": ["资产信息维护单位/部门1"],
    "资产信息维护人": ["资产信息维护人1"],
    "资产信息维护单位2": ["资产信息维护单位/部门2"],
    "资产信息维护人2": ["资产信息维护人2"],
    "资产信息维护单位3": ["资产信息维护单位/部门3"],
    "资产信息维护人3": ["资产信息维护人3"],
    "开发商联系电话": ["开发商手机号", "开发商联系手机号"],
    "责任人手机号": ["责任人手机", "负责人手机号", "联系电话"],
    "责任人座机": ["责任人固定电话"],
    "责任人邮箱": ["负责人邮箱"],
    "负责人": ["业务负责人", "运维负责人", "安全责任人"],
    "说明": ["备注"],
    "子系统编码": ["子系统ID"],
    "安全责任单位": ["网络安全责任单位", "网络资产安全责任单位/部门"],
    "网络安全责任人": ["安全责任人", "网络信息安全责任人"],
    "应用运维负责人": ["应用运维单位运维负责人", "应用运维单位负责人"],
    "中间件运维负责人": ["中间件运维单位运维负责人"],
    "数据库运维负责人": ["数据库运维单位运维负责人"],
    "系统运维负责人": ["系统运维单位运维负责人"],
    "标签": ["资产标签"],
}

# 列名行之后需要跳过的说明行首列文字
_NOTE_LABELS = {"格式要求", "示例", "提示说明", "填写示例", "填写说明"}
# 列名行只会在文件的前几行
_HEADER_SEARCH_ROWS = 8


def _norm_header(value) -> str:
    """列名归一：去掉空白，统一全角括号与斜杠，不区分大小写。"""
    text = _cell_str(value)
    text = re.sub(r"\s+", "", text)
    text = text.replace("（", "(").replace("）", ")").replace("／", "/")
    return text.strip().lower()


def _column_matcher(standard_cols: list[str]) -> dict[str, str]:
    """返回「归一化列名 → 标准列名」，仅包含本工作表的标准列及其别名。"""
    lookup: dict[str, str] = {}
    for col in standard_cols:
        lookup.setdefault(_norm_header(col), col)
        for alias in COLUMN_ALIASES.get(col, []):
            lookup.setdefault(_norm_header(alias), col)
    return lookup


def _map_header(cells: list, lookup: dict[str, str]) -> dict[int, str]:
    """把一行单元格映射为「列下标 → 标准列名」，同一标准列只取第一次出现。"""
    mapping: dict[int, str] = {}
    used: set[str] = set()
    for index, cell in enumerate(cells):
        key = _norm_header(cell)
        if not key:
            continue
        standard = lookup.get(key)
        if standard and standard not in used:
            mapping[index] = standard
            used.add(standard)
    return mapping


def _best_header_row(matrix: list[list], lookup: dict[str, str]) -> tuple[int | None, dict[int, str]]:
    """在前几行中找「能识别的列最多」的一行作为列名行。"""
    best_index: int | None = None
    best_mapping: dict[int, str] = {}
    for index, cells in enumerate(matrix[:_HEADER_SEARCH_ROWS]):
        mapping = _map_header(cells, lookup)
        if len(mapping) > len(best_mapping):
            best_index, best_mapping = index, mapping
    return best_index, best_mapping


def _is_note_row(values: list) -> bool:
    """首个非空单元格是说明文字（格式要求 / 示例 / 提示说明）的行。"""
    for value in values[:2]:
        text = _cell_str(value).strip()
        if text:
            return text in _NOTE_LABELS
    return False


def _extract_rows(
    matrix: list[list], header_index: int, mapping: dict[int, str]
) -> list[dict]:
    """按列映射把数据行转成「标准列名 → 值」，跳过说明行与空行。"""
    rows: list[dict] = []
    for index in range(header_index + 1, len(matrix)):
        values = matrix[index]
        if not any(_cell_str(v) for v in values):
            continue
        if _is_note_row(values):
            continue
        row: dict[str, str] = {}
        for column_index, standard in mapping.items():
            text = _cell_str(values[column_index]) if column_index < len(values) else ""
            row[standard] = text
        rows.append({"row_no": index + 1, "values": row})
    return rows


def _read_matrices(filename: str, raw: bytes) -> list[tuple[str, list[list]]]:
    """把 CSV / XLSX / XLS 读成「工作表名 → 单元格矩阵」。"""
    name = (filename or "").lower()
    if name.endswith((".csv", ".txt")):
        rows = list(csv.reader(io.StringIO(_decode_text(raw))))
        if not rows:
            raise _err(400, "文件为空")
        return [("Sheet1", rows)]

    if name.endswith(".xlsx"):
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        try:
            result = []
            for ws in wb.worksheets:
                if getattr(ws, "sheet_state", "visible") != "visible":
                    continue
                result.append((ws.title, [list(row) for row in ws.iter_rows(values_only=True)]))
            return result
        finally:
            wb.close()

    if name.endswith(".xls"):
        import xlrd

        book = xlrd.open_workbook(file_contents=raw)
        try:
            return [
                (
                    sheet.name,
                    [
                        [sheet.cell_value(r, c) for c in range(sheet.ncols)]
                        for r in range(sheet.nrows)
                    ],
                )
                for sheet in book.sheets()
            ]
        finally:
            book.release_resources()

    raise _err(400, "仅支持 CSV / Excel 文件（E-FILE-001）")


# ============ 字段校验小工具 ============

def _req(values: dict, col: str):
    value = str(values.get(col, "") or "").strip()
    if not value:
        raise RowError("E-VAL-001", f"{col}不能为空")
    return value


def _check_len(value: str, col: str, limit: int):
    if value and len(value) > limit:
        raise RowError("E-VAL-002", f"{col}超过 {limit} 字")


def _parse_bool(value: str, col: str) -> bool | None:
    text = (value or "").strip().lower()
    if not text or text == "未知":
        return None
    if text in ("是", "y", "yes", "true", "1", "有", "对"):
        return True
    if text in ("否", "n", "no", "false", "0", "无"):
        return False
    raise RowError("E-VAL-004", f"{col}只能填 是/否（当前：{text}）")


def _warn(out: dict, message: str) -> None:
    """记录一条提示：行仍然有效，但某些内容被忽略或按原样保存。"""
    out.setdefault("warnings", []).append(message)


def _bool_or_warn(out: dict, value: str, col: str) -> bool | None:
    try:
        return _parse_bool(value, col)
    except RowError as exc:
        if exc.code != "E-VAL-004":
            raise
        _warn(out, f"{col}的取值「{(value or '').strip()}」无法识别，已忽略")
        return None


def _enum_or_warn(out: dict, value: str, col: str, mapping: dict, optional: bool = True) -> str | None:
    """枚举字段：取值不在可选范围内时，选填字段忽略并提示，必填字段仍报错。"""
    try:
        return _map_enum(value, col, mapping, optional=optional)
    except RowError as exc:
        if optional and exc.code == "E-VAL-003":
            _warn(out, f"{col}的取值「{(value or '').strip()}」不在可选范围内，已忽略")
            return None
        raise


def _parse_mobile(value: str) -> str | None:
    """从单元格中取出手机号；没有返回 None。"""
    found = re.search(r"(?<!\d)1[3-9]\d{9}(?!\d)", re.sub(r"\D", "", value or ""))
    return found.group(0) if found else None


def _parse_contact(value: str) -> str | None:
    """从单元格中取出手机号或座机号；没有返回 None。"""
    text = (value or "").strip()
    if not text:
        return None
    mobile = _parse_mobile(text)
    if mobile:
        return mobile
    compact = re.sub(r"[\s\-－—–]", "", text)
    if _LANDLINE_RE.match(compact):
        return compact
    return None


def _parse_email(value: str) -> str | None:
    text = (value or "").strip()
    if not text:
        return None
    candidate = re.split(r"[;；,\s]+", text)[0]
    if _EMAIL_RE.match(candidate) and len(candidate) <= 64:
        return candidate
    return None


def _contact_or_warn(out: dict, value: str, col: str) -> str | None:
    """联系方式填了但格式无法识别时不拦截整行，只提示并忽略。"""
    contact = _parse_contact(value)
    if (value or "").strip() and not contact:
        _warn(out, f"{col}「{(value or '').strip()}」不是有效的手机号或座机号，已忽略")
    return contact


def _parse_int(value: str, col: str, lo: int, hi: int) -> int | None:
    text = (value or "").strip().replace(",", "")
    if not text:
        return None
    try:
        number = int(float(text))
    except ValueError as exc:
        raise RowError("E-VAL-005", f"{col}必须为整数：{value}") from exc
    if number < lo or number > hi:
        raise RowError("E-VAL-005", f"{col}超出范围 {lo}–{hi}：{value}")
    return number


def _parse_year(value: str, col: str, lo: int) -> int | None:
    number = _parse_int(value, col, lo, 2100)
    if number is not None and number > datetime.now().year:
        raise RowError("E-VAL-005", f"{col}不得晚于当前年份：{value}")
    return number


def _parse_ipv4(value: str, col: str) -> str:
    text = (value or "").strip()
    if not text:
        raise RowError("E-VAL-001", f"{col}不能为空")
    try:
        return str(ipaddress.IPv4Address(text))
    except ValueError as exc:
        raise RowError("E-VAL-002", f"{col}不是合法 IPv4：{text}") from exc


def _map_enum(value: str, col: str, mapping: dict, optional: bool = True) -> str | None:
    text = (value or "").strip()
    if not text:
        if optional:
            return None
        raise RowError("E-VAL-001", f"{col}不能为空")
    if text in mapping:
        return mapping[text]
    # 容错：「等保三级」「生产环境」这类写法只要能唯一对应到一个选项就接受
    compact = re.sub(r"\s+", "", text)
    if compact.upper() in mapping:
        return mapping[compact.upper()]
    hits = [k for k in mapping if not k.isascii() and k in compact]
    if len(hits) == 1:
        return mapping[hits[0]]
    hits = [k for k in mapping if not k.isascii() and len(compact) >= 2 and compact in k]
    if len(hits) == 1:
        return mapping[hits[0]]
    raise RowError("E-VAL-003", f"{col}不在枚举内：{text}（可选：{'/'.join(list(mapping)[:6])}）")


# 取值是部门名称、需要对应到组织节点的列
ORG_COLUMNS = frozenset({
    "所属单位", "所属单位/部门", "所属单位/部门（业务归属）", "网络安全责任单位", "安全责任单位", "运维单位",
    "运维单位/部门", "网络资产安全责任单位/部门", "资产信息维护单位", "资产信息维护单位2",
    "资产信息维护单位3", "部门", "应用运维单位/部门", "系统运维单位/部门",
    "中间件运维单位/部门", "数据库运维单位/部门",
})


def _norm_dept_name(value: str) -> str:
    """部门名称归一：去掉空白，统一括号写法。"""
    return re.sub(r"\s+", "", value or "").replace("（", "(").replace("）", ")").strip()


def _dept_leaf(value: str) -> str:
    """去掉层级前缀后的名称：``总部-运营中心`` → ``运营中心``。"""
    return re.split(r"[-—–/／>＞→»·]", _norm_dept_name(value))[-1]


def _norm_dept_path(value: str) -> str:
    """组织路径归一：``深圳市/运维单位/华为`` → ``深圳市 / 运维单位 / 华为``。"""
    parts = [part.strip() for part in re.split(r"\s*[/／]\s*", value or "") if part.strip()]
    return " / ".join(_norm_dept_name(part) for part in parts)


def _dept_code_suffix(value: str) -> str:
    """取出下拉选项末尾的编码：``深圳市 / 运维部 [12]`` → ``12``。"""
    matched = re.search(r"\[([^\[\]]+)\]\s*$", value or "")
    return matched.group(1).strip() if matched else ""


def _looks_like_dept_path(value: str) -> bool:
    return bool(re.search(r"[/／]", value or ""))


def _active_org_match(nodes: list[OrgNode]) -> tuple[OrgNode | None, str]:
    active = [node for node in nodes if node.status == "active"]
    if not active:
        return None, "DISABLED" if nodes else "NOT_FOUND"
    if len(active) > 1:
        return None, "AMBIGUOUS"
    return active[0], ""


def _org_index(db: Session) -> dict:
    """组织节点与部门对应关系的查询索引。

    加载全部节点比逐行查询快得多，因此按数据库会话缓存（``db.info`` 随会话结束而销毁）。
    """
    index = db.info.get("_import_org_index")
    if index is None:
        by_id: dict[int, OrgNode] = {}
        by_name: dict[str, list[OrgNode]] = {}
        by_leaf: dict[str, list[OrgNode]] = {}
        by_code: dict[str, OrgNode] = {}
        by_path: dict[str, list[OrgNode]] = {}
        for node in db.query(OrgNode).all():
            by_id[node.id] = node
            if node.code:
                by_code[node.code.strip().lower()] = node
            by_name.setdefault(_norm_dept_name(node.name), []).append(node)
            by_leaf.setdefault(_dept_leaf(node.name), []).append(node)
        path_index = {"by_id": by_id}
        for node in by_id.values():
            path = _org_path(node, path_index)
            if path:
                by_path.setdefault(_norm_dept_path(path), []).append(node)
        bindings = {
            b.dept_name.strip(): b.org_node_id
            for b in db.query(AssetImportDeptBinding).all()
        }
        index = {
            "by_id": by_id, "by_name": by_name, "by_leaf": by_leaf,
            "by_code": by_code, "by_path": by_path, "bindings": bindings,
        }
        db.info["_import_org_index"] = index
    return index


def _org_path(node: OrgNode | None, index: dict) -> str | None:
    """组织节点的上级路径：``深圳市 / 南山区 / 区教育局``。"""
    if node is None:
        return None
    names: list[str] = []
    current: OrgNode | None = node
    while current is not None and len(names) < 20:
        names.append(current.name)
        current = index["by_id"].get(current.parent_id)
    return " / ".join(reversed(names))


def _find_org(db: Session, name: str = "", code: str = "") -> tuple[OrgNode | None, str]:
    """查找部门对应的组织节点，返回 ``(节点, 原因)``。

    原因为空表示找到了（或没有给名称）；``NOT_FOUND`` / ``AMBIGUOUS`` / ``DISABLED`` 表示没找到。
    顺序：编码 → 选项末尾编码 → 完整路径 → 名称完全一致 → 去掉层级前缀后的名称。
    名称对应多个节点时直接判定为重名，不走手工对应关系。
    """
    index = _org_index(db)
    code_text = (code or "").strip()
    name_text = (name or "").strip()
    if code_text:
        node = index["by_code"].get(code_text.lower())
        if node is not None:
            return (node, "") if node.status == "active" else (None, "DISABLED")
        if not name_text:
            return None, "NOT_FOUND"
    if not name_text:
        return None, ""
    suffix_code = _dept_code_suffix(name_text)
    if suffix_code:
        node = index["by_code"].get(suffix_code.lower())
        if node is not None:
            return (node, "") if node.status == "active" else (None, "DISABLED")
        return None, "NOT_FOUND"
    # 单元格里直接填了组织编码的情况
    node = index["by_code"].get(name_text.lower())
    if node is not None:
        return (node, "") if node.status == "active" else (None, "DISABLED")
    if _looks_like_dept_path(name_text):
        path_nodes = index["by_path"].get(_norm_dept_path(name_text)) or []
        node, reason = _active_org_match(path_nodes)
        if node is not None or reason in {"AMBIGUOUS", "DISABLED"}:
            return node, reason
    nodes = index["by_name"].get(_norm_dept_name(name_text)) or []
    if nodes:
        node, reason = _active_org_match(nodes)
        if node is not None or reason == "AMBIGUOUS":
            return node, reason
        if reason == "DISABLED":
            return None, "DISABLED"
    if not _looks_like_dept_path(name_text):
        leaf_nodes = index["by_leaf"].get(_dept_leaf(name_text)) or []
        if leaf_nodes:
            node, reason = _active_org_match(leaf_nodes)
            if node is not None or reason in {"AMBIGUOUS", "DISABLED"}:
                return node, reason
    bound = index["bindings"].get(name_text)
    if bound is not None:
        node = index["by_id"].get(bound)
        if node is None:
            return None, "NOT_FOUND"
        return (node, "") if node.status == "active" else (None, "DISABLED")
    return None, "NOT_FOUND"


def _match_org(db: Session, name: str = "", code: str = "") -> int | None:
    """部门名称对应到组织节点；对应不到时给出可用于手工指定的错误码。"""
    node, reason = _find_org(db, name=name, code=code)
    if node is not None:
        return node.id
    label = (name or "").strip() or (code or "").strip()
    if reason == "NOT_FOUND":
        raise RowError("E-ORG-404", f"组织单位不存在：{label}")
    if reason == "AMBIGUOUS":
        raise RowError("E-ORG-AMB", f"组织单位名称对应多个组织节点：{label}")
    if reason == "DISABLED":
        raise RowError("E-ORG-403", f"组织单位已停用：{label}")
    return None


def _match_system(db: Session, name: str = "", code: str = "") -> BusinessSystem | None:
    """按编码 / 规范化名称 / 别名匹配有效系统。"""
    code_text = (code or "").strip()
    name_text = (name or "").strip()
    if code_text:
        system = (
            db.query(BusinessSystem)
            .filter(BusinessSystem.system_code == code_text)
            .first()
        )
        if system is not None:
            return system
    if not name_text:
        return None
    lowered = name_text.lower()
    system = (
        db.query(BusinessSystem)
        .filter(
            func.lower(func.btrim(BusinessSystem.system_name)) == lowered,
            BusinessSystem.status != "MERGED",
        )
        .first()
    )
    if system is not None:
        return system
    alias = (
        db.query(BusinessSystemAlias)
        .filter(BusinessSystemAlias.normalized_alias == lowered)
        .first()
    )
    if alias is not None:
        return db.query(BusinessSystem).filter(BusinessSystem.id == alias.system_id).first()
    return None


def _next_batch_no(db: Session) -> str:
    day = datetime.now().strftime("%Y%m%d")
    prefix = f"IMP-{day}-"
    last = (
        db.query(func.max(AssetImportBatch.batch_no))
        .filter(AssetImportBatch.batch_no.like(f"{prefix}%"))
        .scalar()
    )
    seq = 1
    if last:
        try:
            seq = int(str(last).rsplit("-", 1)[-1]) + 1
        except ValueError:
            seq = 1
    return f"{prefix}{seq:04d}"


# ============ 各模板行校验 ============

def _norm_text(value: str) -> str:
    """比较用的归一：去掉空白，全角括号转半角，不区分大小写。"""
    return re.sub(r"\s+", "", value or "").replace("（", "(").replace("）", ")").lower()


def _pick_option(value: str | None, col: str, options, *, required: bool = True) -> str | None:
    """在可选值里精确选一个（归一后比较），返回规范写法；选填且未填返回 None。"""
    text = (value or "").strip()
    if not text:
        if required:
            raise RowError("E-VAL-001", f"{col}不能为空")
        return None
    wanted = _norm_text(text)
    for option in options:
        if _norm_text(option) == wanted:
            return option
    raise RowError("E-VAL-003", f"{col}不在可选范围内：{text}（可选：{'、'.join(options)}）")


def _pick_multi(value: str | None, col: str, options) -> list[str]:
    """一格里的多个值（顿号、逗号、换行分隔）逐个在可选值里选，返回去重后的规范写法。"""
    items = [item for item in _split_multi(value or "") if item.strip()]
    if not items:
        raise RowError("E-VAL-001", f"{col}不能为空")
    picked: list[str] = []
    for item in items:
        found = _pick_option(item, col, options)
        if found not in picked:
            picked.append(found)
    return picked


def _dept_id(db: Session, values: dict, col: str, *, required: bool = True) -> int | None:
    """部门列：名称对上且只有一条时自动绑定；重名或找不到时这一行失败，等人处理。"""
    name = (values.get(col) or "").strip()
    if not name:
        if required:
            raise RowError("E-VAL-001", f"{col}不能为空")
        return None
    return _match_org(db, name=name)


def _person_name(values: dict, col: str, *, required: bool = True, limit: int = 32) -> str | None:
    """负责人列只填姓名，不对平台账号。"""
    name = (values.get(col) or "").strip()
    if not name:
        if required:
            raise RowError("E-VAL-001", f"{col}不能为空")
        return None
    return name[:limit]


def _text_field(out: dict, values: dict, col: str, key: str, limit: int, *, required: bool = False) -> None:
    raw = (values.get(col) or "").strip()
    if not raw:
        if required:
            raise RowError("E-VAL-001", f"{col}不能为空")
        return
    if len(raw) > limit:
        _warn(out, f"{col}超过 {limit} 字，已截断")
        raw = raw[:limit]
    out[key] = raw


def _system_envs(db: Session, system_name: str, file_envs: dict) -> set[str] | None:
    """系统已填的部署环境（编码）：优先取同一文件「信息系统信息」里的，没有则取平台里的。"""
    envs = file_envs.get(system_name.lower())
    if envs:
        return set(envs)
    system = _match_system(db, name=system_name)
    if system is not None and system.deploy_env:
        return {system.deploy_env}
    return None


def _require_envs_within(col: str, picked: list[str], allowed: set[str] | None) -> None:
    if allowed is None:
        return
    if any(item not in allowed for item in picked):
        names = {code: name for name, code in DEPLOY_ENV_MAP.items() if not code.isascii()}
        raise RowError(
            "E-VAL-003",
            f"{col}只能在该系统已填的部署环境里选择（已填：{'、'.join(names.get(c, c) for c in sorted(allowed))}）",
        )


def _validate_system_row(db: Session, values: dict) -> dict:
    """「信息系统信息」一行。"""
    out: dict = {}
    name = _req(values, "系统名称")
    _check_len(name, "系统名称", 128)
    out["system_name"] = name
    # 立项年份：四位年份写入年份；CLXT 也放行
    year_raw = _req(values, "立项年份")
    if _norm_text(year_raw) == "clxt":
        out["project_year_text"] = "CLXT"
    elif re.fullmatch(r"(?:19|20)\d{2}", year_raw):
        out["project_year"] = _parse_year(year_raw, "立项年份", 1990)
    else:
        raise RowError("E-VAL-005", f"立项年份需填四位年份或 CLXT（当前：{year_raw}）")
    out["category_l1"] = SYSTEM_CATEGORY_MAP[
        _pick_option(values.get("系统分类"), "系统分类", _SYSTEM_CATEGORY_OPTIONS)
    ]
    _text_field(out, values, "系统二级分类", "category_l2", 64, required=True)
    env_names = _pick_multi(values.get("部署环境"), "部署环境", _DEPLOY_ENV_OPTIONS)
    out["deploy_envs"] = [DEPLOY_ENV_MAP[item] for item in env_names]
    out["deploy_env"] = out["deploy_envs"][0]
    location = (values.get("部署位置") or "").strip()
    if location:
        out["deploy_location"] = _pick_option(location, "部署位置", list(DEPLOY_LOCATION_MAP))
    out["system_status"] = _pick_option(values.get("系统状态"), "系统状态", SYSTEM_STATUS_OPTIONS)
    out["system_type"] = SYSTEM_TYPE_MAP[_pick_option(values.get("系统类型"), "系统类型", list(SYSTEM_TYPE_MAP))]
    mlps = _pick_option(values.get("等保级别"), "等保级别", list(MLPS_LEVEL_MAP) + list(MLPS_UNRATED))
    if mlps in MLPS_LEVEL_MAP:
        out["mlps_level"] = MLPS_LEVEL_MAP[mlps]
    else:
        out["mlps_level_text"] = mlps
    _text_field(out, values, "等保名称", "mlps_name", 128, required=True)
    is_critical = _bool_or_warn(out, values.get("是否关基", ""), "是否关基")
    if is_critical is not None:
        out["is_critical_infra"] = is_critical
    _text_field(out, values, "等保备案编号", "mlps_record_no", 64, required=True)
    _text_field(out, values, "等保测评情况", "mlps_evaluated", 16, required=True)
    urls = [u.strip().lower() for u in _split_multi(_req(values, "访问地址/域名")) if u.strip()]
    out["access_urls"] = list(dict.fromkeys(urls))
    out["biz_org_id"] = _dept_id(db, values, "所属单位/部门")
    out["biz_owner"] = _person_name(values, "业务负责人")
    out["ops_org_id"] = _dept_id(db, values, "运维单位/部门")
    out["ops_owner"] = _person_name(values, "运维负责人")
    out["net_sec_org_id"] = _dept_id(db, values, "网络资产安全责任单位/部门")
    out["net_sec_owner"] = _person_name(values, "安全责任人")
    _text_field(out, values, "备注", "remark", 500)
    return out


def _validate_subsystem_row(db: Session, values: dict, file_envs: dict) -> dict:
    """「子系统信息」一行。部署环境只能在该系统已填的范围内选。"""
    out: dict = {}
    system_name = _req(values, "系统名称")
    _check_len(system_name, "系统名称", 128)
    out["system_name"] = system_name
    sub_name = _req(values, "子系统名称")
    _check_len(sub_name, "子系统名称", 64)
    out["subsystem_name"] = sub_name
    _text_field(out, values, "系统二级分类", "category_l2", 64, required=True)
    env_names = _pick_multi(values.get("部署环境"), "部署环境", _DEPLOY_ENV_OPTIONS)
    out["deploy_envs"] = [DEPLOY_ENV_MAP[item] for item in env_names]
    out["deploy_env"] = out["deploy_envs"][0]
    _require_envs_within("部署环境", out["deploy_envs"], _system_envs(db, system_name, file_envs))
    out["subsystem_status"] = _pick_option(values.get("子系统状态"), "子系统状态", SUBSYSTEM_STATUS_OPTIONS)
    urls = [u.strip().lower() for u in _split_multi(_req(values, "访问地址/域名")) if u.strip()]
    out["access_urls"] = list(dict.fromkeys(urls))
    out["org_node_id"] = _dept_id(db, values, "所属单位/部门")
    out["biz_owner"] = _person_name(values, "业务负责人")
    out["ops_org_id"] = _dept_id(db, values, "运维单位/部门")
    out["ops_owner"] = _person_name(values, "运维负责人")
    out["net_sec_org_id"] = _dept_id(db, values, "网络资产安全责任单位/部门")
    out["net_sec_owner"] = _person_name(values, "安全责任人")
    _text_field(out, values, "备注", "remark", 500)
    return out


def _split_multi(value: str) -> list[str]:
    """按换行、分号、逗号、顿号拆开一格里的多个值。"""
    return [item.strip() for item in re.split(r"[\r\n;；,，、]+", value or "") if item.strip()]


def _room_name_candidates(text: str) -> list[str]:
    """模板参考页里停用机房写成「机房名称（停用）」，和机房名称本身指同一个机房。"""
    key = text.strip()
    stripped = re.sub(r"[（(]\s*停用\s*[)）]\s*$", "", key).strip()
    return [stripped, key] if stripped and stripped != key else [key]


def _find_room_by_status(db: Session, text: str, *, disabled: bool) -> ServerRoom | None:
    for key in _room_name_candidates(text):
        rooms = (
            db.query(ServerRoom)
            .filter(or_(ServerRoom.room_name == key, func.lower(ServerRoom.room_code) == key.lower()))
            .all()
        )
        hit = next((r for r in rooms if (r.status == "DISABLED") == disabled), None)
        if hit is not None:
            return hit
    return None


def _find_room(db: Session, text: str) -> ServerRoom | None:
    """所属机房按名称或编码对应；只认在用机房（停用的走确认流程，不直接绑定）。"""
    return _find_room_by_status(db, text, disabled=False)


def _find_room_disabled(db: Session, text: str) -> ServerRoom | None:
    return _find_room_by_status(db, text, disabled=True)


def _bind_room(db: Session, out: dict, room_name: str) -> None:
    """所属机房绑定：在用直接通过；停用记 room_disabled 待确认；完全对不上该行失败。"""
    room = _find_room(db, room_name)
    if room is not None:
        out["room_id"] = room.id
        return
    disabled = _find_room_disabled(db, room_name)
    if disabled is not None:
        out["room_id"] = disabled.id
        out["room_disabled"] = disabled.room_name
        return
    raise RowError("E-ROOM-404", f"所属机房「{room_name}」不存在，请先在机房信息管理中维护")


def _asset_room(db: Session, out: dict, values: dict) -> None:
    """通用导入的所属机房列：统一绑定规则（在用通过 / 停用待确认 / 对不上失败）。"""
    room_name = (values.get("所属机房") or "").strip()
    if room_name:
        _bind_room(db, out, room_name)


def _asset_mac(out: dict, values: dict) -> None:
    """MAC 的判断与台账用同一套规则（``clean_mac``）：全零、广播、组播地址不算 MAC。

    填了但不是有效地址的拒收这一行，不按「没填」放行；否则这里写进台账的值
    和台账自己的判断不一致，查重会得出不同结论。
    """
    from app.core.asset_cleaners import clean_mac

    raw = (values.get("MAC地址") or "").strip()
    if not raw:
        return
    mac = clean_mac(raw)
    # clean_mac 对写不成 12 位十六进制的值原样返回，所以这里再看一次位数
    if len(mac.replace(":", "")) != 12:
        raise RowError("E-VAL-002", f"MAC地址不是有效的网卡地址（全零、广播、组播或写法不对）：{raw}")
    out["mac"] = mac


def _fallback_category_records() -> list[dict]:
    name_to_code = {name: code for code, name in CATEGORY_LABELS.items() if code != "SERVER_LEGACY"}
    return [
        {"code": name_to_code.get(name, name), "name": name, "children": [{"name": child} for child in children]}
        for name, children in ASSET_CATEGORY_L2.items()
    ]


def _category_records(db: Session | None) -> list[dict]:
    """分类标签里的一级类型。库不可用时退回内置清单。"""
    if db is None:
        return _fallback_category_records()
    from app.core.asset_categories import category_tree

    try:
        records = category_tree(db, active_only=True)
    except Exception:
        db.rollback()
        return _fallback_category_records()
    return records or _fallback_category_records()


def _import_l2(code: str | None, children: list) -> list[str]:
    names = [child["name"] if isinstance(child, dict) else str(child) for child in children]
    # 终端导入仍只接受信创、非信创；分类标签里的「其他」不进导入模板
    if code == "TERMINAL":
        return list(TERMINAL_L2)
    return names


def _category_map(db: Session | None) -> dict[str, list[str]]:
    """导入使用分类标签页维护的当前名称和细分类型。终端二级固定为信创、非信创。"""
    mapping = {
        item["name"]: _import_l2(item.get("code"), item.get("children") or [])
        for item in _category_records(db)
        if item.get("name")
    }
    return mapping or {
        item["name"]: _import_l2(item.get("code"), item.get("children") or [])
        for item in _fallback_category_records()
    }


def _category_name_of(db: Session | None, code: str) -> str:
    for item in _category_records(db):
        if item.get("code") == code:
            return item["name"]
    return CATEGORY_LABELS.get(code, code)


def _resolve_category_code(db: Session | None, raw: str | None) -> str | None:
    """一级分类接受编码、分类标签当前名称，以及改名前的旧中文名。"""
    text = (raw or "").strip()
    if not text:
        return None
    if text in CATEGORY_LABELS and text != "SERVER_LEGACY":
        return text
    if text == "SERVER_LEGACY":
        return "PHYSICAL"
    wanted = _norm_text(text)
    for item in _category_records(db):
        code = item.get("code")
        if code and (_norm_text(code) == wanted or _norm_text(item.get("name") or "") == wanted):
            return code
    for code, name in CATEGORY_LABELS.items():
        if _norm_text(name) == wanted:
            return "PHYSICAL" if code == "SERVER_LEGACY" else code
    return None


def _allowed_category_codes(allowed_l1, db: Session | None) -> list[str]:
    codes = []
    for item in allowed_l1:
        code = item if item in CATEGORY_LABELS else _resolve_category_code(db, str(item))
        if code and code not in codes:
            codes.append(code)
    return codes


def _device_category_map(mapping: dict[str, list[str]], db: Session | None = None) -> dict[str, list[str]]:
    names = {
        item["name"] for item in _category_records(db)
        if item.get("code") in DEVICE_CATEGORY_CODES and item.get("name")
    }
    return {name: children for name, children in mapping.items() if name in names}


def _category_l2_options(db: Session | None, code: str) -> list[str]:
    if code == "TERMINAL":
        return list(TERMINAL_L2)
    for item in _category_records(db):
        if item.get("code") == code:
            return _import_l2(code, item.get("children") or [])
    legacy = CATEGORY_LABELS.get(code)
    return list(ASSET_CATEGORY_L2.get(legacy or "", []))


def _validate_category(values: dict, allowed_l1, db: Session | None = None) -> tuple[str, str]:
    """资产一级、二级分类必须对得上：一级在给定范围内，二级是该一级下启用中的细分类型。"""
    raw = (values.get("资产一级分类") or "").strip()
    if not raw:
        raise RowError("E-VAL-001", "资产一级分类不能为空")
    allowed = _allowed_category_codes(allowed_l1, db)
    code = _resolve_category_code(db, raw)
    if code not in allowed:
        options = [_category_name_of(db, item) for item in allowed]
        raise RowError("E-VAL-003", f"资产一级分类不在可选范围内：{raw}（可选：{'、'.join(options)}）")
    l2 = _pick_option(values.get("资产二级分类"), "资产二级分类", _category_l2_options(db, code))
    return code, l2


def _validate_ip_asset_fields(
    db: Session, values: dict, out: dict, *, allowed_l1, require_external_ip: bool,
) -> None:
    """关联IP资产信息、设备资产共用的资产字段：名称、内网IP、分类、互联网出口IP及选填硬件信息。"""
    name = _req(values, "资产名称")
    _check_len(name, "资产名称", 255)
    out["asset_name"] = name
    out["ip"] = _parse_ipv4((values.get("内网IP") or "").strip(), "内网IP")
    code, l2 = _validate_category(values, allowed_l1, db)
    out["category_l1"] = code
    out["category_l2"] = l2
    if require_external_ip:
        raw = _req(values, "互联网出口IP")
        if len(raw) > 256:
            _warn(out, "互联网出口IP超过 256 字，已截断")
        out["ip_external"] = re.sub(r"\s+", "", raw)[:256]
    eip = (values.get("EIP") or "").strip()
    if eip:
        out.setdefault("extra_fields", {})["eip"] = re.sub(r"\s+", "", eip)[:256]
    for key, col, limit in (
        ("cabinet", "机柜", 32),
        ("u_position", "U位", 32),
        ("device_vendor", "设备厂商", 64),
        ("device_model", "设备型号", 64),
    ):
        _text_field(out, values, col, key, limit)
    _asset_mac(out, values)
    # 所属机房若填：在用直接通过；停用记待确认；完全对不上该行失败
    room_name = (values.get("所属机房") or "").strip()
    if room_name:
        _bind_room(db, out, room_name)


def _validate_security_owner(db: Session, values: dict, out: dict) -> None:
    """网络资产安全责任单位/部门、安全责任人（两列都必填）。"""
    out["net_sec_org_id"] = _dept_id(db, values, "网络资产安全责任单位/部门")
    _text_field(out, values, "网络资产安全责任单位/部门", "network_security_dept", 128)
    out["security_owner"] = _person_name(values, "安全责任人")


def _validate_link_ip_row(
    db: Session, values: dict, file_systems: set[str], file_subsystems: set[tuple[str, str]],
    file_sub_envs: dict, file_envs: dict,
) -> dict:
    """「关联IP资产信息」一行：资产随文件一起建档，并挂到系统 / 子系统。"""
    out: dict = {}
    system_name = _req(values, "系统名称")
    _require_system_in_file(db, system_name, file_systems)
    out["system_name"] = system_name
    system = _match_system(db, name=system_name)
    if system is not None:
        out["system_id"] = system.id
    # 该系统填了子系统时这一列必填，且必须是已有的子系统名称
    sub_name = (values.get("子系统名称") or "").strip()
    key = (system_name.lower(), sub_name.lower())
    system_has_subs = any(item[0] == system_name.lower() for item in file_subsystems) or (
        system is not None
        and db.query(BusinessSubsystem.id).filter(BusinessSubsystem.system_id == system.id).first() is not None
    )
    if not sub_name:
        if system_has_subs:
            raise RowError("E-VAL-001", "该系统已填写子系统，子系统名称不能为空")
    else:
        in_file = key in file_subsystems
        if not in_file and system is not None:
            sub = (
                db.query(BusinessSubsystem)
                .filter(BusinessSubsystem.system_id == system.id, BusinessSubsystem.subsystem_name == sub_name)
                .first()
            )
            if sub is not None:
                in_file = True
                out["subsystem_id"] = sub.id
        if not in_file:
            raise RowError("E-SUB-404", f"子系统不存在：{sub_name}")
        out["subsystem_name"] = sub_name
    env = DEPLOY_ENV_MAP[_pick_option(values.get("部署环境"), "部署环境", _DEPLOY_ENV_OPTIONS)]
    out["deploy_env"] = env
    allowed = file_sub_envs.get(key) if sub_name else None
    _require_envs_within("部署环境", [env], allowed or _system_envs(db, system_name, file_envs))
    allowed = tuple(
        item["code"] for item in _category_records(db)
        if item.get("code") and item["code"] != "SERVER_LEGACY"
    )
    _validate_ip_asset_fields(db, values, out, allowed_l1=allowed, require_external_ip=True)
    tag = _pick_option(values.get("标签"), "标签", ASSET_TAG_OPTIONS, required=False)
    domains = [d.strip().lower() for d in _split_multi(values.get("域名") or "") if d.strip()]
    if domains and tag != "Web应用":
        raise RowError("E-VAL-002", "域名只能在标签为 Web应用 时填写")
    if tag:
        out.setdefault("extra_fields", {})["tags"] = [tag]
    if domains:
        out["domains"] = list(dict.fromkeys(domains))
    ops_org_id = _dept_id(db, values, "系统运维单位/部门", required=False)
    if ops_org_id is not None:
        out["system_ops_org_id"] = ops_org_id
        _text_field(out, values, "系统运维单位/部门", "system_ops_dept", 128)
    out["system_ops_owner"] = _person_name(values, "系统运维单位运维负责人", required=False, limit=64)
    _validate_security_owner(db, values, out)
    # 所属云必填，不校验可选值，用户填写什么就是什么
    _text_field(out, values, "所属云", "cloud", 64, required=True)
    _text_field(out, values, "备注", "remark", 2000)
    # 这张表没有单独的所属单位：台账归属取系统运维单位，没填时取网络资产安全责任单位
    out["org_node_id"] = ops_org_id if ops_org_id is not None else out["net_sec_org_id"]
    # 系统必须能关联上（写入时系统已随同一个文件入库）
    out["require_system"] = True
    return out


def _validate_device_row(db: Session, values: dict) -> dict:
    """设备资产模板一行。设备表没有单独的所属单位，归属取应用运维单位/部门。"""
    out: dict = {}
    _validate_ip_asset_fields(db, values, out, allowed_l1=DEVICE_CATEGORY_CODES, require_external_ip=True)
    org_id = _dept_id(db, values, "应用运维单位/部门")
    out["org_node_id"] = org_id
    out["app_ops_org_id"] = org_id
    _text_field(out, values, "应用运维单位/部门", "app_ops_dept", 128)
    out["app_ops_owner"] = _person_name(values, "应用运维单位运维负责人", limit=64)
    out.setdefault("net_sec_org_id", org_id)
    _validate_security_owner(db, values, out)
    _text_field(out, values, "备注", "remark", 2000)
    return out


def _validate_terminal_row(db: Session, values: dict) -> dict:
    """终端资产模板一行。一级分类必须是终端资产，二级分类取分类标签里该类型下启用的细分类型。"""
    out: dict = {}
    name = _req(values, "资产名称")
    _check_len(name, "资产名称", 255)
    out["asset_name"] = name
    out["ip"] = _parse_ipv4((values.get("内网IP") or "").strip(), "内网IP")
    _, l2 = _validate_category(values, ("TERMINAL",), db)
    out["category_l1"] = "TERMINAL"
    out["category_l2"] = l2
    out["org_node_id"] = _dept_id(db, values, "所属单位/部门")
    _asset_mac(out, values)
    _text_field(out, values, "终端分组", "terminal_group", 128, required=True)
    user = _person_name(values, "终端使用人", required=False)
    if user:
        out["terminal_user"] = user
    return out


_OWNER_UNIT_COLUMNS = ("所属单位", "应用运维单位/部门", "系统运维单位/部门", "网络安全责任单位")


def _validate_tpl08(db: Session, values: dict) -> dict:
    """资产导入（TPL-08）：必填只有资产名称、IP、资产分类和归属单位，其余字段能填多少填多少。"""
    out: dict = {}
    name = _req(values, "资产名称")
    _check_len(name, "资产名称", 255)
    out["asset_name"] = name
    # 一格里填了多个 IP 时，第一个作为主 IP，其余保存在扩展字段里
    ips = [ip for ip in re.split(r"[\s;；,，、]+", values.get("IP") or "") if ip]
    out["ip"] = _parse_ipv4(ips[0] if ips else "", "IP")
    if len(ips) > 1:
        out.setdefault("extra_fields", {})["other_ips"] = ips[1:]
        _warn(out, f"IP 一格里填了 {len(ips)} 个地址，以第一个「{ips[0]}」作为主 IP")
    raw_l1 = (values.get("资产一级分类") or "").strip()
    if not raw_l1:
        raise RowError("E-VAL-001", "资产一级分类不能为空")
    category = _resolve_category_code(db, raw_l1)
    if not category or category == "SERVER_LEGACY":
        options = [_category_name_of(db, item["code"]) for item in _category_records(db) if item.get("code")]
        raise RowError("E-VAL-003", f"资产一级分类不在可选范围内：{raw_l1}（可选：{'、'.join(options)}）")
    out["category_l1"] = category
    category_l2 = (values.get("资产二级分类") or "").strip()
    if category_l2:
        _check_len(category_l2, "资产二级分类", 64)
        options = _category_l2_options(db, category)
        category_l2 = _pick_option(category_l2, "资产二级分类", options)
        out["category_l2"] = category_l2
        if category == "TERMINAL" and category_l2 in TERMINAL_SUBTYPE_MAP:
            out["subtype_tag"] = TERMINAL_SUBTYPE_MAP[category_l2]
    owner_col = next((col for col in _OWNER_UNIT_COLUMNS if (values.get(col) or "").strip()), None)
    if owner_col is None:
        raise RowError("E-VAL-001", "所属单位、应用运维单位/部门、系统运维单位/部门、网络安全责任单位至少填一个")
    out["org_node_id"] = _match_org(db, name=values[owner_col])
    # 应用运维单位、网络安全责任单位能对应上组织节点的一并记下
    for key, col in (("app_ops_org_id", "应用运维单位/部门"), ("net_sec_org_id", "网络安全责任单位")):
        node, _reason = _find_org(db, name=(values.get(col) or "").strip())
        if node is not None:
            out[key] = node.id
    out.setdefault("net_sec_org_id", out["org_node_id"])
    # 旧版模板的部署环境可以一格多选，取第一个值
    env_items = [item for item in _split_multi(values.get("部署环境") or "") if item.strip()]
    env = _enum_or_warn(out, env_items[0] if env_items else "", "部署环境", DEPLOY_ENV_MAP)
    out["deploy_env"] = env or "PROD"
    # 系统 / 子系统：对得上就建立关联，对不上只保存名称
    system_name = (values.get("系统名称") or "").strip()
    subsystem_name = (values.get("子系统名称") or "").strip()
    system = _match_system(db, name=system_name) if system_name else None
    if system is not None:
        out["system_id"] = system.id
        out["system_name"] = system.system_name
        sub = None
        if subsystem_name:
            sub = (
                db.query(BusinessSubsystem)
                .filter(
                    BusinessSubsystem.system_id == system.id,
                    BusinessSubsystem.subsystem_name == subsystem_name,
                )
                .first()
            )
        if sub is not None:
            out["subsystem_id"] = sub.id
            out["subsystem_name"] = sub.subsystem_name
        elif subsystem_name:
            out["subsystem_name"] = subsystem_name[:128]
            _warn(out, f"子系统「{subsystem_name}」不属于系统「{system_name}」，资产只关联到系统")
    elif system_name:
        out["system_name"] = system_name[:128]
        if subsystem_name:
            out["subsystem_name"] = subsystem_name[:128]
    _asset_mac(out, values)
    for key, col, limit in (
        ("cabinet", "机柜", 32),
        ("u_position", "U位", 32),
        ("device_vendor", "设备厂商", 64),
        ("device_model", "设备型号", 64),
        ("serial_no", "序列号", 64),
        ("os_name", "操作系统", 128),
        ("app_ops_dept", "应用运维单位/部门", 128),
        ("middleware_ops_dept", "中间件运维单位/部门", 128),
        ("db_ops_dept", "数据库运维单位/部门", 128),
        ("system_ops_dept", "系统运维单位/部门", 128),
        ("network_security_dept", "网络安全责任单位", 128),
        ("cloud", "所属云", 64),
        ("terminal_group", "终端分组", 128),
        ("location", "地理位置", 255),
        ("ip_external", "外网IP", 256),
        ("ip_internal", "云内IP", 256),
    ):
        raw = (values.get(col) or "").strip()
        if raw:
            out[key] = raw[:limit]
    for key, col in (
        ("app_ops_owner", "应用运维负责人"),
        ("middleware_ops_owner", "中间件运维负责人"),
        ("db_ops_owner", "数据库运维负责人"),
        ("system_ops_owner", "系统运维负责人"),
        ("biz_owner", "业务负责人"),
    ):
        raw = (values.get(col) or "").strip()
        if raw:
            out[key] = raw[:64]
    owner = (values.get("安全责任人") or "").strip()
    if owner:
        out["security_owner"] = owner[:32]
    # 列表「负责人」一栏显示应用运维负责人；没有填时用业务负责人
    if not out.get("app_ops_owner"):
        out["app_ops_owner"] = out.get("biz_owner")
    user = (values.get("使用人") or "").strip()
    if user:
        out["terminal_user"] = user[:32]
    phone = _contact_or_warn(out, values.get("使用人手机号", ""), "使用人手机号")
    if phone:
        out["terminal_user_phone"] = phone
    risk = _enum_or_warn(out, values.get("风险标签"), "风险标签", RISK_MAP)
    if risk:
        out["risk_tag"] = risk
    domains = [d.lower() for d in _split_multi(values.get("域名") or "")]
    if domains:
        out["domains"] = domains
    tags = _split_multi(values.get("标签") or "")
    alert_tags = _split_multi(values.get("告警标签") or "")
    if tags or alert_tags:
        extra = out.setdefault("extra_fields", {})
        if tags:
            extra["tags"] = tags
        if alert_tags:
            extra["alert_tags"] = alert_tags
    _asset_room(db, out, values)
    # 旧版模板里「备注」列可能被识别成「说明」
    remark = (values.get("备注") or values.get("说明") or "").strip()
    if remark:
        out["remark"] = remark[:2000]
    return out


def _normalize_values(values: dict) -> tuple[dict, list[str]]:
    """把业务方 Excel 里常见的写法整理成校验可用的值，返回 ``(整理后的值, 提示)``。"""
    out = dict(values)
    notes: list[str] = []

    urls = _split_multi(out.get("访问地址/域名") or "")
    if urls:
        out["访问地址/域名"] = ";".join(urls)

    record_no = re.sub(r"\s*[\r\n]+\s*", "; ", (out.get("等保备案编号") or "").strip())
    if record_no:
        out["等保备案编号"] = record_no

    for col in ("内网IP", "互联网出口IP", "EIP", "IP", "外网IP", "云内IP"):
        if out.get(col):
            out[col] = re.sub(r"\s+", "", out[col])
    return out, notes


def _validate_tpl05(db: Session, values: dict) -> dict:
    out: dict = {}
    name = _req(values, "网段名称")
    if len(name) < 2 or len(name) > 64:
        raise RowError("E-VAL-002", "网段名称需 2–64 字")
    out["segment_name"] = name
    cidr_raw = _req(values, "CIDR")
    try:
        net = ipaddress.ip_network(cidr_raw, strict=False)
    except ValueError as exc:
        raise RowError("E-SEG-CIDR", f"CIDR 非法：{cidr_raw}") from exc
    if str(net) != cidr_raw:
        out["normalized_cidr"] = str(net)
    out["cidr"] = str(net)
    org_name = _req(values, "所属单位")
    out["org_node_id"] = _match_org(db, name=org_name)
    dept = (values.get("部门") or "").strip()
    if dept:
        out["dept_node_id"] = _match_org(db, name=dept)
    systems = [s.strip() for s in (values.get("关联业务系统") or "").split(";") if s.strip()]
    if systems:
        out["systems"] = list(dict.fromkeys(systems))
    vlan = _parse_int(values.get("VLAN"), "VLAN", 1, 4094)
    if vlan:
        out["vlan"] = str(vlan)
    gateway = (values.get("网关") or "").strip()
    if gateway:
        try:
            gw = ipaddress.IPv4Address(gateway)
        except ValueError as exc:
            raise RowError("E-VAL-012", f"网关不是合法 IPv4：{gateway}") from exc
        if gw not in net or gw == net.network_address or gw == net.broadcast_address:
            raise RowError("E-VAL-012", f"网关 {gateway} 不在网段 {net} 内")
        out["gateway"] = str(gw)
    out["status"] = _map_enum(values.get("状态"), "状态", STATUS_MAP) or "ACTIVE"
    remark = (values.get("备注") or "").strip()
    if remark:
        _check_len(remark, "备注", 500)
        out["remark"] = remark
    return out


def _validate_tpl06(db: Session, values: dict) -> dict:
    out: dict = {}
    code = _req(values, "机房编码").upper()
    if not _ROOM_CODE_RE.match(code):
        raise RowError("E-VAL-002", f"机房编码只能包含大写字母、数字、短横线：{code}")
    out["room_code"] = code
    name = _req(values, "机房名称")
    if len(name) < 2 or len(name) > 64:
        raise RowError("E-VAL-002", "机房名称需 2–64 字")
    out["room_name"] = name
    location = (values.get("地理位置") or "").strip()
    if location:
        _check_len(location, "地理位置", 200)
        out["location"] = location
    # 状态只收「在用 / 停用」，旧值「启用」按在用处理
    out["status"] = _map_enum(values.get("状态"), "状态", ROOM_STATUS_MAP) or "ACTIVE"
    remark = (values.get("备注") or "").strip()
    if remark:
        _check_len(remark, "备注", 500)
        out["remark"] = remark
    return out


def _validate_tpl07(db: Session, values: dict, extra_columns: list[str]) -> dict:
    out: dict = {}
    api_name = _req(values, "API名称")
    if len(api_name) < 2 or len(api_name) > 128:
        raise RowError("E-VAL-002", "API名称需 2–128 字")
    out["api_name"] = api_name
    desc = (values.get("描述") or "").strip()
    if desc:
        _check_len(desc, "描述", 500)
        out["description"] = desc
    system_name = _req(values, "业务系统")
    system = _match_system(db, name=system_name)
    if system is None:
        raise RowError("E-SYS-404", f"业务系统不存在：{system_name}")
    out["system_id"] = system.id
    url = _req(values, "URL")
    if not re.match(r"^https?://\S+$", url, re.IGNORECASE) or len(url) > 512:
        raise RowError("E-VAL-013", f"URL 必须为 http/https 绝对地址：{url}")
    out["api_url"] = url
    method = _req(values, "请求方式").upper()
    if method not in API_METHOD_ENUM:
        raise RowError("E-VAL-003", f"请求方式不在枚举内：{method}")
    out["http_method"] = method
    protocol = (values.get("传输协议") or "").strip().upper()
    if not protocol:
        protocol = "HTTPS" if url.lower().startswith("https://") else "HTTP"
    if protocol not in ("HTTPS", "HTTP", "OTHER"):
        raise RowError("E-VAL-003", f"传输协议不在枚举内：{protocol}")
    out["transport_protocol"] = protocol
    scope = _map_enum(values.get("开放范围"), "开放范围", API_SCOPE_MAP)
    if scope:
        out["exposure_scope"] = scope
    targets = (values.get("调用对象") or "").strip()
    if targets:
        _check_len(targets, "调用对象", 200)
        out["call_targets"] = targets
    caller_count = _parse_int(values.get("调用方数量"), "调用方数量", 0, 10**9)
    if caller_count is not None:
        out["caller_count"] = caller_count
    daily_calls = _parse_int(values.get("日均调用"), "日均调用", 0, 10**12)
    if daily_calls is not None:
        out["daily_calls"] = daily_calls
    auth = _map_enum(values.get("认证方式"), "认证方式", API_AUTH_MAP)
    if auth:
        out["auth_method"] = auth
    granularity = _map_enum(values.get("鉴权粒度"), "鉴权粒度", API_GRANULARITY_MAP)
    if granularity:
        out["authz_granularity"] = granularity
    risk = _map_enum(values.get("未授权风险"), "未授权风险", API_RISK_MAP)
    if risk:
        out["unauth_risk"] = risk
    sensitive = _parse_bool(values.get("敏感数据", ""), "敏感数据")
    if sensitive is not None:
        out["sensitive_data"] = sensitive
    level = (values.get("敏感级别") or "").strip()
    if level:
        _check_len(level, "敏感级别", 16)
        out["sensitive_level"] = level
    desens = _map_enum(values.get("脱敏"), "脱敏", DESENSITIZED_MAP)
    if desens:
        out["desensitized"] = desens
    waf = _parse_bool(values.get("WAF网关", ""), "WAF网关")
    if waf is not None:
        out["waf_gateway"] = waf
    limited = _parse_bool(values.get("限流", ""), "限流")
    if limited is not None:
        out["rate_limited"] = limited
    log_flag_raw = (values.get("调用日志") or "").strip()
    if log_flag_raw:
        if log_flag_raw in ("有", "是", "Y", "true"):
            out["call_log_enabled"] = True
        elif log_flag_raw in ("无", "否", "N", "false"):
            out["call_log_enabled"] = False
        elif log_flag_raw in ("未知", ""):
            out["call_log_enabled"] = None
        else:
            raise RowError("E-VAL-003", f"调用日志只能填 有/无/未知：{log_flag_raw}")
    retention = (values.get("日志时长") or "").strip()
    if retention:
        _check_len(retention, "日志时长", 32)
        out["log_retention"] = retention
    audit_alert = _parse_bool(values.get("审计告警", ""), "审计告警")
    if audit_alert is not None:
        out["audit_alert"] = audit_alert
    tested = _map_enum(values.get("安全测试"), "安全测试", SECURITY_TESTED_MAP)
    if tested:
        out["security_tested"] = tested
    online_raw = (values.get("上线时间") or "").strip()
    if online_raw:
        normalized_date = online_raw.replace("/", "-")
        try:
            parsed = datetime.strptime(normalized_date, "%Y-%m-%d").date()
        except ValueError as exc:
            raise RowError("E-VAL-014", f"上线时间格式非法（需 YYYY-MM-DD）：{online_raw}") from exc
        if parsed > date.today():
            raise RowError("E-VAL-014", f"上线时间不得晚于当前日期：{online_raw}")
        out["online_date"] = parsed.isoformat()
    owner = (values.get("责任人") or "").strip()
    if owner:
        out["owner_name"] = owner[:32]
    phone = _contact_or_warn(out, values.get("电话", ""), "电话")
    if phone:
        out["owner_phone"] = phone
    remark = (values.get("备注") or "").strip()
    if remark:
        _check_len(remark, "备注", 500)
        out["remark"] = remark
    extras: dict = {}
    for col in extra_columns:
        raw = (values.get(col) or "").strip()
        if raw:
            extras[col] = raw
    if extras:
        out["extra_fields"] = extras
    return out


# ============ 文件级校验 + 行校验入口 ============

def _require_system_in_file(db: Session, system_name: str, file_systems: set[str]) -> None:
    """系统必须是库里已有的，或者同一个文件「信息系统信息」表里出现的。"""
    if _match_system(db, name=system_name) is None and system_name.lower() not in file_systems:
        raise RowError("E-SYS-404", f"系统不存在：{system_name}")


def _asset_file_key(normalized: dict) -> str:
    """资产行在文件内的判重键：所属部门 + 内网 IP，不看 MAC。"""
    return f"{normalized.get('org_node_id') or 0}|{normalized['ip']}"


def _validate_row(
    db: Session, template_code: str, sheet_name: str, values: dict,
    file_systems: set[str], file_subsystems: set[tuple[str, str]],
    file_envs: dict | None = None, file_sub_envs: dict | None = None,
) -> tuple[dict, str]:
    """校验一行，返回 ``(归一后的数据, 文件内去重用的键)``。"""
    file_envs = file_envs if file_envs is not None else {}
    file_sub_envs = file_sub_envs if file_sub_envs is not None else {}
    if template_code in ("TPL-01", "TPL-02"):
        if sheet_name == "信息系统信息":
            normalized = _validate_system_row(db, values)
            return normalized, normalized["system_name"].lower()
        if sheet_name == "子系统信息":
            normalized = _validate_subsystem_row(db, values, file_envs)
            _require_system_in_file(db, normalized["system_name"], file_systems)
            file_subsystems.add((normalized["system_name"].lower(), normalized["subsystem_name"].lower()))
            file_sub_envs[(normalized["system_name"].lower(), normalized["subsystem_name"].lower())] = set(
                normalized["deploy_envs"]
            )
            return normalized, f"{normalized['system_name'].lower()}|{normalized['subsystem_name'].lower()}"
        normalized = _validate_link_ip_row(db, values, file_systems, file_subsystems, file_sub_envs, file_envs)
        return normalized, _asset_file_key(normalized)
    if template_code == "TPL-03":
        normalized = _validate_terminal_row(db, values)
        # 终端同样按所属部门 + IP 判重：同一 IP 不同 MAC 的行在这里不算不同资产
        return normalized, _asset_file_key(normalized)
    if template_code == "TPL-04":
        normalized = _validate_device_row(db, values)
        return normalized, _asset_file_key(normalized)
    if template_code == "TPL-05":
        normalized = _validate_tpl05(db, values)
        return normalized, normalized["cidr"]
    if template_code == "TPL-06":
        normalized = _validate_tpl06(db, values)
        return normalized, normalized["room_code"]
    if template_code == "TPL-08":
        normalized = _validate_tpl08(db, values)
        return normalized, _asset_file_key(normalized)
    # TPL-07：模板之外多出来的列按扩展字段保存
    extra_cols = [c for c in values.keys() if c not in TPL07_COLUMNS]
    normalized = _validate_tpl07(db, values, extra_cols)
    return normalized, f"{normalized['system_id']}|{normalized['api_url']}|{normalized['http_method']}"


def _build_rows(db: Session, template_code: str, template: dict, parsed: dict[str, list[dict]]) -> list[dict]:
    """逐行校验，返回行结果列表（含 VALID/ERROR/DUPLICATE/SKIPPED）。

    有效行如果有个别内容被忽略或按原样保存（例如手机号格式无法识别、终端子类不在标准分类内），
    把说明写在该行的 ``error_message`` 里，``error_code`` 以 ``W-`` 开头。
    """
    results: list[dict] = []
    # 唯一键 → 该键第一条有效行（判断同文件内重复）
    seen: dict[str, dict] = {}
    # 主 IP → 该 IP 第一条有效资产行（同一 IP 挂多个系统时合并）
    asset_rows: dict[str, dict] = {}
    # 信息系统列表跨 sheet 校验用：同文件内已出现的系统、子系统，以及各自填写的部署环境
    file_systems: set[str] = set()
    file_subsystems: set[tuple[str, str]] = set()
    file_envs: dict[str, set[str]] = {}
    file_sub_envs: dict[tuple[str, str], set[str]] = {}

    def add_result(sheet: str, row_no: int, values: dict, normalized: dict | None,
                   status: str, code: str | None = None, message: str | None = None,
                   row_key: str | None = None):
        results.append({
            "sheet_name": sheet,
            "row_no": row_no,
            "raw": values,
            "normalized": normalized,
            "status": status,
            "error_code": code,
            "error_message": message,
            "row_key": row_key,
        })

    # 按模板里的工作表顺序处理：系统 → 子系统 → 关联资产，后面的表要引用前面表里的数据
    for sheet_name in template["sheets"]:
        for item in parsed.get(sheet_name, []):
            row_no = item["row_no"]
            values, notes = _normalize_values(item["values"])
            try:
                normalized, key = _validate_row(
                    db, template_code, sheet_name, values, file_systems, file_subsystems,
                    file_envs, file_sub_envs,
                )
                if template_code in ("TPL-01", "TPL-02") and sheet_name == "信息系统信息":
                    file_systems.add(normalized["system_name"].lower())
                    file_envs[normalized["system_name"].lower()] = set(normalized["deploy_envs"])
            except RowError as exc:
                add_result(sheet_name, row_no, values, None, "ERROR", exc.code, exc.message)
                continue
            except Exception as exc:  # noqa: BLE001
                add_result(sheet_name, row_no, values, None, "ERROR", "E-VAL-000", f"校验异常：{exc}")
                continue
            warnings = notes + normalized.pop("warnings", [])

            # 同一个 IP 在文件里出现了多行：系统不同则合并成「一个资产挂多个系统」
            is_asset_row = "asset_name" in normalized
            if is_asset_row:
                first = asset_rows.get(f"{sheet_name}|{key}")
                if first is not None:
                    previous = first["normalized"]
                    same_system = (
                        previous.get("system_name", "").lower() == normalized.get("system_name", "").lower()
                        and previous.get("subsystem_name", "").lower() == normalized.get("subsystem_name", "").lower()
                    )
                    if not same_system:
                        previous.setdefault("extra_systems", []).append({
                            "system_id": normalized.get("system_id"),
                            "system_name": normalized.get("system_name"),
                            "subsystem_id": normalized.get("subsystem_id"),
                            "subsystem_name": normalized.get("subsystem_name"),
                        })
                        add_result(sheet_name, row_no, values, None, "SKIPPED", "E-ASSET-MERGE",
                                   f"与第 {first['row_no']} 行是同一个部门下的同一个 IP，已合并到该资产（一并挂载这里的系统）")
                        continue

            # 同文件重复：内容完全相同按重复处理，内容不同才是错误。
            # 资产行按所属部门 + 内网 IP 判断，不看 MAC；提示里写明是哪一项重复。
            dedup_key = f"{sheet_name}|{key}"
            first = seen.get(dedup_key)
            if first is not None:
                # 比较时不算后来合并进去的其他系统
                comparable = lambda data: {k: v for k, v in data.items() if k != "extra_systems"}  # noqa: E731
                first_no = first["row_no"]
                if is_asset_row:
                    same_text = f"与第 {first_no} 行的所属部门和内网 IP 重复"
                    diff_text = f"与第 {first_no} 行的所属部门和内网 IP 相同，但内容不一致"
                else:
                    same_text = f"与第 {first_no} 行重复"
                    diff_text = f"与第 {first_no} 行是同一条数据，但内容不一致"
                if comparable(first["normalized"]) == comparable(normalized):
                    add_result(sheet_name, row_no, values, normalized, "DUPLICATE", "E-VAL-DUP",
                               same_text, row_key=key)
                else:
                    add_result(sheet_name, row_no, values, normalized, "ERROR", "E-VAL-DUP",
                               diff_text, row_key=key)
                continue

            # 库内重复检查（按模板）
            dup_code = _check_db_duplicate(db, template_code, sheet_name, normalized)
            if dup_code:
                add_result(sheet_name, row_no, values, normalized, "DUPLICATE", dup_code,
                           _dup_message(dup_code, normalized), row_key=key)
                continue

            warnings_text = "；".join(warnings)[:500] if warnings else None
            # 所属机房对上但已停用：不按错误处理，标成待确认，确认导入时按机房逐个选择是否继续
            room_disabled = normalized.get("room_disabled")
            if room_disabled:
                message = f"待确认：机房「{room_disabled}」已停用，确认导入时需选择是否继续"
                if warnings_text:
                    message = f"{message}；{warnings_text}"
                add_result(sheet_name, row_no, values, normalized, "PENDING_ROOM",
                           "W-ROOM-DISABLED", message[:500], row_key=key)
            else:
                add_result(sheet_name, row_no, values, normalized, "VALID",
                           "W-VAL-000" if warnings else None, warnings_text, row_key=key)
            seen[dedup_key] = {"row_no": row_no, "normalized": normalized}
            if is_asset_row:
                asset_rows[f"{sheet_name}|{key}"] = {"row_no": row_no, "normalized": normalized}
    return results


def _apply_duplicate_strategy(row_results: list[dict], strategy: str) -> dict[str, int]:
    """按重复策略处理重复行，并统计各类行数。"""
    for item in row_results:
        if item["status"] == "DUPLICATE" and strategy == "SKIP":
            item["status"] = "SKIPPED"
            item["error_message"] = f"{item['error_message']}（已跳过）"
    counts = {"valid": 0, "errors": 0, "duplicates": 0, "skipped": 0, "pending_room": 0}
    for item in row_results:
        if item["status"] == "VALID":
            counts["valid"] += 1
        elif item["status"] == "ERROR":
            counts["errors"] += 1
        elif item["status"] == "DUPLICATE":
            counts["duplicates"] += 1
        elif item["status"] == "PENDING_ROOM":
            counts["pending_room"] += 1
        else:
            counts["skipped"] += 1
    return counts


def _check_db_duplicate(db: Session, template_code: str, sheet_name: str, normalized: dict) -> str | None:
    if template_code in ("TPL-03", "TPL-04", "TPL-08") or "asset_name" in normalized:
        # 导入判重只看所属部门 + 内网 IP，不看 MAC：台账已有同部门同 IP 的未退库记录即重复
        if find_ledger_duplicate_by_dept_ip(
            db,
            ip=normalized["ip"],
            org_node_id=normalized.get("org_node_id"),
        ):
            return "E-ASSET-IP-DUP"
        if normalized.get("serial_no"):
            serial = (
                db.query(DepartmentAsset.id)
                .filter(DepartmentAsset.serial_no == normalized["serial_no"])
                .first()
            )
            if serial:
                return "E-DEV-SN-DUP"
    if template_code == "TPL-05":
        existing = (
            db.query(NetworkSegment.id)
            .filter(
                NetworkSegment.segment_type == "DEPT_BUSINESS",
                NetworkSegment.cidr == normalized["cidr"],
                NetworkSegment.status != "DELETED",
            )
            .first()
        )
        if existing:
            return "E-SEG-OVERLAP"
    if template_code == "TPL-06":
        existing = (
            db.query(ServerRoom.id)
            .filter(ServerRoom.room_code == normalized["room_code"])
            .first()
        )
        if existing:
            return "E-ROOM-DUP"
    if template_code == "TPL-07":
        existing = (
            db.query(ApiAsset.id)
            .filter(
                ApiAsset.system_id == normalized["system_id"],
                ApiAsset.api_url == normalized["api_url"],
                ApiAsset.http_method == normalized["http_method"],
            )
            .first()
        )
        if existing:
            return "E-API-DUP"
    if template_code in ("TPL-01", "TPL-02") and normalized.get("mlps_record_no"):
        dup = (
            db.query(BusinessSystem.id)
            .filter(
                BusinessSystem.mlps_record_no == normalized["mlps_record_no"],
                BusinessSystem.status != "MERGED",
            )
            .first()
        )
        if dup:
            return "E-SYS-MLPS-DUP"
    return None


def _dup_message(code: str, normalized: dict | None = None) -> str:
    if code == "E-ASSET-IP-DUP" and normalized is not None:
        # 与导入判重同一口径：所属部门 + 内网 IP，不看 MAC
        return f"所属部门和内网 IP 重复：该部门下 IP {normalized.get('ip') or ''} 在台账中已存在（非退库记录）"
    return {
        "E-ASSET-IP-DUP": "所属部门和内网 IP 在台账中已存在（非退库记录）",
        "E-ASSET-MERGE": "同一个 IP 合并为一项资产",
        "E-VAL-DUP": "与文件中另一行重复",
        "E-DEV-SN-DUP": "序列号已存在",
        "E-SEG-OVERLAP": "同类型网段已存在相同或重叠 CIDR",
        "E-ROOM-DUP": "机房编码已存在",
        "E-API-DUP": "同系统同 URL 同方法的 API 已存在",
        "E-SYS-MLPS-DUP": "等保备案编号已存在",
    }.get(code, "重复数据")


# ============ 路由：模板元数据与下载 ============

@router.get("/imports/templates", dependencies=[Depends(require_permission("asset_list", "view"))])
def list_templates() -> dict:
    """模板元数据列表（前端导入中心选择模板用）。"""
    return {
        "items": [
            {
                "template_code": code,
                "template_name": spec["name"],
                "template_version": TEMPLATE_VERSION,
                "page": spec["page"],
                "target": spec["target"],
                "max_rows": spec["max_rows"],
                "sheets": list(spec["sheets"].keys()),
                "columns": spec["sheets"],
                "required": spec["required"],
                # 各工作表逐行校验的必填列
                "row_required": spec.get("row_required", {}),
                "required_any": spec.get("required_any", []),
                "hint": spec.get("hint", ""),
            }
            for code, spec in TEMPLATES.items()
            if not spec.get("legacy")
        ]
    }


# 下载模板的视觉样式：对齐业务方原件的表头 / 格式要求 / 示例 / 提示四行结构
_XLSX_FONT = "微软雅黑"
_FILL_IN_ROWS = 20
_DROPDOWN_ROWS = 500


def _xlsx_display_len(value) -> int:
    text = str(value or "")
    return sum(2 if ord(ch) > 127 else 1 for ch in text)


def _xlsx_styles():
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    thin = Border(
        left=Side(style="thin", color="B0B7C3"),
        right=Side(style="thin", color="B0B7C3"),
        top=Side(style="thin", color="B0B7C3"),
        bottom=Side(style="thin", color="B0B7C3"),
    )
    return {
        "thin": thin,
        "header_font": Font(name=_XLSX_FONT, size=10, bold=True, color="FFFFFF"),
        "header_fill": PatternFill("solid", fgColor="1F4E79"),
        "required_fill": PatternFill("solid", fgColor="C0392B"),
        "note_font": Font(name=_XLSX_FONT, size=8, bold=True, color="333333"),
        "note_required_font": Font(name=_XLSX_FONT, size=8, bold=True, color="C0392B"),
        "note_fill": PatternFill("solid", fgColor="FFF4D6"),
        "example_font": Font(name=_XLSX_FONT, size=8, color="333333"),
        "example_fill": PatternFill("solid", fgColor="E8F4EA"),
        "hint_font": Font(name=_XLSX_FONT, size=8, bold=True, color="C0392B"),
        "hint_fill": PatternFill("solid", fgColor="FDECEA"),
        "data_font": Font(name=_XLSX_FONT, size=10, color="333333"),
        "data_fill": PatternFill("solid", fgColor="FFFFFF"),
        "ref_header_fill": PatternFill("solid", fgColor="2F5597"),
        "center": Alignment(horizontal="center", vertical="center", wrap_text=True),
        "left": Alignment(horizontal="left", vertical="center", wrap_text=True),
    }


def _style_cell(cell, *, font, fill, alignment, border):
    cell.font = font
    cell.fill = fill
    cell.alignment = alignment
    cell.border = border


def _set_col_widths(ws, headers, notes=None, example=None):
    from openpyxl.utils import get_column_letter

    for index, header in enumerate(headers, start=1):
        note = ""
        sample = ""
        if notes and index > 1:
            note = notes[index - 2] if index - 2 < len(notes) else ""
        if example and index > 1:
            sample = example[index - 2] if index - 2 < len(example) else ""
        width = max(
            12,
            _xlsx_display_len(header) + 4,
            min(_xlsx_display_len(note), 28) + 2,
            min(_xlsx_display_len(sample), 24) + 2,
        )
        ws.column_dimensions[get_column_letter(index)].width = min(42, width)


def _apply_print(ws, freeze):
    ws.freeze_panes = freeze
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_margins.left = 0.4
    ws.page_margins.right = 0.4
    ws.page_margins.top = 0.5
    ws.page_margins.bottom = 0.5
    ws.sheet_view.showGridLines = False
    ws.sheet_view.zoomScale = 110
    ws.oddHeader.left.text = ws.title
    ws.print_title_rows = "1:4" if freeze == "A5" else "1:1"


def _write_ref_sheet(wb, title, headers, rows, styles):
    ws = wb.create_sheet(title)
    ws.append(headers)
    for row in rows:
        ws.append(list(row))
    for cell in ws[1]:
        _style_cell(
            cell,
            font=styles["header_font"],
            fill=styles["ref_header_fill"],
            alignment=styles["center"],
            border=styles["thin"],
        )
    if ws.max_row >= 2:
        for row in ws.iter_rows(min_row=2, max_row=ws.max_row, max_col=len(headers)):
            for cell in row:
                _style_cell(
                    cell,
                    font=styles["data_font"],
                    fill=styles["data_fill"],
                    alignment=styles["left"],
                    border=styles["thin"],
                )
    elif not rows:
        ws.append(["", "当前没有可参考的数据", *[""] * max(len(headers) - 2, 0)])
        for cell in ws[2]:
            _style_cell(
                cell,
                font=styles["note_font"],
                fill=styles["note_fill"],
                alignment=styles["left"],
                border=styles["thin"],
            )
    _set_col_widths(ws, headers)
    if len(headers) >= 2:
        ws.column_dimensions["B"].width = max(ws.column_dimensions["B"].width or 12, 28)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    ws.sheet_properties.tabColor = "7F8C9B"
    _apply_print(ws, "A2")
    return ws


def _write_category_sheet(wb, mapping, styles):
    rows = []
    seq = 1
    for level1, children in mapping.items():
        for level2 in children:
            rows.append((seq, level1, level2))
            seq += 1
    return _write_ref_sheet(wb, "资产分类", ["序号", "一级分类", "二级分类"], rows, styles)


def _template_org_nodes(db: Session | None) -> tuple[list[OrgNode], dict[int, OrgNode]]:
    """下载模板时读取当前启用中的组织节点，按组织树从上到下排列。"""
    if db is None:
        return [], {}
    nodes = db.query(OrgNode).all()
    by_id = {node.id: node for node in nodes}
    active_ids = {node.id for node in nodes if node.status == "active"}
    children: dict[int | None, list[OrgNode]] = {}
    for node in nodes:
        if node.status != "active":
            continue
        parent_id = node.parent_id if node.parent_id in active_ids else None
        children.setdefault(parent_id, []).append(node)
    for group in children.values():
        group.sort(key=lambda item: (item.sort_order or 0, item.id or 0))
    ordered: list[OrgNode] = []

    def walk(parent_id: int | None) -> None:
        for node in children.get(parent_id, []):
            ordered.append(node)
            walk(node.id)

    walk(None)
    return ordered, by_id


def _template_org_path(node: OrgNode, by_id: dict[int, OrgNode]) -> str:
    names: list[str] = []
    current: OrgNode | None = node
    seen: set[int] = set()
    while current is not None and current.id not in seen and len(names) < 20:
        seen.add(current.id)
        names.append(current.name)
        current = by_id.get(current.parent_id)
    return " / ".join(reversed(names))


def _dept_rows(db: Session | None) -> list[tuple]:
    ordered, by_id = _template_org_nodes(db)
    return [
        (index, node.name, node.code or "", _template_org_path(node, by_id))
        for index, node in enumerate(ordered, start=1)
    ]


def _dept_dropdown_label(path: str, code: str) -> str:
    path_text = (path or "").strip()
    code_text = (code or "").strip()
    if path_text and code_text:
        return f"{path_text} [{code_text}]"
    return path_text or code_text


def _dept_dropdown_names(rows: list[tuple]) -> list[str]:
    labels: list[str] = []
    seen: set[str] = set()
    for row in rows:
        label = _dept_dropdown_label(str(row[3] or ""), str(row[2] or ""))
        if label and label not in seen:
            seen.add(label)
            labels.append(label)
    return labels


def _ensure_dept_dropdown_formula(wb, names: list[str]) -> str:
    if not names:
        return ""
    if "_dept_names" in wb.defined_names:
        return "_dept_names"
    from openpyxl.workbook.defined_name import DefinedName

    list_ws = _ensure_lists_sheet(wb)
    formula_range = _write_list_column(list_ws, _next_list_col(list_ws), names)
    wb.defined_names.add(DefinedName(name="_dept_names", attr_text=formula_range))
    return "_dept_names"


def _room_rows(db: Session | None) -> list[tuple]:
    """模板参考页「现有机房」：在用和停用全部列出，停用的名称带（停用）后缀。"""
    if db is None:
        return []
    rooms = db.query(ServerRoom).order_by(ServerRoom.id).all()
    return [
        (
            index,
            f"{room.room_name}（停用）" if room.status == "DISABLED" else room.room_name,
            room.room_code,
        )
        for index, room in enumerate(rooms, start=1)
    ]


def _ensure_lists_sheet(wb):
    if "_lists" in wb.sheetnames:
        return wb["_lists"]
    ws = wb.create_sheet("_lists")
    ws.sheet_state = "hidden"
    return ws


def _next_list_col(list_ws) -> int:
    col = 1
    while list_ws.cell(row=1, column=col).value is not None:
        col += 1
    return col


def _write_list_column(list_ws, col: int, values: list[str]) -> str:
    from openpyxl.utils import get_column_letter

    letter = get_column_letter(col)
    for index, value in enumerate(values, start=1):
        list_ws.cell(row=index, column=col, value=value)
    return f"'_lists'!${letter}$1:${letter}${len(values)}"


def _add_dropdown(ws, cell_range: str, formula: str):
    from openpyxl.worksheet.datavalidation import DataValidation

    dv = DataValidation(type="list", formula1=formula, allow_blank=True)
    dv.error = "请从下拉列表中选择"
    dv.errorTitle = "填写不符合要求"
    dv.prompt = "请从列表中选择"
    dv.promptTitle = "可选值"
    dv.showErrorMessage = True
    dv.showInputMessage = True
    ws.add_data_validation(dv)
    dv.add(cell_range)


def _column_letter_map(headers: list[str]) -> dict[str, str]:
    from openpyxl.utils import get_column_letter

    return {name: get_column_letter(index) for index, name in enumerate(headers, start=1)}


def _apply_template_dropdowns(
    wb, ws, code: str, sheet_name: str, headers: list[str], data_start: int, dept_names: list[str] | None = None,
    category_map: dict[str, list[str]] | None = None,
    db: Session | None = None,
):
    letters = _column_letter_map(headers)
    end = data_start + _DROPDOWN_ROWS - 1
    list_ws = _ensure_lists_sheet(wb)

    def add_named_list(values: list[str]) -> str:
        return _write_list_column(list_ws, _next_list_col(list_ws), values)

    def dropdown(column: str, values: list[str]):
        letter = letters.get(column)
        if not letter or not values:
            return
        _add_dropdown(ws, f"{letter}{data_start}:{letter}{end}", add_named_list(values))

    def dropdown_formula(column: str, formula: str):
        letter = letters.get(column)
        if not letter or not formula:
            return
        _add_dropdown(ws, f"{letter}{data_start}:{letter}{end}", formula)

    years = ["CLXT", *[str(year) for year in range(beijing_now().year, 2009, -1)]]
    if code in ("TPL-01", "TPL-02") and sheet_name == "信息系统信息":
        dropdown("立项年份", years)
        dropdown("系统分类", _SYSTEM_CATEGORY_OPTIONS)
        dropdown("部署位置", list(DEPLOY_LOCATION_MAP))
        dropdown("系统状态", SYSTEM_STATUS_OPTIONS)
        dropdown("系统类型", ["统建", "自建"])
        dropdown("等保级别", ["等保三级", "等保二级", "等保一级", "未定级", "无需定级"])
        dropdown("是否关基", ["是", "否"])
        dropdown("等保测评情况", ["已测评", "未测评"])
    elif code in ("TPL-01", "TPL-02") and sheet_name == "子系统信息":
        dropdown("子系统状态", SUBSYSTEM_STATUS_OPTIONS)
    elif code in ("TPL-01", "TPL-02") and sheet_name == "关联IP资产信息":
        dropdown("部署环境", _DEPLOY_ENV_OPTIONS)
        mapping = category_map or _category_map(None)
        dropdown("资产一级分类", list(mapping))
        dropdown("标签", list(ASSET_TAG_OPTIONS))
        _add_category_cascade(wb, ws, list_ws, letters, "资产一级分类", "资产二级分类", mapping, data_start, end)
    elif code == "TPL-03":
        mapping = category_map or _category_map(None)
        terminal_name = _category_name_of(db, "TERMINAL")
        dropdown("资产一级分类", [terminal_name])
        dropdown("资产二级分类", list(TERMINAL_L2))
    elif code == "TPL-04":
        mapping = category_map or _category_map(None)
        device_map = _device_category_map(mapping, db)
        dropdown("资产一级分类", list(device_map))
        _add_category_cascade(wb, ws, list_ws, letters, "资产一级分类", "资产二级分类", device_map, data_start, end)
    dept_formula = _ensure_dept_dropdown_formula(wb, dept_names or [])
    if dept_formula:
        for header in headers:
            if header in ORG_COLUMNS:
                dropdown_formula(header, dept_formula)


def _add_category_cascade(wb, ws, list_ws, letters, level1_col, level2_col, mapping, data_start, end):
    from openpyxl.utils import get_column_letter
    from openpyxl.workbook.defined_name import DefinedName
    from openpyxl.worksheet.datavalidation import DataValidation

    level1_letter = letters.get(level1_col)
    level2_letter = letters.get(level2_col)
    if not level1_letter or not level2_letter:
        return
    start_col = _next_list_col(list_ws)
    # 第一列写一级分类，后面各列写对应二级分类，供 MATCH + INDEX 联动
    for offset, (level1, children) in enumerate(mapping.items()):
        list_ws.cell(row=offset + 1, column=start_col, value=level1)
        for row, child in enumerate(children, start=1):
            list_ws.cell(row=row, column=start_col + 1 + offset, value=child)
        child_letter = get_column_letter(start_col + 1 + offset)
        range_name = f"_l2_{start_col}_{offset + 1}"
        wb.defined_names.add(
            DefinedName(name=range_name, attr_text=f"'_lists'!${child_letter}$1:${child_letter}${len(children)}")
        )
    level1_letter_list = get_column_letter(start_col)
    level1_range = f"'_lists'!${level1_letter_list}$1:${level1_letter_list}${len(mapping)}"
    formula = (
        f'INDIRECT("_l2_{start_col}_"&MATCH({level1_letter}{data_start},{level1_range},0))'
    )
    dv = DataValidation(type="list", formula1=formula, allow_blank=True)
    dv.allow_blank = True
    dv.showErrorMessage = False
    ws.add_data_validation(dv)
    dv.add(f"{level2_letter}{data_start}:{level2_letter}{end}")


def _build_template_workbook(code: str, spec: dict, db: Session | None = None):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    styles = _xlsx_styles()
    wb = Workbook()
    wb.remove(wb.active)
    dept_rows = _dept_rows(db)
    dept_names = _dept_dropdown_names(dept_rows)
    category_map = _category_map(db)
    device_names = {
        item["name"] for item in _category_records(db)
        if item.get("code") in DEVICE_CATEGORY_CODES and item.get("name")
    }

    for sheet_name, columns in spec["sheets"].items():
        ws = wb.create_sheet(sheet_name)
        example = spec["example"][sheet_name] if isinstance(spec["example"], dict) else spec["example"]
        notes = spec.get("notes", {}).get(sheet_name)
        required = set(spec.get("row_required", {}).get(sheet_name) or spec.get("required") or [])
        if notes is not None:
            headers = ["序号", *columns]
            note_values = [notes[col] for col in columns]
            ws.append(headers)
            ws.append(["格式要求", *note_values])
            ws.append(["示例", *example])
            ws.append(["提示说明", "前4行表头不可删除（包括此行），正式数据从第5行开始填写"])
            last_col = len(headers)
            ws.merge_cells(start_row=4, start_column=2, end_row=4, end_column=last_col)
            for index, cell in enumerate(ws[1], start=1):
                header = str(cell.value or "")
                fill = styles["required_fill"] if header in required else styles["header_fill"]
                _style_cell(cell, font=styles["header_font"], fill=fill, alignment=styles["center"], border=styles["thin"])
            for index, cell in enumerate(ws[2], start=1):
                text = str(cell.value or "")
                font = styles["note_required_font"] if text.startswith(("必填", "必选")) else styles["note_font"]
                _style_cell(cell, font=font, fill=styles["note_fill"], alignment=styles["center"], border=styles["thin"])
            for cell in ws[3]:
                _style_cell(cell, font=styles["example_font"], fill=styles["example_fill"], alignment=styles["center"], border=styles["thin"])
            for cell in ws[4]:
                _style_cell(cell, font=styles["hint_font"], fill=styles["hint_fill"], alignment=styles["left"], border=styles["thin"])
            ws["A4"].alignment = styles["center"]
            ws.row_dimensions[1].height = 24
            ws.row_dimensions[2].height = 78
            ws.row_dimensions[3].height = 36
            ws.row_dimensions[4].height = 22
            for row_no in range(5, 5 + _FILL_IN_ROWS):
                for col in range(1, last_col + 1):
                    cell = ws.cell(row=row_no, column=col)
                    _style_cell(cell, font=styles["data_font"], fill=styles["data_fill"], alignment=styles["center"], border=styles["thin"])
                ws.row_dimensions[row_no].height = 20
            _set_col_widths(ws, headers, note_values, example)
            _apply_print(ws, "A5")
            _apply_template_dropdowns(wb, ws, code, sheet_name, headers, 5, dept_names, category_map, db)
        else:
            headers = list(columns)
            ws.append(headers)
            if example:
                ws.append(list(example))
            for index, cell in enumerate(ws[1], start=1):
                header = str(cell.value or "")
                fill = styles["required_fill"] if header in required else styles["header_fill"]
                _style_cell(cell, font=styles["header_font"], fill=fill, alignment=styles["center"], border=styles["thin"])
            if example:
                for cell in ws[2]:
                    _style_cell(cell, font=styles["example_font"], fill=styles["example_fill"], alignment=styles["center"], border=styles["thin"])
            last_col = len(headers)
            start_row = 3 if example else 2
            for row_no in range(start_row, start_row + _FILL_IN_ROWS):
                for col in range(1, last_col + 1):
                    cell = ws.cell(row=row_no, column=col)
                    _style_cell(cell, font=styles["data_font"], fill=styles["data_fill"], alignment=styles["center"], border=styles["thin"])
            ws.row_dimensions[1].height = 24
            _set_col_widths(ws, headers, example=example)
            _apply_print(ws, "A2")
        ws.sheet_properties.tabColor = "1F4E79"

    if code in ("TPL-01", "TPL-02", "TPL-04"):
        mapping = category_map if code != "TPL-04" else {name: children for name, children in category_map.items() if name in device_names}
        _write_category_sheet(wb, mapping, styles)
    if code in ("TPL-01", "TPL-02", "TPL-03", "TPL-04"):
        dept_ws = _write_ref_sheet(wb, "现有部门", ["序号", "部门名称", "部门编码", "组织路径"], dept_rows, styles)
        dept_ws.column_dimensions["B"].width = 36
        dept_ws.column_dimensions["D"].width = 56
    if code in ("TPL-01", "TPL-02", "TPL-04"):
        _write_ref_sheet(wb, "现有机房", ["序号", "机房名称", "机房编码"], _room_rows(db), styles)

    info = wb.create_sheet("说明")
    info_rows = [
        ["模板编码", code],
        ["模板名称", spec["name"]],
        ["模板版本", TEMPLATE_VERSION],
        ["单次行数上限", spec["max_rows"]],
        ["必填列", "、".join(spec["required"])],
    ]
    for group in spec.get("required_any", []):
        info_rows.append(["必填列（任填其一）", "、".join(group)])
    info_rows.append(["填写说明", "红色表头是必填列。前 4 行不要删，正式数据从第 5 行开始填。示例行只供参考，导入时会自动跳过。"])
    info_rows.append(["部门与机房", "部门列请从下拉选择。选项是下载当时系统里启用中的组织架构，格式为「组织路径 [部门编码]」。参考页「现有部门」同步列出名称、编码和路径。机房名称请按参考页填写；带「（停用）」后缀的是停用机房，导入时需逐个确认是否继续。负责人只填姓名。"])
    for row in info_rows:
        info.append(row)
    for row in info.iter_rows(min_row=1, max_row=info.max_row, max_col=2):
        _style_cell(row[0], font=styles["header_font"], fill=styles["header_fill"], alignment=styles["center"], border=styles["thin"])
        _style_cell(row[1], font=Font(name=_XLSX_FONT, size=10), fill=PatternFill("solid", fgColor="F7F9FC"), alignment=styles["left"], border=styles["thin"])
        info.row_dimensions[row[0].row].height = 22
    info.column_dimensions["A"].width = 20
    info.column_dimensions["B"].width = 88
    info.sheet_properties.tabColor = "7F8C9B"
    info.freeze_panes = "A1"
    info.sheet_view.showGridLines = False

    meta = wb.create_sheet("_meta")
    meta.append(["template_code", code])
    meta.append(["template_version", TEMPLATE_VERSION])
    meta.append(["generated_at", beijing_now().isoformat()])
    meta.sheet_state = "hidden"
    if "_lists" in wb.sheetnames:
        wb["_lists"].sheet_state = "hidden"
    # 业务表放前面，参考页和说明放后面
    preferred = [*spec["sheets"].keys(), "资产分类", "现有部门", "现有机房", "说明", "_lists", "_meta"]
    for index, name in enumerate(preferred):
        if name in wb.sheetnames:
            wb.move_sheet(name, offset=index - wb.sheetnames.index(name))
    return wb


@router.get(
    "/imports/templates/{template_code}/download",
    dependencies=[Depends(require_permission("asset_list", "view"))],
)
def download_template(template_code: str, db: Session = Depends(get_db)):
    """下载模板 xlsx（含示例行、参考页、说明 sheet、隐藏 _meta）。"""
    code = template_code.upper()
    spec = TEMPLATES.get(code)
    if spec is None:
        raise _err(404, "模板不存在")
    wb = _build_template_workbook(code, spec, db if isinstance(db, Session) else None)
    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    filename = f"{spec['name']}.xlsx"
    from urllib.parse import quote

    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"
    }
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=headers,
    )


# ============ 路由：上传校验 ============

@router.post("/imports", status_code=201, dependencies=[Depends(require_permission("asset_list", "edit"))])
async def upload_import(
    file: UploadFile = File(...),
    template_code: str = Query(..., description="TPL-01 ~ TPL-08"),
    duplicate_strategy: str = Query("ERROR", pattern="^(ERROR|SKIP)$"),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """上传文件并校验（V7 API-A29 上传校验）。"""
    code = template_code.upper()
    spec = TEMPLATES.get(code)
    if spec is None:
        raise _err(404, "模板不存在")
    if getattr(file, "size", None) is not None and file.size > MAX_FILE_BYTES:
        raise _err(413, "文件超过 10MB 上限（E-FILE-002）")
    raw = await file.read()
    if len(raw) > MAX_FILE_BYTES:
        raise _err(413, "文件超过 10MB 上限（E-FILE-002）")
    if not raw:
        raise _err(400, "文件为空")

    # xlsx 的 _meta 版本校验：存在则必须匹配当前版本
    name = (file.filename or "").lower()
    if name.endswith(".xlsx"):
        from openpyxl import load_workbook

        try:
            wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
            try:
                if "_meta" in wb.sheetnames:
                    meta_rows = list(wb["_meta"].iter_rows(values_only=True))
                    meta_map = {str(r[0]): str(r[1]) for r in meta_rows if len(r) >= 2}
                    if meta_map.get("template_code") and meta_map["template_code"].upper() != code:
                        raise _err(400, "文件模板编码与所选模板不一致（E-TPL-001）")
                    if meta_map.get("template_version") and meta_map["template_version"] != TEMPLATE_VERSION:
                        raise _err(400, f"模板版本不匹配（文件 {meta_map['template_version']}，当前 {TEMPLATE_VERSION}），请下载最新模板（E-TPL-001）")
            finally:
                wb.close()
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            raise _err(400, f"文件无法解析：{exc}") from exc

    parsed, detection = _parse_upload(file.filename or "", raw, spec)
    total_rows = sum(len(rows) for rows in parsed.values())
    if total_rows == 0:
        raise _err(400, "文件没有数据行")
    if total_rows > spec["max_rows"]:
        raise _err(400, f"单次最多导入 {spec['max_rows']} 行（当前 {total_rows} 行），请拆分后导入（E-FILE-002）")

    batch = AssetImportBatch(
        batch_no=_next_batch_no(db),
        template_code=code,
        template_version=TEMPLATE_VERSION,
        file_name=file.filename or "upload",
        file_size=len(raw),
        file_hash=hashlib.sha256(raw).hexdigest(),
        file_content=raw,
        operator_id=current.id,
        started_at=beijing_now(),
    )
    db.add(batch)
    db.flush()
    _validate_batch(db, batch, parsed, detection)
    _audit(db, current, "import", batch.batch_no, {
        "template": code, "total": batch.total_rows, "valid": batch.valid_rows, "error": batch.error_rows,
    })
    db.commit()
    db.refresh(batch)
    return {**_serialize_batch(batch), **_pending_room_info(db, batch)}


def _validate_batch(db: Session, batch: AssetImportBatch, parsed: dict[str, list[dict]], detection: dict) -> None:
    """逐行校验并把结果写进批次与行表（上传和重新校验共用）。"""
    row_results = _build_rows(db, batch.template_code, TEMPLATES[batch.template_code], parsed)
    counts = _apply_duplicate_strategy(row_results, batch.duplicate_strategy)
    # 报错策略：重复行计为错误
    if batch.duplicate_strategy != "SKIP":
        counts["errors"] += counts["duplicates"]
        counts["duplicates"] = 0

    error_counts: dict[str, int] = {}
    for item in row_results:
        if item["status"] in ("ERROR", "DUPLICATE"):
            key = item["error_code"] or "E-VAL-000"
            error_counts[key] = error_counts.get(key, 0) + 1

    batch.total_rows = len(row_results)
    batch.valid_rows = counts["valid"]
    batch.error_rows = counts["errors"]
    batch.skipped_rows = counts["skipped"]
    batch.imported_rows = 0
    batch.status = "VALIDATED"
    batch.error_summary = error_counts or None
    batch.detection = detection
    batch.finished_at = beijing_now()
    db.query(AssetImportRow).filter(AssetImportRow.batch_id == batch.id).delete(synchronize_session=False)
    for item in row_results:
        db.add(
            AssetImportRow(
                batch_id=batch.id,
                sheet_name=item["sheet_name"],
                row_no=item["row_no"],
                row_key=item["row_key"],
                raw_data=item["raw"],
                normalized_data=item["normalized"],
                validation_status=item["status"],
                error_code=item["error_code"],
                error_message=item["error_message"],
            )
        )
    db.flush()


# ============ 路由：批次查询与确认 ============

def _pending_room_info(db: Session, batch: AssetImportBatch) -> dict:
    """待确认停用机房汇总：按机房去重后的清单与行数（确认导入前逐个弹窗用）。"""
    rows = (
        db.query(AssetImportRow)
        .filter(
            AssetImportRow.batch_id == batch.id,
            AssetImportRow.validation_status == "PENDING_ROOM",
        )
        .all()
    )
    rooms: dict[int, dict] = {}
    for row in rows:
        data = row.normalized_data or {}
        room_id = data.get("room_id")
        if not room_id:
            continue
        entry = rooms.setdefault(
            int(room_id), {"room_id": int(room_id), "room_name": "", "row_count": 0}
        )
        entry["row_count"] += 1
        if not entry["room_name"]:
            entry["room_name"] = str(data.get("room_disabled") or "")
    return {"pending_room_rows": len(rows), "disabled_rooms": list(rooms.values())}


def _serialize_batch(batch: AssetImportBatch) -> dict:
    return {
        "batch_no": batch.batch_no,
        "template_code": batch.template_code,
        "template_name": TEMPLATES.get(batch.template_code, {}).get("name", ""),
        "template_version": batch.template_version,
        "file_name": batch.file_name,
        "file_size": batch.file_size,
        "total_rows": batch.total_rows,
        "valid_rows": batch.valid_rows,
        "error_rows": batch.error_rows,
        "imported_rows": batch.imported_rows,
        "skipped_rows": batch.skipped_rows,
        "status": batch.status,
        "duplicate_strategy": batch.duplicate_strategy,
        "error_summary": batch.error_summary or {},
        "started_at": to_beijing_iso(batch.started_at),
        "finished_at": to_beijing_iso(batch.finished_at),
        "created_at": to_beijing_iso(batch.created_at),
        # 列名识别结果：取自哪张表、列名在第几行、列对应了什么字段
        "detection": batch.detection or {},
        # 保留了原文件的待确认批次，补齐部门对应关系后可以直接重新校验
        "can_revalidate": batch.status == "VALIDATED" and batch.file_content is not None,
    }


# ============ 路由：部门对应关系 / 重新校验 ============
#
# 业务方 Excel 里的「所属单位 / 部门」优先按编码或完整路径填写。
# 只填名称且能唯一对上组织节点的自动匹配；对不上的在这里指定一次，之后所有导入自动沿用。
# 同名对应多个节点时，需要改填编码或完整路径，不能靠一条名称对应关系覆盖。

class DeptBindingIn(BaseModel):
    dept_name: str = Field(..., min_length=1, max_length=255)
    # 传空表示取消这条对应关系
    org_node_id: int | None = None


@router.get("/imports/dept-bindings", dependencies=[Depends(require_permission("asset_list", "view"))])
def list_dept_bindings(
    batch_no: str | None = Query(None, description="给了批次号时，同时列出该批次里对应不到组织节点的部门"),
    db: Session = Depends(get_db),
) -> dict:
    index = _org_index(db)
    bindings = []
    for binding in db.query(AssetImportDeptBinding).order_by(AssetImportDeptBinding.dept_name).all():
        node = index["by_id"].get(binding.org_node_id)
        bindings.append({
            "dept_name": binding.dept_name,
            "org_node_id": binding.org_node_id,
            "org_name": node.name if node is not None else None,
            "org_path": _org_path(node, index),
            "org_active": bool(node is not None and node.status == "active"),
        })

    unmatched: list[dict] = []
    if batch_no:
        batch = db.query(AssetImportBatch).filter(AssetImportBatch.batch_no == batch_no).first()
        if batch is None:
            raise _err(404, "导入批次不存在")
        counts: dict[str, int] = {}
        for (raw,) in db.query(AssetImportRow.raw_data).filter(AssetImportRow.batch_id == batch.id).all():
            for col, value in (raw or {}).items():
                name = (value or "").strip()
                if col in ORG_COLUMNS and name:
                    counts[name] = counts.get(name, 0) + 1
        for name, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
            node, reason = _find_org(db, name=name)
            if node is None:
                unmatched.append({"dept_name": name, "row_count": count, "reason": reason})
    return {"bindings": bindings, "unmatched": unmatched}


@router.put("/imports/dept-bindings", dependencies=[Depends(require_permission("asset_list", "edit"))])
def save_dept_binding(body: DeptBindingIn, db: Session = Depends(get_db), current: User = Depends(get_current_user)) -> dict:
    name = body.dept_name.strip()
    if body.org_node_id is None:
        removed = (
            db.query(AssetImportDeptBinding)
            .filter(AssetImportDeptBinding.dept_name == name)
            .delete(synchronize_session=False)
        )
        db.commit()
        return {"dept_name": name, "org_node_id": None, "removed": bool(removed)}
    node = db.query(OrgNode).filter(OrgNode.id == body.org_node_id).first()
    if node is None or node.status != "active":
        raise _err(422, "组织节点不存在或已停用")
    binding = db.query(AssetImportDeptBinding).filter(AssetImportDeptBinding.dept_name == name).first()
    if binding is None:
        binding = AssetImportDeptBinding(dept_name=name, org_node_id=node.id, created_by=current.id)
        db.add(binding)
    else:
        binding.org_node_id = node.id
    _audit(db, current, "import_dept_binding", name, {"org_node_id": node.id})
    db.commit()
    return {"dept_name": name, "org_node_id": node.id, "org_name": node.name}


@router.post("/imports/{batch_no}/revalidate", dependencies=[Depends(require_permission("asset_list", "edit"))])
def revalidate_import(
    batch_no: str,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
) -> dict:
    """用原文件重新校验（部门对应关系补齐后不必重新上传）。"""
    batch = db.query(AssetImportBatch).filter(AssetImportBatch.batch_no == batch_no).first()
    if batch is None:
        raise _err(404, "导入批次不存在")
    if batch.status != "VALIDATED":
        raise _err(409, f"只有待确认的批次可以重新校验（当前状态：{batch.status}）")
    if not batch.file_content:
        raise _err(400, "该批次没有保留原文件，请重新上传")
    spec = TEMPLATES.get(batch.template_code)
    if spec is None:
        raise _err(400, f"未知的导入类型：{batch.template_code}")
    parsed, detection = _parse_upload(batch.file_name, batch.file_content, spec)
    if not any(parsed.values()):
        raise _err(400, "文件没有数据行")
    _validate_batch(db, batch, parsed, detection)
    _audit(db, current, "import_revalidate", batch_no, {
        "valid": batch.valid_rows, "error": batch.error_rows,
    })
    db.commit()
    db.refresh(batch)
    return {**_serialize_batch(batch), **_pending_room_info(db, batch)}


@router.get("/imports", dependencies=[Depends(require_permission("asset_list", "view"))])
def list_batches(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    query = db.query(AssetImportBatch)
    total = query.count()
    rows = (
        query.order_by(AssetImportBatch.created_at.desc(), AssetImportBatch.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return {
        "items": [_serialize_batch(b) for b in rows],
        "total": total,
        "page": page,
        "size": page_size,
    }


@router.get("/imports/{batch_no}", dependencies=[Depends(require_permission("asset_list", "view"))])
def batch_detail(
    batch_no: str,
    status: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    batch = db.query(AssetImportBatch).filter(AssetImportBatch.batch_no == batch_no).first()
    if batch is None:
        raise _err(404, "导入批次不存在")
    query = db.query(AssetImportRow).filter(AssetImportRow.batch_id == batch.id)
    if status:
        query = query.filter(AssetImportRow.validation_status == status.upper())
    total = query.count()
    rows = (
        query.order_by(AssetImportRow.sheet_name, AssetImportRow.row_no)
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return {
        "batch": {**_serialize_batch(batch), **_pending_room_info(db, batch)},
        "rows": [
            {
                "id": r.id,
                "sheet_name": r.sheet_name,
                "row_no": r.row_no,
                "row_key": r.row_key,
                "raw_data": r.raw_data,
                "validation_status": r.validation_status,
                "error_code": r.error_code,
                "error_message": r.error_message,
                "target_table": r.target_table,
                "target_id": r.target_id,
            }
            for r in rows
        ],
        "total": total,
        "page": page,
        "size": page_size,
    }


@router.get(
    "/imports/{batch_no}/errors",
    dependencies=[Depends(require_permission("asset_list", "view"))],
)
def download_errors(
    batch_no: str,
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """下载错误行 CSV（含原始列 + 错误码 + 错误原因）。"""
    batch = db.query(AssetImportBatch).filter(AssetImportBatch.batch_no == batch_no).first()
    if batch is None:
        raise _err(404, "导入批次不存在")
    rows = (
        db.query(AssetImportRow)
        .filter(
            AssetImportRow.batch_id == batch.id,
            AssetImportRow.validation_status.in_(["ERROR", "DUPLICATE"]),
        )
        .order_by(AssetImportRow.sheet_name, AssetImportRow.row_no)
        .all()
    )
    columns = TEMPLATES.get(batch.template_code, {}).get("sheets", {})
    # 多工作表的模板：各表的列都放进表头，按行取值
    headers = list(dict.fromkeys(col for cols in columns.values() for col in cols))
    buffer = io.StringIO()
    buffer.write("\ufeff")
    writer = csv.writer(buffer)
    writer.writerow(["工作表", "行号", "错误码", "错误原因", *headers])
    for r in rows:
        raw = r.raw_data or {}
        writer.writerow([
            r.sheet_name,
            r.row_no,
            r.error_code or "",
            r.error_message or "",
            *[raw.get(h, "") for h in headers],
        ])
    buffer.seek(0)
    return StreamingResponse(
        iter([buffer.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=import_errors_{batch_no}.csv"},
    )


class ConfirmImportIn(BaseModel):
    # 确认继续导入的停用机房 id；未确认的停用机房只跳过该机房对应的行
    confirmed_room_ids: list[int] = Field(default_factory=list)


@router.post(
    "/imports/{batch_no}/confirm",
    dependencies=[Depends(require_permission("asset_list", "edit"))],
)
def confirm_import(
    batch_no: str,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
    body: ConfirmImportIn | None = None,
) -> dict:
    """确认写入（V7 API-A29）：逐行保存点，部分成功，结果逐行回传。

    所属机房对上但停用的行（PENDING_ROOM）在这里按机房裁决：确认继续的照常写入
    该停用机房的 room_id，未确认的只跳过这些行，其他行不受影响。
    """
    batch = db.query(AssetImportBatch).filter(AssetImportBatch.batch_no == batch_no).first()
    if batch is None:
        raise _err(404, "导入批次不存在")
    if batch.status not in ("VALIDATED", "COMPLETED_WITH_ERRORS"):
        raise _err(409, f"当前批次状态不允许确认导入：{batch.status}")
    if batch.status == "COMPLETED_WITH_ERRORS" and batch.imported_rows > 0:
        raise _err(409, "该批次已导入过，请勿重复提交")
    if batch.status == "COMPLETED":
        raise _err(409, "该批次已导入完成，请勿重复提交")
    rows = (
        db.query(AssetImportRow)
        .filter(
            AssetImportRow.batch_id == batch.id,
            AssetImportRow.validation_status == "VALID",
        )
        .all()
    )
    # 停用机房行：确认继续的一并导入，未确认的按机房跳过（同一机房多行只裁决一次）
    confirmed_rooms = {int(rid) for rid in (body.confirmed_room_ids if body is not None else [])}
    pending_rows = (
        db.query(AssetImportRow)
        .filter(
            AssetImportRow.batch_id == batch.id,
            AssetImportRow.validation_status == "PENDING_ROOM",
        )
        .all()
    )
    skipped_pending = 0
    for row in pending_rows:
        data = row.normalized_data or {}
        if int(data.get("room_id") or 0) in confirmed_rooms:
            rows.append(row)
        else:
            room_name = str(data.get("room_disabled") or "该机房")
            row.validation_status = "SKIPPED"
            row.error_code = "W-ROOM-SKIP"
            row.error_message = f"机房「{room_name}」已停用，未确认继续导入，已跳过"
            skipped_pending += 1
    if not rows:
        raise _err(400, "没有可导入的有效行")
    # TPL-02 需按 Sheet1 → Sheet2 → Sheet3 顺序处理（V7 §7.3）
    sheet_order = {"信息系统信息": 0, "子系统信息": 1, "关联IP资产信息": 2}
    rows.sort(key=lambda r: (sheet_order.get(r.sheet_name, 0), r.row_no))

    batch.status = "IMPORTING"
    db.commit()

    imported, failed = 0, 0
    written_asset_ids: list[int] = []
    written_ips: set[str] = set()
    writer_fn = _confirm_writers[batch.template_code]
    for row in rows:
        normalized = row.normalized_data or {}
        try:
            with db.begin_nested():
                target_table, target_id = writer_fn(db, normalized, batch, current)
            row.target_table = target_table
            row.target_id = target_id
            # 确认继续的停用机房行写入成功后归为有效
            if row.validation_status == "PENDING_ROOM":
                row.validation_status = "VALID"
                row.error_code = None
                row.error_message = None
            if target_table == "department_assets":
                written_asset_ids.append(target_id)
                ip = str(normalized.get("ip") or "").strip()
                if ip:
                    written_ips.add(ip)
            imported += 1
        except RowError as exc:
            row.validation_status = "ERROR"
            row.error_code = exc.code
            row.error_message = exc.message
            failed += 1
        except Exception as exc:  # noqa: BLE001
            row.validation_status = "ERROR"
            row.error_code = "E-WRITE-001"
            row.error_message = f"写入失败：{exc}"[:500]
            failed += 1
    # 导入不自动补 MAC：MAC 空着就保持空着，等对应的待认领记录认领、审批通过后再补
    # 台账有变化：只回写本次写入资产涉及的 IP；回写失败不影响已经写入的资产
    if written_ips:
        pool_status, pool_status_error = sync_pool_inbound_status_safely(db, written_ips)
    else:
        pool_status, pool_status_error = {}, ""
    batch.imported_rows = imported
    batch.error_rows = batch.error_rows + failed
    batch.skipped_rows = batch.skipped_rows + skipped_pending
    batch.status = "COMPLETED" if failed == 0 else "COMPLETED_WITH_ERRORS"
    batch.finished_at = beijing_now()
    _audit(db, current, "import_confirm", batch_no,
           {"imported": imported, "failed": failed, "skipped_pending_rooms": skipped_pending,
            "pool_status": pool_status})
    db.commit()
    db.refresh(batch)
    return {
        **_serialize_batch(batch),
        **_pending_room_info(db, batch),
        "skipped_pending_rooms": skipped_pending,
        "pool_status": pool_status, "pool_status_error": pool_status_error,
    }


# ============ 确认写入器（逐模板） ============

def _write_system_fields(db: Session, system: BusinessSystem, normalized: dict) -> None:
    """按非空字段更新系统（空值不覆盖），并同步子系统与访问地址。"""
    updatable = (
        "category_l1", "category_l2", "project_year", "system_type", "mlps_level",
        "is_critical_infra", "mlps_record_no", "mlps_eval_year", "deploy_env",
        "net_sec_org_id", "net_sec_owner", "net_sec_phone", "net_sec_mobile",
        "net_sec_email", "biz_org_id", "biz_owner", "biz_owner_contact",
        "ops_org_id", "ops_org_ext", "ops_owner", "ops_owner_contact",
        "maintain_org_id", "maintain_owner", "developer_name", "developer_contact",
        "developer_phone", "remark",
        "system_status", "deploy_location", "mlps_name", "mlps_evaluated", "maintain_groups",
    )
    changed = False
    for key in updatable:
        if key in normalized and normalized[key] is not None:
            if getattr(system, key) != normalized[key]:
                setattr(system, key, normalized[key])
                changed = True
    if normalized.get("access_urls") is not None:
        if list(system.access_urls or []) != normalized["access_urls"]:
            system.access_urls = normalized["access_urls"]
            changed = True
    if changed:
        system.version = int(system.version or 1) + 1
    for sub_name in normalized.get("subsystems") or []:
        exists = (
            db.query(BusinessSubsystem.id)
            .filter(
                BusinessSubsystem.system_id == system.id,
                BusinessSubsystem.subsystem_name == sub_name,
            )
            .first()
        )
        if exists is None:
            db.add(BusinessSubsystem(system_id=system.id, subsystem_name=sub_name))


def _confirm_tpl02(db: Session, normalized: dict, batch: AssetImportBatch, current: User):
    """信息系统列表的一行：按内容分发到关联 IP 资产、子系统、系统三种写入。"""
    # 「关联IP资产信息」的行：资产随文件一起入库
    if "asset_name" in normalized:
        return _confirm_asset_import(db, normalized, batch, current)
    # 通过 row 所在 sheet 判断目标，normalized 内含特征字段
    if "subsystem_name" in normalized and "ip" not in normalized:
        system = _match_system(db, name=normalized["system_name"])
        if system is None:
            raise RowError("E-SYS-404", f"系统不存在：{normalized['system_name']}")
        sub = (
            db.query(BusinessSubsystem)
            .filter(
                BusinessSubsystem.system_id == system.id,
                BusinessSubsystem.subsystem_name == normalized["subsystem_name"],
            )
            .first()
        )
        if sub is None:
            sub = BusinessSubsystem(system_id=system.id, subsystem_name=normalized["subsystem_name"])
            db.add(sub)
        if normalized.get("subsystem_code"):
            duplicate = (
                db.query(BusinessSubsystem.id)
                .filter(
                    BusinessSubsystem.system_id == system.id,
                    BusinessSubsystem.subsystem_code == normalized["subsystem_code"],
                    BusinessSubsystem.id != sub.id if sub.id else True,
                )
                .first()
            )
            if duplicate:
                raise RowError("E-SUB-DUP", f"子系统编码已存在：{normalized['subsystem_code']}")
            sub.subsystem_code = normalized["subsystem_code"]
        # 子系统表只有负责人、备注几个字段：负责人取运维负责人，没有时取业务负责人
        sub.owner_name = normalized.get("ops_owner") or normalized.get("biz_owner") or sub.owner_name
        if normalized.get("remark"):
            sub.remark = normalized["remark"]
        db.flush()
        return "business_subsystems", sub.id

    if "ip" in normalized:
        system = _match_system(db, name=normalized["system_name"])
        if system is None:
            raise RowError("E-SYS-404", f"系统不存在：{normalized['system_name']}")
        asset = (
            db.query(DepartmentAsset)
            .filter(DepartmentAsset.ip == normalized["ip"])
            .first()
        )
        if asset is None:
            raise RowError("E-ASSET-404", f"IP 未入台账：{normalized['ip']}")
        if asset.lifecycle_status == "OUT_OF_USE":
            raise RowError("E-ASSET-405", f"资产已退库：{normalized['ip']}")
        if asset.lifecycle_status != "IN_USE":
            raise RowError("E-ASSET-404", f"资产未入库：{normalized['ip']}")
        subsystem_id = None
        if normalized.get("subsystem_name"):
            sub = (
                db.query(BusinessSubsystem)
                .filter(
                    BusinessSubsystem.system_id == system.id,
                    BusinessSubsystem.subsystem_name == normalized["subsystem_name"],
                )
                .first()
            )
            if sub is None:
                raise RowError("E-SUB-404", f"子系统不存在：{normalized['subsystem_name']}")
            subsystem_id = sub.id
        rel = (
            db.query(AssetSystemRel)
            .filter(
                AssetSystemRel.asset_id == asset.id,
                AssetSystemRel.system_id == system.id,
                AssetSystemRel.subsystem_id == subsystem_id,
            )
            .first()
        )
        if rel is None:
            rel = AssetSystemRel(
                asset_id=asset.id,
                system_id=system.id,
                subsystem_id=subsystem_id,
                relation_source="IMPORT",
                created_by=current.id,
            )
            db.add(rel)
        if normalized.get("port"):
            rel.port = normalized["port"]
        if normalized.get("deploy_env"):
            rel.deploy_env = normalized["deploy_env"]
        if normalized.get("remark"):
            rel.remark = normalized["remark"]
        if normalized.get("is_primary"):
            db.query(AssetSystemRel).filter(
                AssetSystemRel.asset_id == asset.id,
                AssetSystemRel.is_primary.is_(True),
                AssetSystemRel.id != rel.id if rel.id else True,
            ).update({"is_primary": False})
            rel.is_primary = True
            asset.system_id = system.id
            asset.system_name = system.system_name
        asset.layer_business = True
        db.flush()
        return "asset_system_rel", rel.id

    # Sheet1：系统建档
    system = _match_system(db, name=normalized["system_name"], code=normalized.get("system_code", ""))
    if system is None:
        code = normalized.get("system_code") or _next_system_code(db)
        system = BusinessSystem(
            system_code=code,
            system_name=normalized["system_name"],
            source_type="IMPORT",
            status="ACTIVE",
            version=1,
            created_by=current.id,
            updated_by=current.id,
        )
        db.add(system)
        db.flush()
    _write_system_fields(db, system, normalized)
    db.flush()
    return "business_systems", system.id


# 资产建档时按校验结果直接写入的字段（没有值的不写）
_ASSET_OPTIONAL_FIELDS = (
    "mac", "category_l2", "app_ops_dept", "app_ops_org_id", "app_ops_owner", "app_ops_owner_phone",
    "biz_owner", "biz_owner_phone", "network_security_dept", "net_sec_org_id", "security_owner",
    "security_owner_phone", "middleware_ops_dept", "middleware_ops_owner", "db_ops_dept", "db_ops_owner",
    "system_ops_dept", "system_ops_owner", "terminal_group", "terminal_user_phone", "location",
    "cloud", "ip_external", "ip_internal", "device_vendor", "device_model", "serial_no", "room_id",
    "cabinet", "u_position", "os_name", "domains", "remark",
)


def _confirm_asset_import(db: Session, normalized: dict, batch: AssetImportBatch, current: User):
    """关联IP资产信息 / 终端 / 设备（以及旧版 TPL-08）共用：导入即入库。

    资产直接写成已入库（``IN_USE`` / ``APPROVED``），不生成入库审批单，并挂载到业务系统。
    """
    # 写入前再判一次重（保存点内，捕获并发写入）：所属部门 + 内网 IP，不看 MAC
    duplicate = find_ledger_duplicate_by_dept_ip(
        db,
        ip=normalized["ip"],
        org_node_id=normalized.get("org_node_id"),
    )
    if duplicate:
        raise RowError(
            "E-ASSET-IP-DUP",
            f"所属部门和内网 IP 重复：该部门下 IP {normalized['ip']} 在台账中已存在"
            f"（{duplicate.asset_code or duplicate.id}）",
        )
    code = None
    for _ in range(5):
        candidate = _next_asset_code(db)
        if db.query(DepartmentAsset.id).filter(DepartmentAsset.asset_code == candidate).first() is None:
            code = candidate
            break
    if code is None:
        raise RowError("E-WRITE-001", "资产编号生成失败")
    extra = {"import_source": batch.template_code}
    if normalized.get("terminal_user"):
        extra["terminal_user"] = normalized["terminal_user"]
    if is_terminal_category(normalized.get("category_l1")) and not normalized.get("mac"):
        # 终端没带 MAC：按 IP 直接入库，MAC 保持空着，等对应认领审批通过后再补
        extra["mac_pending"] = True
    extra.update(normalized.get("extra_fields") or {})
    now = beijing_now()
    asset = DepartmentAsset(
        asset_code=code,
        asset_name=normalized["asset_name"],
        ip=normalized["ip"],
        ip_external=None,
        ip_internal=None,
        category_l1=normalized["category_l1"],
        deploy_env=normalized.get("deploy_env") or "PROD",
        lifecycle_status="IN_USE",
        review_status="APPROVED",
        inbound_mode="BATCH_IMPORT",
        inbound_at=now,
        batch_no=batch.batch_no,
        org_node_id=normalized["org_node_id"],
        extra_fields=extra,
        layer_business=False,
        version=1,
        created_by=current.id,
        updated_by=current.id,
    )
    for key in _ASSET_OPTIONAL_FIELDS:
        if normalized.get(key) is not None:
            setattr(asset, key, normalized[key])
    db.add(asset)
    db.flush()
    # 标签：风险 + 终端子类
    tag_codes = []
    if normalized.get("risk_tag"):
        tag_codes.append(normalized["risk_tag"])
    if normalized.get("subtype_tag"):
        tag_codes.append(normalized["subtype_tag"])
    for tag_code in tag_codes:
        tag = db.query(AssetTagDict).filter(AssetTagDict.tag_code == tag_code).first()
        if tag is not None:
            db.add(
                AssetTagRel(
                    asset_id=asset.id,
                    tag_id=tag.id,
                    dimension_code=tag.dimension_code,
                    created_by=current.id,
                )
            )
    # 业务系统 / 子系统：第一组来自本行，其余来自文件里同一 IP 的其他行
    links = [(
        normalized.get("system_id"), normalized.get("subsystem_id"),
        normalized.get("system_name"), normalized.get("subsystem_name"),
    )]
    links.extend(
        (
            item.get("system_id"), item.get("subsystem_id"),
            item.get("system_name"), item.get("subsystem_name"),
        )
        for item in normalized.get("extra_systems") or []
    )
    primary_linked = False
    linked_any = False
    for position, (system_id, subsystem_id, system_name, subsystem_name) in enumerate(links):
        system = None
        if system_id is not None:
            system = db.query(BusinessSystem).filter(BusinessSystem.id == system_id).first()
        elif system_name:
            # 校验时系统还没入库（同一个文件里先建系统），写入时再按名称找一次
            system = _match_system(db, name=system_name)
        if system is None:
            if normalized.get("require_system"):
                raise RowError("E-SYS-404", f"系统不存在：{system_name}")
            continue
        subsystem = None
        if subsystem_id is not None:
            subsystem = db.query(BusinessSubsystem).filter(BusinessSubsystem.id == subsystem_id).first()
        elif subsystem_name:
            subsystem = (
                db.query(BusinessSubsystem)
                .filter(
                    BusinessSubsystem.system_id == system.id,
                    BusinessSubsystem.subsystem_name == subsystem_name,
                )
                .first()
            )
        db.add(
            AssetSystemRel(
                asset_id=asset.id,
                system_id=system.id,
                subsystem_id=subsystem.id if subsystem is not None else None,
                deploy_env=normalized.get("deploy_env"),
                is_primary=position == 0,
                relation_source="IMPORT",
                created_by=current.id,
            )
        )
        linked_any = True
        if position == 0:
            asset.system_id = system.id
            asset.system_name = system.system_name
            asset.subsystem_id = subsystem.id if subsystem is not None else None
            asset.subsystem_name = subsystem.subsystem_name if subsystem is not None else None
            primary_linked = True
    if not primary_linked and normalized.get("system_name"):
        # 系统对不上的资产只保留填写的名称，后续可在资产详情里重新关联
        asset.system_name = normalized["system_name"]
        asset.subsystem_name = normalized.get("subsystem_name")
    # 分层标记与手工录入/系统关联接口保持一致：真正挂上至少一条系统关联才算业务层资产
    asset.layer_business = linked_any
    db.flush()
    return "department_assets", asset.id


def _confirm_tpl05(db: Session, normalized: dict, batch: AssetImportBatch, current: User):
    cidr = normalized["cidr"]
    net = ipaddress.ip_network(cidr, strict=False)
    existing = (
        db.query(NetworkSegment)
        .filter(
            NetworkSegment.segment_type == "DEPT_BUSINESS",
            NetworkSegment.status != "DELETED",
        )
        .all()
    )
    target = None
    cross_conflict = False
    vdc = (
        db.query(NetworkSegment.cidr)
        .filter(NetworkSegment.segment_type == "VDC_SAFETY", NetworkSegment.status == "ACTIVE")
        .all()
    )
    for (vdc_cidr,) in vdc:
        try:
            if net.overlaps(ipaddress.ip_network(vdc_cidr, strict=False)):
                cross_conflict = True
                break
        except ValueError:
            continue
    for seg in existing:
        try:
            other = ipaddress.ip_network(seg.cidr, strict=False)
        except ValueError:
            continue
        if seg.cidr == cidr:
            target = seg
            break
        if net.overlaps(other):
            raise RowError("E-SEG-OVERLAP", f"与已有业务网段 {seg.cidr} 重叠")
    if target is None:
        target = NetworkSegment(
            segment_name=normalized["segment_name"],
            segment_type="DEPT_BUSINESS",
            cidr=cidr,
            org_node_id=normalized["org_node_id"],
            dept_node_id=normalized.get("dept_node_id"),
            vlan=normalized.get("vlan"),
            gateway=normalized.get("gateway"),
            cross_conflict=cross_conflict,
            status=normalized.get("status") or "ACTIVE",
            source="IMPORT",
            remark=normalized.get("remark"),
            version=1,
            created_by=current.id,
            updated_by=current.id,
        )
        db.add(target)
    else:
        target.segment_name = normalized["segment_name"]
        target.org_node_id = normalized["org_node_id"]
        target.dept_node_id = normalized.get("dept_node_id")
        target.vlan = normalized.get("vlan")
        target.gateway = normalized.get("gateway")
        target.status = normalized.get("status") or "ACTIVE"
        target.remark = normalized.get("remark")
        target.version = int(target.version or 1) + 1
        target.updated_by = current.id
    db.flush()
    systems = normalized.get("systems") or []
    if systems:
        db.query(NetworkSegmentSystem).filter(
            NetworkSegmentSystem.segment_id == target.id
        ).delete()
        for sys_name in systems:
            sys_obj = _match_system(db, name=sys_name)
            if sys_obj is None:
                raise RowError("E-SYS-404", f"关联业务系统不存在：{sys_name}")
            db.add(NetworkSegmentSystem(segment_id=target.id, system_id=sys_obj.id, created_by=current.id))
    db.flush()
    return "network_segments", target.id


def _confirm_tpl06(db: Session, normalized: dict, batch: AssetImportBatch, current: User):
    room = db.query(ServerRoom).filter(ServerRoom.room_code == normalized["room_code"]).first()
    if room is None:
        other = (
            db.query(ServerRoom)
            .filter(ServerRoom.room_name == normalized["room_name"])
            .first()
        )
        if other is not None:
            raise RowError("E-ROOM-NAME-DUP", f"机房名称已被其他机房使用：{normalized['room_name']}")
        room = ServerRoom(
            room_code=normalized["room_code"],
            room_name=normalized["room_name"],
            location=normalized.get("location"),
            status=normalized.get("status") or "ACTIVE",
            remark=normalized.get("remark"),
            source="IMPORT",
            batch_no=batch.batch_no,
            version=1,
            created_by=current.id,
            updated_by=current.id,
        )
        db.add(room)
    else:
        other = (
            db.query(ServerRoom)
            .filter(ServerRoom.room_name == normalized["room_name"], ServerRoom.id != room.id)
            .first()
        )
        if other is not None:
            raise RowError("E-ROOM-NAME-DUP", f"机房名称已被其他机房使用：{normalized['room_name']}")
        room.room_name = normalized["room_name"]
        room.location = normalized.get("location")
        room.status = normalized.get("status") or "ACTIVE"
        room.remark = normalized.get("remark")
        room.version = int(room.version or 1) + 1
        room.updated_by = current.id
    db.flush()
    return "server_rooms", room.id


def _confirm_tpl07(db: Session, normalized: dict, batch: AssetImportBatch, current: User):
    api = (
        db.query(ApiAsset)
        .filter(
            ApiAsset.system_id == normalized["system_id"],
            ApiAsset.api_url == normalized["api_url"],
            ApiAsset.http_method == normalized["http_method"],
        )
        .first()
    )
    fields = (
        "api_name", "description", "transport_protocol", "exposure_scope", "call_targets",
        "caller_count", "daily_calls", "auth_method", "authz_granularity", "unauth_risk",
        "sensitive_data", "sensitive_level", "desensitized", "waf_gateway", "rate_limited",
        "call_log_enabled", "log_retention", "audit_alert", "security_tested",
        "owner_name", "owner_phone", "remark",
    )
    if api is None:
        code = _next_api_code(db)
        api = ApiAsset(
            api_code=code,
            api_name=normalized["api_name"],
            system_id=normalized["system_id"],
            api_url=normalized["api_url"],
            http_method=normalized["http_method"],
            source="IMPORT",
            status="ACTIVE",
            batch_no=batch.batch_no,
            extra_fields=normalized.get("extra_fields") or {},
            version=1,
            created_by=current.id,
            updated_by=current.id,
        )
        for key in fields:
            if key in normalized and normalized[key] is not None:
                setattr(api, key, normalized[key])
        if normalized.get("online_date"):
            api.online_date = _parse_iso_date(normalized["online_date"])
        db.add(api)
    else:
        for key in fields:
            if key in normalized and normalized[key] is not None:
                setattr(api, key, normalized[key])
        if normalized.get("online_date"):
            api.online_date = _parse_iso_date(normalized["online_date"])
        if normalized.get("extra_fields"):
            merged = dict(api.extra_fields or {})
            merged.update(normalized["extra_fields"])
            api.extra_fields = merged
        api.version = int(api.version or 1) + 1
        api.updated_by = current.id
    db.flush()
    return "api_assets", api.id


def _parse_iso_date(text: str):
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None


def _next_api_code(db: Session) -> str:
    year = datetime.now().year
    prefix = f"API-{year}-"
    last = (
        db.query(func.max(ApiAsset.api_code))
        .filter(ApiAsset.api_code.like(f"{prefix}%"))
        .scalar()
    )
    seq = 1
    if last:
        try:
            seq = int(str(last).rsplit("-", 1)[-1]) + 1
        except ValueError:
            seq = 1
    return f"{prefix}{seq:05d}"


# 信息系统列表（TPL-01，以及历史编码 TPL-02）一个文件里有系统、子系统、关联 IP 三种行，
# 由 _confirm_tpl02 按每行的内容分发
_confirm_writers = {
    "TPL-01": _confirm_tpl02,
    "TPL-02": _confirm_tpl02,
    "TPL-03": _confirm_asset_import,
    "TPL-04": _confirm_asset_import,
    "TPL-05": _confirm_tpl05,
    "TPL-06": _confirm_tpl06,
    "TPL-07": _confirm_tpl07,
    "TPL-08": _confirm_asset_import,
}
