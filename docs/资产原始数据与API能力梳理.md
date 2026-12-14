# 资产原始数据与 API 能力梳理

> 生成时间：2026-12-14
> 数据统计：本地开发库 `soar_dev`（`count(*)` 实测）
> 用途：原始数据字段级台账 + API 能力分块，作为后续数据加工与功能设计的输入

---

## 1. 数据源总览

| 来源 | 接入方式 | 设备/凭据 | 原始表 | 本地行数 | 同步入口 |
|---|---|---|---|---|---|
| 综合运管平台 | Excel 手工导入 | 无（文件） | `govcloud_cloud_hosts` / `govcloud_bare_metals` / `govcloud_networks` / `govcloud_elastic_ips` | 29,723 / 556 / 201,335 / 58,620 | 资产发现页上传 |
| 内网资产测绘（Foeye3） | HTTP API（`Api-Token`） | `devices.auth_type=foeye3` | `foeye3_hosts` / `foeye3_services` | 2,833 / 25,281 | `POST /govcloud/intranet-mapping/sync` |
| 青藤万相 | HTTP API（登录签名） | `devices.auth_type=qingteng` | `qingteng_hosts` / `qingteng_components` / `qingteng_asset_items` | 3,241 / 160,526 / 35,877 | 资产发现页同步（Celery） |
| 椒图云锁 | HTTP API（NGSOC 动态签名） | `devices.auth_type=jiaotu` | `jiaotu_hosts` / `jiaotu_asset_items` | 7,980 / 125,748 | 资产发现页同步（Celery） |
| 奇安信天擎 | ODP GraphQL（HMAC 签名） | `devices.auth_type=tianqing` | `tianqing_endpoints` / `tianqing_software` | 25,322 / 635,603 | 资产发现页同步（Celery） |

原始同步均为**手动触发**；Celery Beat 只负责夜间统一资产归集（`reconcile_unified_assets`）。

---

## 2. 公共列设计（所有 API 来源表通用）

| 列 | 说明 |
|---|---|
| `id` | 自增主键 |
| `source_id` | 业务唯一键，`{设备ID}:{业务主键}`，全局唯一约束 |
| `qingteng_device_id` / `jiaotu_device_id` / `tianqing_device_id` / `foeye3_device_id` | 来源平台设备 ID（多套同厂商平台共表） |
| `*_device_name` | 来源平台名称快照 |
| `batch_id` | 同步批次 ID → `govcloud_import_batches` |
| `row_hash` | 内容指纹，增量同步跳过未变化行 |
| `extra` | JSONB，接口未知字段兜底 |
| `created_at` / `updated_at` | 入库/更新时间（北京时间） |

批次表关键列：`resource_type`（如 `intranet_mapping_host:19`）、`status`、`phase`、`percent`、`excel_rows`、`unique_source_ids`、`inserted/updated/deleted/skipped`、`live_count`、`consistent`、`import_mode`（full/incremental）、`stats`、`note`。

---

## 3. 原始数据字段明细

### 3.1 综合运管平台（Excel，4 张表）

所有字段均以文本落库，`_id` 落为 `cmdb_id`；未列出的表头进 `extra_excel`。

| 表 | 字段 |
|---|---|
| 云主机 `govcloud_cloud_hosts` | `cmdb_id`、`instance_id`、`inst_id`、`instance_name`、`inst_name`、`ip_address`、`floatip_address`、`host_status`、`operating_system`、`cloud_env_type`、`cloud_env_id`、`cloud_processor_architecture`、`computing_type`、`vcpu`、`memory`、`data_disk`、`system_disk`、`system_disk_type`、`biz_region_name`、`user_department`、`user_department_id`、`user_department_idchain`、`applicant_department`、`applicant_department_id`、`applicant_department_idchain`、`data_status`、`data_source`、`create_time` |
| 裸金属 `govcloud_bare_metals` | 同上，`computing_type` 位置为 `compute_type` + `computing_type` |
| 网络资源 `govcloud_networks` | `cmdb_id`、`instance_id`、`inst_id`、`instance_name`、`inst_name`、`name`、`ip_address`、`cidr`、`mask`、`gateway`、`vlan`、`subnet`、`vpc`、`network_type`、`network_level`、`ip_version`、`ip_type`、`ip_ownership`、`cloud_env_type`、`cloud_env_id`、`biz_region_name`、部门字段组、`data_status`、`data_source`、`create_time`、`description`、`remark` |
| 弹性IP `govcloud_elastic_ips` | `cmdb_id`、`instance_id`、`inst_id`、`instance_name`、`inst_name`、`ip_address`、`floatip_address`、`bandwidth`、`bind_instance`、`bind_instance_id`、`ip_version`、`ip_type`、`cloud_env_type`、`cloud_env_id`、`biz_region_name`、部门字段组、`data_status`、`data_source`、`create_time` |

- 部门字段组：`user_department` / `user_department_id` / `user_department_idchain` / `applicant_department` / `applicant_department_id` / `applicant_department_idchain`
- 唯一覆盖**资产责任部门**的数据源；本地已导入全量数据（最近批次 2026-10-27），共 29,723 / 556 / 201,335 / 58,620 行。

### 3.2 内网资产测绘（Foeye3）

#### `foeye3_hosts`（一个 IP 一行）

| 字段 | 说明 | 取值/类型 |
|---|---|---|
| `ip` | IP 地址 | 文本，唯一键组成 |
| `state` | 在线状态值 | 1=在线，0=离线 |
| `state_label` | 在线状态 | 在线/离线 |
| `asset_level` | 资产等级 | 文本 |
| `name` | 资产名称 | 文本 |
| `mac` | MAC 地址 | 文本 |
| `city` / `province` | 城市/省份 | 文本 |
| `company` | 管理单元 | 文本 |
| `business_app` | 业务系统 | 文本 |
| `username` | 负责人 | 文本 |
| `computer_room` | 机房 | 文本 |
| `hostname` | 主机名 | 文本 |
| `website_title` | 网站标题 | 长文本 |
| `port_size` | 端口数 | 整数 |
| `add_way` | 发现方式 | 文本 |
| `is_honeypot` / `is_fraud` | 蜜罐/欺诈标记 | 布尔 |
| `is_xc` | 信创标记 | 整数 |
| `custom_fields` | 自定义字段 | JSON |
| `rule_infos` | 组件指纹（重字段） | JSON 数组，仅详情/导出 |
| `threat_status` | 风险摘要（重字段） | JSON，仅详情/导出 |

#### `foeye3_services`（一个 IP:端口 一行）

| 字段 | 说明 | 取值/类型 |
|---|---|---|
| `ip` | IP 地址 | 文本 |
| `port` | 端口 | 整数 |
| `protocol` | 协议 | 文本 |
| `domain` / `subdomain` | 主域名/子域名 | 文本 |
| `isdomain` | 是否域名 | 布尔 |
| `host` | 主机名 | 文本 |
| `jump_link` | 跳转链接 | 长文本 |
| `title` | 页面标题 | 长文本 |
| `banner` | Banner | 长文本 |
| `server` | 服务 | 长文本 |
| `lastchecktime` | 最后探测时间 | 文本 |
| `cert` | 证书 | 长文本 |
| `product` | 产品指纹 | JSON |
| `geoip` / `asn` | 地理信息 / ASN | JSON |
| `certs` | 证书信息 | JSON |
| `dom` | DOM 信息 | JSON |
| `rule_tags` | 规则标签 | JSON |
| `is_honeypot` / `is_fraud` | 蜜罐/欺诈标记 | 布尔 |
| `is_xc` | 信创标记 | 整数 |

> `body` / `header` 原文截断 4096 字符后放入 `extra`。

### 3.3 青藤万相

#### `qingteng_hosts`（一台主机一行）

| 字段 | 说明 |
|---|---|
| `agent_id` | Agent ID（业务唯一键组成） |
| `hostname` | 主机名 |
| `os_type` | 系统类型 `linux` / `win` |
| `display_ip` / `connection_ip` / `external_ip` / `internal_ip` / `proxy_ip` | 展示/连接/外部/内部/代理 IP |
| `platform` | 操作系统 |
| `kernel_version` | 内核版本 |
| `agent_status` / `agent_status_label` | Agent 状态：0=在线，1=离线，2=停用 |
| `online_status` | 在线状态值 |
| `last_online_time` / `offline_days` | 最后在线时间 / 离线天数 |
| `agent_version` | Agent 版本 |
| `biz_group_id` / `biz_group` | 业务组 |
| `host_tag_list` | 主机标签（JSON） |
| `charge_name` / `host_location` / `remark` | 负责人 / 位置 / 备注 |
| `cpu_core` / `cpu_brand` | CPU 核数 / 型号 |
| `memory_size` / `memory_usage` | 内存（MB）/ 使用率 |
| `disk_size` / `disk_usage` / `disk_count` | 磁盘容量（MB）/ 使用率 / 块数 |
| `manufacturer` / `product_name` / `serial_number` | 厂商 / 型号 / 序列号 |
| `network_cards` | 网卡（JSON） |

#### `qingteng_components`（主机上一个组件一行）

| 字段 | 说明 |
|---|---|
| `source_type` | 组件来源：`pkg` 安装包 / `app` 软件应用 / `dbinfo` 数据库 / `jar_pkg` Jar 包 / `webframe` Web 框架 |
| `os_type` | `linux` / `win` |
| `agent_id` / `hostname` / `display_ip` / `internal_ip` / `external_ip` / `biz_group` | 主机快照 |
| `name` / `name_norm` | 组件名 / 归一化名 |
| `version` / `version_norm` | 版本 / 归一化版本 |
| `component_type` | 组件类型 |
| `path` / `port` | 安装路径 / 端口 |
| `publisher` / `uname` / `install_time` | 发布者 / 运行用户 / 安装时间 |
| `remark` | 备注 |

#### `qingteng_asset_items`（主机上一个明细项一行）

| 字段 | 说明 |
|---|---|
| `module` | `account` 系统账号 / `accountgroup` 用户组 / `webapp` Web 应用 / `website` Web 站点 |
| `os_type` / `agent_id` / `hostname` / `display_ip` / `internal_ip` / `external_ip` / `biz_group` | 主机快照 |
| `name` / `name_norm` / `version` / `version_norm` | 名称与版本（含归一化） |
| `port` / `path` / `status` | 端口 / 路径 / 状态 |
| `payload` | 模块差异字段（JSON） |

`payload` 常见键：`uid`、`gid`、`lastLoginTime`、`serverName`、`domainName`、`rootPath`、`proto`、`type`。

### 3.4 椒图云锁

#### `jiaotu_hosts`（一台服务器一行）

| 字段 | 说明 |
|---|---|
| `machine_uuid` | 主机 UUID（业务唯一键组成） |
| `machine_name` | 服务器名 |
| `intranet_ip` / `extranet_ip` | 内网 / 出网 IP |
| `mac` | MAC 地址 |
| `os_type` | 0=Windows，1=Linux |
| `os_name` | 操作系统名称 |
| `online_status` | 在线状态（布尔） |
| `if_delete` | 卸载状态（布尔） |
| `agent_version` | Agent 版本 |
| `adv_version` | 0=基础版，1=增强版 |
| `manufacturer` / `serial` | 厂商 / 序列号 |
| `cpu` / `memory_size` | CPU / 内存（字节） |

> 硬件字段由单机详情 `zcForNGSOC` 回填，不会覆盖为空。

#### `jiaotu_asset_items`（主机上一个明细项一行）

| 字段 | 说明 |
|---|---|
| `module` | 安装包 `install_package` / 端口 `port` / 进程 `process` / 数据库 `database` / Web 服务 `web_server` / Web 框架 `web_frame` / 系统账号 `account` / 网络连接 `network_connection` / 启动服务 `start_service` |
| `os_type` / `machine_uuid` / `machine_name` / `intranet_ip` / `extranet_ip` | 主机快照 |
| `name` / `name_norm` / `version` / `version_norm` | 名称与版本（含归一化） |
| `port` / `protocol` / `path` | 端口 / 协议 / 路径 |
| `publisher` / `start_user` / `status` / `install_time` | 厂商 / 运行用户 / 状态 / 安装时间 |
| `payload` | 模块差异字段（JSON） |

`payload` 常见键：`releaseNo`、`installTime`、`packageSizeStr`、`installPackageType`、`source`、`pid`、`processName`、`startStatus`、`lastLoginTime`、`isAdmin`、`connectStatus`、`dstIp`、`dstPort`、`bindIp`、`webServerType`、`webFramePath`。

### 3.5 奇安信天擎

#### `tianqing_endpoints`（一台终端一行）

| 字段 | 说明 |
|---|---|
| `client_id` | 终端 ID（业务唯一键组成） |
| `computer_name` | 计算机名 |
| `ip` / `report_ip` | 通信 IP / 上报 IP |
| `mac` | MAC 地址 |
| `os_type` | 0=未知，1=Windows，2=Linux，3=macOS，4=Android，5=iOS，6=HarmonyOS |
| `os_name` / `os_version` / `kernel_version` | 系统名称 / 版本 / 内核 |
| `arch` | 0=未知，1=x86，2=x64，3=ARM，4=AArch64，5=MIPS，6=MIPS64 |
| `client_type` | 终端类型 |
| `group_name` / `group_path` | 终端分组 / 分组路径 |
| `online_status` / `last_online_time` | 在线状态 / 最后在线时间 |
| `activation` | 激活状态 |
| `login_account` / `domain` | 登录账号 / 登录域 |
| `computer_working_group` | 工作组 |
| `system_language` | 系统语言 |
| `main_program_version` / `virus_version` | 主程序版本 / 病毒库版本 |

#### `tianqing_software`（终端上一个软件一行）

| 字段 | 说明 |
|---|---|
| `client_id` / `computer_name` / `ip` / `os_type` / `group_name` | 终端快照 |
| `soft_name` / `name_norm` | 软件名 / 归一化名 |
| `version` / `version_norm` | 版本 / 归一化版本 |
| `soft_id` | 天擎软件库 ID（可用于漏洞关联） |
| `corp` | 厂商 |
| `install_source` / `install_time` | 安装来源 / 安装时间 |
| `license` | 授权信息 |
| `newest_ver` / `is_update` | 最新版本 / 是否可升级 |
| `size` | 软件大小 |

---

## 4. API 能力分块

### 4.1 内网资产测绘（Foeye3，5 个动作）

| 能力块 | 动作 | 接口 |
|---|---|---|
| 平台信息 | 测绘-系统信息 | `GET /v3/systems/info` |
| 测绘统计 | 测绘-资产概览 | `GET /v3/assets/overview` |
| IP 资产 | 测绘-IP资产列表 / 测绘-IP资产详情 | `GET /v3/assets?number=&size=` / `GET /v3/assets/details?id={ip}` |
| 端口服务 | 测绘-端口服务列表 | `GET /v3/asset_search?number=&size=` |

鉴权：请求头 `Api-Token`；业务成功判断 `code == 200`；分页参数 `number` / `size`。

### 4.2 青藤万相（144 个动作，8 个能力块）

| 能力块 | 数量 | 代表接口 | 能力 |
|---|---|---|---|
| 资产采集 | 31 | `/external/api/assets/host/{linux\|win}`、`process`、`account`、`port`、`webapp`、`website`、`pkg`、`dbinfo`、`webframe`、`jar_pkg`、`service`、`task`、`env`、`kernelmodule`、`group` | 主机/进程/账号/端口/站点/组件全量清点 |
| 漏洞风险 | 51 | `/external/api/vul/patch/*`、`app/*`、`system/*`、`access/*`、`account/*`、`weakpwd/*`、`poc/*`、`/websecurity/weakfile/*` | 补丁、应用/系统风险、对外访问性、账号风险、弱密码、Web 风险文件、POC 漏洞检测作业 |
| 入侵检测 | 28 | `/external/api/detect/*`、`/websecurity/webshell/*` | 可疑操作、暴力破解、异常登录、WebShell、反弹 Shell、本地提权、后门、蜜罐 |
| 基线核查 | 14 | `/external/api/baseline/*` | 基线任务、规则、检查结果、失败主机、应用基线授权 |
| 快速任务 | 6 | `/external/api/fastjob/*` | 检测项、快速作业、执行记录、结果、失败主机 |
| 主机发现 | 3 | `/external/api/discoveredhost/list`、`/external/api/assetdiscovery/job/*` | 未纳管主机发现结果与任务 |
| 微隔离 | 10 | `/external/api/ms-srv/api/*` | 一键隔离、微隔离主机、黑/白名单策略与策略集 |
| 系统审计 | 1 | `/external/api/system/audit` | 平台操作审计日志 |

### 4.3 奇安信天擎（26 个 GraphQL 查询，接口统一 `POST /Gql/S`）

| 能力块 | 查询 | 能力 |
|---|---|---|
| 组织与分组 | `Q_TREE_ROOT`、`Q_TREE_CHILDREN`、`Q_NODES_BY_NAME` | 组织树、按名称定位分组 |
| 终端资产 | `Q_CLIENTS`、`Q_CLIENT_BASIC`、`Q_CLIENT_HARDWARE`、`Q_UN_ASSET_NODE`、`Q_UN_ASSETS` | 终端清单、基本信息、硬件、应纳管硬件资产 |
| 病毒防护 | `Q_CLIENT_ANTIVIRUS` | 病毒库版本、防护状态 |
| 补丁管理 | `Q_PATCH_SUMMARY`、`Q_PATCH_LIST`、`Q_KBID_CLIENTS`、`Q_PATCH_DETAIL` | 补丁统计、终端补丁、按 KB 反查终端 |
| 基线 | `Q_CLIENT_BASELINE` | 基线核查结果 |
| 软件 | `Q_CLIENT_SOFTWARE`、`Q_SOFT_CLIENTS` | 终端软件清单、按软件名/版本反查终端 |
| 移动存储 | `Q_STORAGE_CATEGORIES`、`Q_STORAGE_DEVICES` | 移动存储分类与设备记录 |
| 任务 | `Q_PLAN_CARRIERS`、`Q_CARRIER_TASKS` | 任务批次、终端执行结果 |
| 安全评估 | `Q_GROUP_SEC_ASSESS`、`Q_CLIENT_SEC_ASSESS`、`Q_ASSESS_ITEMS_ALL`、`Q_ASSESS_ITEMS_GROUP`、`Q_ASSESS_ITEM_CLIENTS` | 分组/终端安全评分、评估项概况与明细 |

### 4.4 椒图云锁（7 个动作）

| 能力块 | 动作 | 接口 |
|---|---|---|
| 资产 | 服务器列表 / 按 IP 查 UUID / 服务器资产详情 | `listMachineBaseInfos` / `queryMachineUuidByIp` / `zcForNGSOC` |
| 漏洞 | 漏洞列表（按创建时间范围） | `/api/scanSrv/loopholesInfoController/listAll` |
| 弱口令 | 弱口令扫描项列表 | `/api/scanSrv/weakPasswordController/listWeakPasswordItems` |
| 任务 | OneCall 任务结果 | `/api/agentSettingSrv/protectManageController/oneCallTaskResult` |
| 同步 | 触发资产同步 | Celery `sync_jiaotu_assets` |

### 4.5 综合运管平台

无 API，仅 Excel 导入。

---

## 5. 除「拉原始数据」外的 API 用途

| 用途 | 依赖平台/接口 | 现状 |
|---|---|---|
| 漏洞/补丁/弱口令实时查询 | 青藤 vul 块、椒图漏洞与弱口令、天擎补丁 | 动作可查，未落库 |
| 基线合规查询 | 青藤 baseline、天擎 `Q_CLIENT_BASELINE` | 动作可查，未落库 |
| 入侵检测 | 青藤 detect 块（WebShell/暴力破解/异常登录/后门/蜜罐等） | 动作可查，未落库 |
| 扫描作业编排与结果回收 | 青藤 POC 作业、快速任务、主机发现任务 | 动作可查 |
| 隔离与策略查询 | 青藤微隔离、椒图 OneCall | 动作可查 |
| 终端管控与安全评估 | 天擎病毒防护、移动存储、安全评估 | 动作可查 |
| 暴露面与指纹分析 | 测绘资产详情/端口服务 | 数据已落库 |
| 联动处置 | 安博通封禁 + 青藤隔离 + 椒图 OneCall | 设备动作/工作流已具备 |

---

## 6. 资产对象模型与模块边界

### 6.1 为什么字段清单不足以划模块

现有 11 张表是「来源视角」而不是「资产对象视角」，存在四个结构性问题：

1. **同一对象多源重复**：一台服务器在青藤、椒图、天擎各一行；一个 IP 在测绘和主机表各一份；
2. **粒度不统一**：IP、主机、IP:端口、组件、账号、网段混在不同表；
3. **主键不统一**：`agent_id` / `machine_uuid` / `client_id` / IP / `cmdb_id`，无统一 `asset_id`；
4. **属性重叠且冲突**：主机名、IP、OS、在线状态多源都有，但没有权威源定义。

因此「业务模块梳理」与「资产模块边界」需要先抽象出**资产对象**，再定义对象归属、生命周期和消费方，而不是按表划分。

另外要区分两个概念：

- **业务模块（业务系统/应用维度）**：资产属于哪个业务系统/业务模块。当前只有测绘 `business_app`（业务系统）和青藤 `biz_group`（业务组）两个弱字段，**没有业务系统主数据表，也没有资产-业务关联表**，无法完成业务模块梳理；
- **资产模块（资产对象/类型维度）**：主机、终端、组件、端口、账号等对象如何分域。当前没有资产分类字典（`asset_type_templates` 为 0），只有来源平台视角。

### 6.2 资产对象定义（7 类）

| 对象 | 定义 | 粒度 | 稳定主键 | 主要来源 | 建议归属模块 |
|---|---|---|---|---|---|
| 计算节点 | 服务器/终端等可运行 Agent 的机器 | 一台机器 | `agent_id` / `machine_uuid` / `client_id` | 青藤主机、椒图主机、天擎终端、Excel 云主机/裸金属 | 资产台账 |
| 软件组件 | 安装在计算节点上的软件/包/数据库/框架 | 主机 + 组件 | 主机标识 + `name_norm` + `version_norm` | 青藤组件、天擎软件、椒图安装包/数据库/Web | 软件资产 |
| 服务端点 | IP + 端口 + 协议的可访问服务 | IP:端口:协议 | IP + 端口 + 协议 | 测绘端口服务、椒图端口 | 暴露面资产 |
| Web 站点/应用 | 域名/站点/应用及其技术栈 | 站点/应用 | 域名或根路径 | 测绘端口（域名/标题/证书）、青藤 Web 应用/站点、椒图 Web 服务/框架 | 暴露面资产 |
| 主机账号 | 主机上的系统账号/用户组 | 主机 + 账号 | 主机标识 + 账号名 | 青藤账号/用户组、椒图系统账号 | 身份资产 |
| 网络资源 | 网段/VLAN/VPC/弹性 IP | 网段或 IP | `cmdb_id` / IP | Excel 网络资源、弹性 IP、测绘 IP | 网络资产 |
| 组织与业务归属 | 部门/业务组/业务系统映射 | 维度 | 组织编码 | Excel 部门字段、青藤业务组、测绘 `business_app` | 组织维度（主数据） |

非资产对象（由风险/运营模块持有，通过对象 ID 关联）：漏洞、补丁、基线项、告警、扫描任务、处置记录。

### 6.3 数据表 → 资产对象映射

| 表 | 映射对象 | 粒度 | 说明 |
|---|---|---|---|
| `qingteng_hosts` | 计算节点 | 一台主机 | 服务器视角，含业务组/负责人 |
| `jiaotu_hosts` | 计算节点 | 一台服务器 | 服务器视角，含 UUID/硬件 |
| `tianqing_endpoints` | 计算节点 | 一台终端 | 办公终端视角，含分组/病毒库版本 |
| `govcloud_cloud_hosts` / `govcloud_bare_metals` | 计算节点 | 一台云资源 | 云资源登记视角，唯一带部门归属 |
| `foeye3_hosts` | 网络位置（IP） | 一个 IP | **暴露面观测**，不并入主机台账 |
| `foeye3_services` | 服务端点 + Web 站点 | IP:端口 | 含指纹、证书、地理、威胁标签 |
| `qingteng_components` | 软件组件 | 主机 + 组件 | 5 类来源，CVE 匹配主数据 |
| `tianqing_software` | 软件组件 | 终端 + 软件 | 含厂商/最新版本/可升级标记 |
| `qingteng_asset_items` | 按 `module` 拆分 | 主机 + 条目 | `account`/`accountgroup` → 主机账号；`webapp`/`website` → Web 站点 |
| `jiaotu_asset_items` | 按 `module` 拆分 | 主机 + 条目 | `install_package`/`database`/`web_server`/`web_frame` → 软件组件；`port` → 服务端点；`account` → 主机账号；`process`/`network_connection`/`start_service` → **运行时观测，不纳入资产对象** |
| `govcloud_networks` | 网络资源 | 网段 | 网段/VLAN/VPC 主数据 |
| `govcloud_elastic_ips` | 网络资源（IP） | 一个 IP | 公网/弹性 IP 及绑定关系 |

### 6.4 同一对象的多源关系与权威源

**计算节点**：青藤/椒图/天擎是同一对象的三个「管控平台投影」，Excel 云主机/裸金属是「云资源登记投影」。合并顺序：MAC/序列号 → 主机名 + IP → IP（IP 重复不参与），已有 `unified_assets` 归集设计。

| 属性 | 权威源 | 备选/补充 |
|---|---|---|
| 主机名、OS、CPU、内存、磁盘、序列号、在线状态 | 青藤/椒图/天擎（按 Agent 覆盖范围） | Excel（云资源规格） |
| 部门归属 | Excel 部门字段 + 组织树 | 无 |
| 业务组/负责人 | 青藤 `biz_group` / `charge_name` | 测绘 `company` / `username` |
| 业务系统 | 测绘 `business_app`（唯一来源） | 无 |
| 暴露端口、指纹、证书、地理 | 测绘端口服务 | 椒图/青藤端口（内网视角） |
| 软件/组件版本 | 青藤组件 / 天擎软件 / 椒图安装包 | 无 |
| 资产风险标签 | 测绘 `rule_infos`/`threat_status` | 青藤/椒图/天擎风险接口（未落库） |

**软件组件**：三源按「主机标识 + `name_norm` + `version_norm`」合并，`component_type` / `source_type` 保留来源分类。

**服务端点**：测绘（外网视角）与椒图 `port`、青藤 `webapp`（主机视角）语义不同，应保留观察视角字段，不做直接合并。

### 6.5 关键属性覆盖矩阵

| 属性 | 青藤主机 | 椒图主机 | 天擎终端 | 测绘 IP | 测绘端口 | 青藤组件 | 天擎软件 | 椒图明细 | Excel |
|---|---|---|---|---|---|---|---|---|---|
| 主机名 | 有 | 有 | 有 | 有 | 有 | 有 | 有 | 有 | 有 |
| IP | 有 | 有 | 有 | 有 | 有 | 有 | 有 | 有 | 有 |
| MAC | 部分（网卡 JSON） | 有 | 有 | 有 | 无 | 无 | 无 | 无 | 无 |
| OS | 有 | 有 | 有 | 无 | 无 | 有 | 有 | 有 | 有 |
| CPU/内存 | 有 | 有 | 部分（硬件接口未落库） | 无 | 无 | 无 | 无 | 无 | 有 |
| 磁盘 | 有 | 无 | 部分（未落库） | 无 | 无 | 无 | 无 | 无 | 有 |
| 序列号 | 有 | 有 | 无 | 无 | 无 | 无 | 无 | 无 | 无 |
| 在线状态 | 有 | 有 | 有 | 有 | 无 | 无 | 无 | 无 | 无 |
| Agent/主程序版本 | 有 | 有 | 有 | 无 | 无 | 无 | 无 | 无 | 无 |
| 业务组 | 有 | 无 | 有（分组） | 无 | 无 | 有 | 有 | 有 | 无 |
| 负责人 | 有 | 无 | 无 | 有 | 无 | 无 | 无 | 无 | 无 |
| 部门 | 无 | 无 | 无 | 无 | 无 | 无 | 无 | 无 | 有 |
| 业务系统 | 无 | 无 | 无 | 有 | 无 | 无 | 无 | 无 | 无 |
| 端口 | 无 | 无 | 无 | 无 | 有 | 无 | 无 | 有 | 无 |
| 组件版本 | 无 | 无 | 无 | 无 | 无 | 有 | 有 | 有 | 无 |
| 域名 | 无 | 无 | 无 | 无 | 有 | 无 | 无 | 无 | 无 |
| 证书 | 无 | 无 | 无 | 无 | 有 | 无 | 无 | 无 | 无 |
| 风险标签 | 无（接口可查） | 无（接口可查） | 无（接口可查） | 有 | 有 | 无 | 无 | 无 | 无 |

结论：**没有任何单一来源能独立支撑完整资产台账**；主机属性靠 Agent 三源，部门靠 Excel，业务系统只有测绘，组件靠青藤/天擎/椒图，暴露面靠测绘。

### 6.6 资产对象关系

```mermaid
erDiagram
    ORGANIZATION ||--o{ COMPUTE_NODE : owns
    BUSINESS_SYSTEM ||--o{ BUSINESS_MODULE : contains
    BUSINESS_MODULE ||--o{ ASSET_LINK : binds
    COMPUTE_NODE ||--o{ ASSET_LINK : belongs
    COMPUTE_NODE ||--o{ SOFTWARE_COMPONENT : installs
    COMPUTE_NODE ||--o{ HOST_ACCOUNT : has
    COMPUTE_NODE ||--o{ SERVICE_ENDPOINT : listens
    NETWORK_IP ||--o{ SERVICE_ENDPOINT : exposes
    SERVICE_ENDPOINT ||--o{ WEB_SITE : hosts
    COMPUTE_NODE }o--o{ NETWORK_IP : binds
    RISK_OBJECT }o--|| COMPUTE_NODE : affects
    RISK_OBJECT }o--o| SOFTWARE_COMPONENT : affects
    RISK_OBJECT }o--o| SERVICE_ENDPOINT : affects
```

- `ASSET_LINK`（资产-业务关联）、`BUSINESS_SYSTEM` / `BUSINESS_MODULE`（业务主数据）目前**不存在**，是业务模块梳理的关键缺口；
- `NETWORK_IP` 目前散落在各表的 `ip` 字段，没有独立 IP 对象表；
- `RISK_OBJECT` 目前未落库。

### 6.7 资产模块边界建议

| 模块 | 负责对象 | 不负责 | 数据来源 |
|---|---|---|---|
| 资产台账（计算节点） | 计算节点对象、生命周期、归属 | 组件明细、端口明细、风险 | 青藤/椒图/天擎主机 + Excel 云资源 |
| 软件资产 | 软件组件、版本、分类、归一化 | 主机在线状态 | 青藤组件、天擎软件、椒图安装包 |
| 暴露面资产 | 服务端点、Web 站点、域名、证书 | 主机属性维护 | 测绘端口服务、椒图端口、青藤 Web |
| 网络资产 | 网段、VLAN、弹性 IP | 主机属性维护 | Excel 网络资源/弹性 IP、测绘 IP |
| 身份资产 | 主机账号、用户组 | 登录行为日志 | 青藤账号、椒图账号 |
| 组织与业务维度 | 部门、业务组、业务系统映射 | 资产明细 | Excel 部门、组织树、青藤业务组 |
| 数据接入 | 设备凭据、同步批次、数据质量 | 资产业务口径 | 设备管理 + `govcloud_import_batches` |

消费资产数据的非资产模块：漏洞与风险管理、终端安全合规、攻击面分析、联动处置。它们只存风险/任务对象，通过资产对象 ID 关联，不重复维护资产属性。

### 6.8 支撑业务模块梳理与边界划分仍缺的数据

| 缺口 | 影响 | 建议补充 |
|---|---|---|
| 无业务系统/业务模块主数据 | 无法把资产归到业务模块 | 新增业务系统台账（编码、名称、负责人、部门、等级）与业务模块台账 |
| 无资产-业务关联表 | 无法回答「某业务模块有哪些资产」 | 新增业务模块 ↔ 计算节点/域名/端点的关联表 |
| 无统一 `asset_id` | 各表无法稳定关联 | 先跑统一资产归集，产出 `unified_assets` 主键 |
| 无资产分类字典 | 无法区分服务器/终端/网络设备/安全设备 | 新增资产分类字典；用青藤 OS、天擎 `client_type`、椒图 `os_type` 做初始映射 |
| 部门归属仅综合运管 Excel 有（已导入云资源），其他来源无部门字段 | 部门维度只覆盖云资源 | 对接组织架构主数据或补充部门映射 |
| 业务系统仅测绘 `business_app` 一个文本字段 | 其余来源无法挂业务系统 | 业务系统主数据 + 人工/规则绑定 |
| 无 IP/域名对象表 | NAT、多网卡、域名-IP 关系无法表达 | 新增 IP 地址表与域名资产表 |
| 无资产变更历史 | 无法做资产变更审计 | 基于 `row_hash` 产出变更记录表 |
| 风险数据未落库 | 风险模块无法按资产聚合 | 风险对象表 + 定时/手动同步 |

## 7. 关联键与数据缺口

### 关联键

| 平台 | 稳定主键 | 可用关联键 |
|---|---|---|
| 青藤 | `agent_id` | `display_ip` / `connection_ip`、`hostname`、MAC |
| 椒图 | `machine_uuid` | `intranet_ip` / `extranet_ip`、`machine_name`、MAC |
| 天擎 | `client_id` | `ip` / `report_ip`、`computer_name`、MAC |
| 测绘 | `source_id(设备:IP)` | `ip`、`hostname`、`mac` |
| 综合运管 | `cmdb_id` / `instance_id` | `ip_address` / `floatip_address`、部门 |

### 已知缺口

1. 测绘数据无 Agent 标识，只能靠 IP/MAC 与主机类数据关联；
2. 青藤漏洞/基线/入侵检测、椒图漏洞/弱口令、天擎补丁/基线/安全评估目前只有设备动作实时查询，未落库；
3. 部门归属只覆盖综合运管 4 类 Excel（已导入），青藤/椒图/天擎/测绘均无部门字段；
4. 统一资产归集表（`unified_assets`）为 0，归集任务尚未在本地跑过；
5. 组件 CVE 匹配依赖 `name_norm` / `version_norm`，目前未做匹配率抽样验证。
