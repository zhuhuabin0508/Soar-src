"""应用配置模块。

使用 pydantic-settings 从环境变量与 ``.env`` 文件加载配置，
便于在不同环境（开发 / 测试 / 生产）间切换。
"""
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# backend 目录绝对路径，用于稳定定位 .env 文件
BASE_DIR: Path = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """应用配置项。

    所有字段均提供开发环境默认值，可被同名环境变量或 ``.env`` 文件覆盖。
    """

    DATABASE_URL: str = "postgresql+psycopg2://postgres:postgres@localhost:5432/soar"
    # 拆分的数据库连接参数（供 pg_dump / psql 等命令行工具使用）
    DB_USER: str = "postgres"
    DB_PASSWORD: str = "postgres"
    DB_HOST: str = "localhost"
    DB_PORT: int = 5432
    DB_NAME: str = "soar"
    # 连接池参数：backend 用默认值（大池）；worker/beat 通过环境变量调小，
    # 避免多进程叠加后超出 Postgres max_connections
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 10
    DB_LINKAGE_POOL_SIZE: int = 5
    DB_LINKAGE_MAX_OVERFLOW: int = 5
    # 封禁触发：并行消费线程数（进程内）；联动在途全局上限见 WORKFLOW_INFLIGHT_LIMIT
    # 在途上限 0 表示不限制（低频封禁场景推荐，避免「实例建了却不跑完封禁」）
    WORKFLOW_TRIGGER_CONCURRENCY: int = 2
    WORKFLOW_INFLIGHT_LIMIT: int = 0
    # 触发时效：超过该分钟数的历史告警不再研判（避免告警风暴后排队数小时才分析）
    WORKFLOW_TRIGGER_MAX_ALERT_AGE_MINUTES: int = 30
    REDIS_URL: str = "redis://localhost:6379/0"
    # P1-8: 各服务连接池上限收紧，峰值总和 < PG max_connections(100)
    SERVICE_NAME: str = "backend"
    CELERY_BROKER_URL: str = "redis://localhost:6379/0"
    CELERY_RESULT_BACKEND: str = "redis://localhost:6379/0"
    # 大屏/监控聚合：Redis 快照 + Beat 刷新，降低主池只读压力
    DASHBOARD_CACHE_ENABLED: bool = True
    DASHBOARD_CACHE_TTL_SEC: int = 60
    # True：API 进程内守护线程刷新 Redis/日表（不依赖单独起 Beat）；与 Beat 并存时靠 Redis 锁去重
    DASHBOARD_BACKEND_REFRESH: bool = True
    # 资产清单匹配索引：Redis 版本号 + 快照，减少多 worker 各自全表 SELECT
    ASSET_INDEX_REDIS_ENABLED: bool = True
    # 统一资产：多来源归集暂缓，默认关闭（隐藏入口并停止自动/定时归集）
    UNIFIED_ASSET_ENABLED: bool = False
    # 日汇总表：Beat 滚动重算，大屏聚合优先读表
    DAILY_STATS_ENABLED: bool = True
    DAILY_STATS_ROLLUP_DAYS: int = 8

    # Anthropic API Key：留空表示未配置，Agent 决策将走 Mock 降级路径
    ANTHROPIC_API_KEY: str = ""

    # ===== 鉴权与安全配置 =====
    # 运行环境标识：dev 跳过安全基线校验（仅日志警告）；production 强校验，
    # 使用默认 JWT_SECRET/管理员口令将拒绝启动。生产部署必须在 .env 中显式设置。
    APP_ENV: str = "dev"
    # JWT 签名密钥；生产环境必须通过 .env 注入强随机值（>=32 字节）
    JWT_SECRET: str = "soar-dev-secret-change-me-in-production-please"
    # JWT 访问令牌有效期（分钟）
    JWT_EXPIRE_MINUTES: int = 1440
    # JWT 算法
    JWT_ALGORITHM: str = "HS256"
    # 初始管理员账号（首次启动 seed 时创建）
    SEED_ADMIN_USERNAME: str = "admin"
    SEED_ADMIN_PASSWORD: str = "admin123"
    # CORS 允许的源；逗号分隔。默认仅允许本地前端
    CORS_ORIGINS: str = "http://localhost:8080,http://localhost:5173,http://127.0.0.1:8080"
    # Webhook 请求体最大字节数（默认 1MB）
    WEBHOOK_MAX_BODY_BYTES: int = 1024 * 1024
    # Webhook 限流：每个 workflow 每分钟最大请求数
    WEBHOOK_RATE_LIMIT_PER_MINUTE: int = 30
    # 开发调试开关：OTP 登录验证码是否明文回显在响应中（dev_code）。
    # 生产必须保持 false。未配置 SMTP 且此开关为 false 时，
    # /auth/otp/send 返回 503 业务错误且响应中绝不含验证码。
    ENABLE_DEV_CODE: bool = False

    BAN_ANALYST_AGENT_ID: int = 0
    WORKFLOW_SYSTEM_USER_ID: int = 0
    WORKFLOW_SOC_AGENT_ID: int = 0
    # 工单安全分析研判智能体（output_mode=ticket_analyst）；
    # 0 = 按名称「工单安全分析研判智能体」兜底解析，启动时幂等自动创建
    TICKET_ANALYST_AGENT_ID: int = 0
    # 告警综合分析智能体（output_mode=alert_comprehensive）；
    # 0 = 按名称「告警综合分析智能体」兜底解析，启动时幂等自动创建
    ALERT_ANALYST_AGENT_ID: int = 0
    # 告警入库后自动触发综合分析（替代旧「全部告警自动研判（仅分析）」）
    ALERT_COMPREHENSIVE_AUTO_ENABLED: bool = True
    # 自动分析的告警时效：超过该分钟数的历史告警不再自动分析
    ALERT_ANALYSIS_MAX_ALERT_AGE_MINUTES: int = 30
    # 同一告警 running 状态去重窗口：窗口内重复投递直接跳过
    ALERT_ANALYSIS_DEDUP_MINUTES: int = 10
    # GPT 分析前等待关联日志获取的最长阈值（秒）：日志返回立即分析，
    # 超时后无论日志是否获取完整都自动开始分析；默认覆盖一轮周期拉取（2 分钟）
    ALERT_ANALYSIS_LOG_WAIT_SECONDS: int = 120
    # 告警默认自动合并：同攻击手法 + 同目标（忽略源 IP / 源端口）合并为一条，
    # 规则未显式配置 alert_aggregation 时生效；关闭后仅使用规则级配置
    ALERT_AUTO_MERGE_ENABLED: bool = True
    ALERT_AUTO_MERGE_WINDOW_MINUTES: int = 30

    # ===== 跨系统文件接收服务 =====
    # 存储根目录：相对路径按 backend 目录解析；生产容器内即 /app/uploads/file_receive
    FILE_RECEIVE_ROOT: str = "uploads/file_receive"
    FILE_RECEIVE_MAX_FILE_MB: int = 200
    FILE_RECEIVE_CHUNK_SIZE_MB: int = 4
    FILE_RECEIVE_MAX_PARTS: int = 200
    FILE_RECEIVE_SESSION_TTL_MINUTES: int = 120
    FILE_RECEIVE_QPS_DEFAULT: int = 20
    FILE_RECEIVE_BURST_DEFAULT: int = 40
    FILE_RECEIVE_MAX_SESSIONS_PER_SOURCE: int = 8
    FILE_RECEIVE_GLOBAL_UPLOAD_CONCURRENCY: int = 64
    FILE_RECEIVE_MERGE_CONCURRENCY: int = 2
    FILE_RECEIVE_DISK_WARN_PCT: int = 85
    FILE_RECEIVE_DISK_REJECT_PCT: int = 92
    FILE_RECEIVE_RETENTION_DAYS: int = 90
    FILE_RECEIVE_TEMP_RETENTION_HOURS: int = 24
    FILE_RECEIVE_SCAN_ENABLED: bool = False
    CLAMAV_HOST: str = "127.0.0.1"
    CLAMAV_PORT: int = 3310

    # ===== XDR 开放性 OpenAPI（联动码签名调用）=====
    # XDR 平台地址，建议带协议（https://host[:port]）；不带协议时默认 https
    XDR_OPENAPI_HOST: str = ""
    # 联动码（等同访问凭证），仅允许通过部署环境变量注入，禁止入库/入提示词/入日志
    XDR_OPENAPI_AUTH_CODE: str = ""
    # 单次请求超时（秒）；须小于 Hermes 工具总超时 30s
    XDR_OPENAPI_TIMEOUT: float = 20.0
    # 默认校验 TLS 证书；自签证书环境需显式设为 false
    XDR_OPENAPI_VERIFY_SSL: bool = True
    # 是否允许非查询类方法（PUT/PATCH/DELETE），默认禁止
    XDR_OPENAPI_ALLOW_WRITE: bool = False
    # 测绘设备代理（可选）：SOAR 服务器无法直连内网测绘平台时配置，
    # 例如 http://172.19.0.1:8999；为空表示直连。仅作用于 Foeye3 测绘请求。
    FOEYE3_PROXY: str = ""
    # XDR 接口文档目录（search_xdr_api_docs / query_xdr_api_doc 工具读取）
    XDR_DOCS_DIR: str = str(BASE_DIR / "app" / "data" / "xdr_skill_reference")

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


# 全局配置单例
settings: Settings = Settings()
