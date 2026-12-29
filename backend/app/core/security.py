"""安全模块：密码哈希、JWT 签发/校验、API Key 生成、轻量数据库迁移。

设计要点：
- 密码使用 passlib + bcrypt 哈希，永不存明文。
- JWT 使用 PyJWT（HS256），承载 user_id / username / role。
- Webhook secret 使用 secrets.token_hex 生成 32 字节十六进制串。
- 轻量迁移：由于未引入 Alembic（P1-5 待办），此处提供 ``ensure_columns``
  在启动时检查并 ALTER ADD 缺失列，保证新增字段在老库上可用。
- 工作流环境变量使用 XOR + base64 轻量对称加密（基于 JWT_SECRET 派生 key），
  避免明文落库；读取需经授权接口解密。
"""
import base64
import hashlib
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlsplit

import jwt
from passlib.context import CryptContext
from sqlalchemy import inspect, text

from app.config import settings

logger = logging.getLogger(__name__)

# passlib 上下文：bcrypt 哈希（自动处理 salt 与版本）
_pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


# ============ 密码哈希 ============

def hash_password(plain: str) -> str:
    """对明文密码做 bcrypt 哈希。"""
    return _pwd_context.hash(plain)


def verify_password(plain: str, hashed: str) -> bool:
    """校验明文密码与哈希是否匹配。"""
    try:
        return _pwd_context.verify(plain, hashed)
    except Exception as exc:  # noqa: BLE001
        logger.warning("密码校验异常: %s", exc)
        return False


# ============ JWT ============

def create_access_token(
    user_id: int,
    username: str,
    role: str,
    session_id: Optional[str] = None,
    expires_minutes: Optional[int] = None,
) -> tuple[str, str, str]:
    """签发 JWT 访问令牌。

    payload 包含 ``sub``（user_id）、``username``、``role``、``jti``（唯一标识）、
    ``sid``（会话 ID）、``exp``、``iat``。

    会话管理设计：
    - ``jti`` 每次签发都不同，用于精确标识和吊销单个 token（登出/刷新时拉黑）。
    - ``sid`` 在同一会话刷新时保持不变，用于会话连续性追踪与「登录设备管理」。
    - 登录时 sid 默认 = jti（新会话）；刷新时传入旧 sid 保持会话连续性。

    Args:
        user_id: 用户 ID。
        username: 用户名。
        role: 角色名。
        session_id: 会话 ID（刷新时传入旧 sid；登录时不传则自动生成）。
        expires_minutes: 有效期（分钟），默认用 ``settings.JWT_EXPIRE_MINUTES``。

    Returns:
        ``(token, jti, sid)`` 三元组：JWT 字符串、唯一标识、会话 ID。
    """
    now = datetime.now(timezone.utc)
    jti = secrets.token_urlsafe(16)
    sid = session_id or jti
    exp_minutes = expires_minutes if expires_minutes is not None else settings.JWT_EXPIRE_MINUTES
    payload = {
        "sub": str(user_id),
        "username": username,
        "role": role,
        "jti": jti,
        "sid": sid,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=exp_minutes)).timestamp()),
    }
    token = jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)
    logger.info("签发 JWT: user_id=%s, username=%s, role=%s, jti=%s", user_id, username, role, jti)
    return token, jti, sid


def decode_access_token(token: str) -> Optional[dict]:
    """解码并校验 JWT，返回 payload；失败返回 None。"""
    try:
        payload = jwt.decode(
            token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM]
        )
        return payload
    except jwt.ExpiredSignatureError:
        logger.warning("JWT 已过期")
        return None
    except jwt.InvalidTokenError as exc:
        logger.warning("JWT 无效: %s", exc)
        return None


def create_otp_pending_token(user_id: int, username: str) -> str:
    """签发 OTP 待验证临时 token（5 分钟有效）。

    密码验证通过后、用户启用了 OTP 时签发此 token。
    前端携带此 token + OTP 动态码调用 ``/auth/login/otp`` 完成第二步验证。
    此 token **不能**用于 API 鉴权（payload 中 type="otp_pending"），
    ``get_current_user`` 会拒绝此类 token。
    """
    now = datetime.now(timezone.utc)
    jti = secrets.token_urlsafe(16)
    payload = {
        "sub": str(user_id),
        "username": username,
        "type": "otp_pending",
        "jti": jti,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=5)).timestamp()),
    }
    token = jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)
    logger.info("签发 OTP 待验证 token: user_id=%s, username=%s", user_id, username)
    return token


def verify_otp_pending_token(token: str) -> Optional[dict]:
    """验证 OTP 待验证 token，返回 payload；失败返回 None。"""
    payload = decode_access_token(token)
    if not payload:
        return None
    if payload.get("type") != "otp_pending":
        return None
    return payload


def get_token_ttl_seconds(payload: dict) -> int:
    """从 JWT payload 计算剩余有效期（秒），用于黑名单 TTL。

    若 token 已过期或解析失败返回 0。
    """
    exp = payload.get("exp")
    if not exp:
        return 0
    try:
        remaining = int(exp) - int(datetime.now(timezone.utc).timestamp())
        return max(0, remaining)
    except (TypeError, ValueError):
        return 0


# ============ API Key / Webhook Secret ============

def generate_webhook_secret() -> str:
    """生成 32 字节十六进制 webhook 密钥（64 字符）。"""
    return secrets.token_hex(32)


def generate_api_key() -> str:
    """生成带前缀的 API Key（用于未来 per-user API Key 场景）。"""
    return f"soar_{secrets.token_urlsafe(32)}"


# ============ 工作流环境变量对称加密 ============

# 加密前缀，用于识别密文与历史明文兼容
_ENV_ENC_PREFIX = "enc:"


def _derive_env_key() -> bytes:
    """从 JWT_SECRET 派生 32 字节对称密钥（用于环境变量加解密）。

    使用 SHA-256 派生，与 JWT 签名密钥同源但用途隔离。
    """
    return hashlib.sha256(("env:" + settings.JWT_SECRET).encode("utf-8")).digest()


def encrypt_env_value(plaintext: Optional[str]) -> str:
    """加密单个环境变量值（XOR + base64）。

    None 或空字符串原样返回（不加密）。
    已加密的值（``enc:`` 前缀）不会重复加密。
    """
    if not plaintext:
        return ""
    if isinstance(plaintext, str) and plaintext.startswith(_ENV_ENC_PREFIX):
        return plaintext
    key = _derive_env_key()
    data = plaintext.encode("utf-8")
    encrypted = bytes(b ^ key[i % len(key)] for i, b in enumerate(data))
    return _ENV_ENC_PREFIX + base64.b64encode(encrypted).decode("ascii")


def decrypt_env_value(ciphertext: Optional[str]) -> str:
    """解密单个环境变量值。

    非密文（无 ``enc:`` 前缀，兼容历史明文）原样返回。
    解密失败返回空字符串，避免泄露异常信息。
    """
    if not ciphertext:
        return ""
    if not isinstance(ciphertext, str) or not ciphertext.startswith(_ENV_ENC_PREFIX):
        # 兼容历史明文
        return ciphertext
    try:
        key = _derive_env_key()
        encrypted = base64.b64decode(ciphertext[len(_ENV_ENC_PREFIX):])
        decrypted = bytes(b ^ key[i % len(key)] for i, b in enumerate(encrypted))
        return decrypted.decode("utf-8")
    except Exception as exc:  # noqa: BLE001
        logger.warning("环境变量解密失败: %s", exc)
        return ""


# ============ 设备凭据加解密 ============
def _derive_device_key() -> bytes:
    """从 JWT_SECRET 派生设备凭据专用 32 字节对称密钥。

    前缀 ``device-secret:`` 与 ``env:`` 相隔离，凭证用途密钥与其它用途分离。
    """
    return hashlib.sha256(("device-secret:" + settings.JWT_SECRET).encode("utf-8")).digest()


_FERNET_PREFIX = "fernet:"


def _device_fernet():
    from cryptography.fernet import Fernet
    return Fernet(base64.urlsafe_b64encode(_derive_device_key()))


def _xor_device_bytes(data: bytes) -> bytes:
    key = _derive_device_key()
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(data))


def encrypt_device_secret(plaintext: Optional[str]) -> str:
    """加密设备凭据（api_key/password/username）。

    - ``None`` 或空原样返回；
    - 已是 ``fernet:`` 或历史 ``enc:`` 密文时不重复加密；
    - 新写入使用 Fernet，密文前缀 ``fernet:``。
    """
    if not plaintext:
        return ""
    if isinstance(plaintext, str) and (
        plaintext.startswith(_FERNET_PREFIX) or plaintext.startswith(_ENV_ENC_PREFIX)
    ):
        return plaintext
    token = _device_fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")
    return _FERNET_PREFIX + token


def decrypt_device_secret(ciphertext: Optional[str]) -> str:
    """解密设备凭据。

    - ``fernet:`` 走 Fernet；
    - ``enc:`` 仍按历史 XOR 解密，已入库口令不用迁移也能用；
    - 无前缀视为历史明文原样返回；
    - 解密失败返回空字符串。
    """
    if not ciphertext or not isinstance(ciphertext, str):
        return ""
    if ciphertext.startswith(_FERNET_PREFIX):
        try:
            raw = ciphertext[len(_FERNET_PREFIX):].encode("ascii")
            return _device_fernet().decrypt(raw).decode("utf-8")
        except Exception as exc:  # noqa: BLE001
            logger.warning("设备凭据解密失败: %s", exc)
            return ""
    if not ciphertext.startswith(_ENV_ENC_PREFIX):
        return ciphertext
    try:
        encrypted = base64.b64decode(ciphertext[len(_ENV_ENC_PREFIX):])
        return _xor_device_bytes(encrypted).decode("utf-8")
    except Exception as exc:  # noqa: BLE001
        logger.warning("设备凭据解密失败: %s", exc)
        return ""


# ============ 出站 URL 安全校验（SSRF 防护基线） ============

# 云厂商元数据服务地址：绝不应作为服务端出站请求目标
_METADATA_HOSTS = {
    "169.254.169.254",           # AWS / GCE / OpenStack 元数据
    "100.100.100.200",           # 阿里云元数据
    "metadata.google.internal",  # GCE 元数据（域名形式）
    "metadata.goog",
}


def validate_outbound_url(url: str, *, field: str = "URL") -> str:
    """校验服务端出站请求目标 URL（SSRF 防护基线）。

    规则（不禁止内网地址——设备管理业务天然需要访问内网设备）：
    - 协议仅允许 http / https（阻断 file:// gopher:// ftp:// 等）；
    - 主机不得为云元数据地址（防云凭证窃取）。

    Args:
        url: 待校验的 URL。
        field: 字段名（用于错误提示，如 "设备 api_url"）。

    Returns:
        校验通过时返回 None（占位，便于调用方 ``if validate_outbound_url(...):`` 判断）。

    Raises:
        ValueError: URL 不合法时抛出，消息可直接用于 4xx 响应。
    """
    if not url or not url.strip():
        raise ValueError(f"{field} 不能为空")
    parsed = urlsplit(url.strip())
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"{field} 协议非法（仅允许 http/https）: {url[:80]}")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError(f"{field} 缺少主机地址: {url[:80]}")
    if host in _METADATA_HOSTS:
        raise ValueError(f"{field} 指向云元数据地址，已被安全策略拦截")
    return None


# ============ 轻量数据库迁移 ============

def _index_definition_outdated(engine, index_name: str, expect: str) -> bool:
    """索引已存在但定义里不含 ``expect``（生效条件是旧口径）时返回 True。"""
    try:
        with engine.connect() as conn:
            row = conn.execute(text(
                "SELECT indexdef FROM pg_indexes WHERE indexname = :name"
            ), {"name": index_name}).first()
    except Exception:  # noqa: BLE001
        return False
    return row is not None and expect not in " ".join(str(row[0]).split())


def ensure_columns(engine, table_name: str, columns: dict[str, str]) -> None:
    """检查并补齐缺失列（轻量迁移，避免引入 Alembic）。

    Args:
        engine: SQLAlchemy 引擎。
        table_name: 表名。
        columns: ``{列名: "SQL 类型定义"}``，如 ``{"enabled": "BOOLEAN NOT NULL DEFAULT TRUE"}``。
            仅当列不存在时执行 ``ALTER TABLE ... ADD COLUMN ...``。
    """
    insp = inspect(engine)
    if not insp.has_table(table_name):
        # 表不存在（create_all 会创建），跳过
        return
    existing = {col["name"] for col in insp.get_columns(table_name)}
    with engine.begin() as conn:
        for col_name, col_def in columns.items():
            if col_name in existing:
                continue
            stmt = f'ALTER TABLE "{table_name}" ADD COLUMN "{col_name}" {col_def}'
            logger.info("轻量迁移: %s", stmt)
            conn.execute(text(stmt))
    logger.info("轻量迁移完成: table=%s, checked=%d", table_name, len(columns))


def _ensure_govcloud_search_indexes(engine) -> None:
    # 增量同步内容指纹列（新表由 create_all 创建，老库在此补齐）
    for table in (
        "qingteng_hosts",
        "qingteng_components",
        "qingteng_asset_items",
        "tianqing_endpoints",
        "tianqing_software",
        "jiaotu_hosts",
        "jiaotu_asset_items",
    ):
        ensure_columns(engine, table, {"row_hash": "VARCHAR(40)"})

    # tianqing_endpoints 表新增上报 IPv6 列（ODP meta.report_ipv6，存量行回填空串）
    ensure_columns(
        engine,
        "tianqing_endpoints",
        {"report_ipv6": "VARCHAR(64) NOT NULL DEFAULT ''"},
    )

    btree_indexes = (
        ("ix_gch_ip", "govcloud_cloud_hosts", "ip_address"),
        ("ix_gch_fip", "govcloud_cloud_hosts", "floatip_address"),
        ("ix_gch_inst", "govcloud_cloud_hosts", "instance_id"),
        ("ix_gch_cmdb", "govcloud_cloud_hosts", "cmdb_id"),
        ("ix_gbm_ip", "govcloud_bare_metals", "ip_address"),
        ("ix_gbm_fip", "govcloud_bare_metals", "floatip_address"),
        ("ix_gbm_inst", "govcloud_bare_metals", "instance_id"),
        ("ix_gbm_cmdb", "govcloud_bare_metals", "cmdb_id"),
        ("ix_gnet_ip", "govcloud_networks", "ip_address"),
        ("ix_gnet_cidr", "govcloud_networks", "cidr"),
        ("ix_gnet_inst", "govcloud_networks", "instance_id"),
        ("ix_gnet_cmdb", "govcloud_networks", "cmdb_id"),
        ("ix_geip_ip", "govcloud_elastic_ips", "ip_address"),
        ("ix_geip_fip", "govcloud_elastic_ips", "floatip_address"),
        ("ix_geip_inst", "govcloud_elastic_ips", "instance_id"),
        ("ix_geip_cmdb", "govcloud_elastic_ips", "cmdb_id"),
    )
    trgm_indexes = (
        ("ix_gch_name_trgm", "govcloud_cloud_hosts", "instance_name"),
        ("ix_gch_iname_trgm", "govcloud_cloud_hosts", "inst_name"),
        ("ix_gch_udept_trgm", "govcloud_cloud_hosts", "user_department"),
        ("ix_gch_adept_trgm", "govcloud_cloud_hosts", "applicant_department"),
        ("ix_gbm_name_trgm", "govcloud_bare_metals", "instance_name"),
        ("ix_gbm_iname_trgm", "govcloud_bare_metals", "inst_name"),
        ("ix_gbm_udept_trgm", "govcloud_bare_metals", "user_department"),
        ("ix_gbm_adept_trgm", "govcloud_bare_metals", "applicant_department"),
        ("ix_gnet_name_trgm", "govcloud_networks", "instance_name"),
        ("ix_gnet_iname_trgm", "govcloud_networks", "inst_name"),
        ("ix_gnet_label_trgm", "govcloud_networks", "name"),
        ("ix_gnet_udept_trgm", "govcloud_networks", "user_department"),
        ("ix_gnet_adept_trgm", "govcloud_networks", "applicant_department"),
        ("ix_geip_name_trgm", "govcloud_elastic_ips", "instance_name"),
        ("ix_geip_iname_trgm", "govcloud_elastic_ips", "inst_name"),
        ("ix_geip_udept_trgm", "govcloud_elastic_ips", "user_department"),
        ("ix_geip_adept_trgm", "govcloud_elastic_ips", "applicant_department"),
    )
    extra_ip_indexes = (
        ("ix_gch_extra_ip", "govcloud_cloud_hosts"),
        ("ix_gbm_extra_ip", "govcloud_bare_metals"),
        ("ix_gnet_extra_ip", "govcloud_networks"),
        ("ix_geip_extra_ip", "govcloud_elastic_ips"),
    )
    extra_name_indexes = (
        ("ix_gch_extra_name_trgm", "govcloud_cloud_hosts"),
        ("ix_gbm_extra_name_trgm", "govcloud_bare_metals"),
        ("ix_gnet_extra_name_trgm", "govcloud_networks"),
        ("ix_geip_extra_name_trgm", "govcloud_elastic_ips"),
    )
    insp = inspect(engine)

    def _ready(table: str, column: str) -> bool:
        if not insp.has_table(table):
            return False
        return column in {item["name"] for item in insp.get_columns(table)}

    for index_name, table, column in btree_indexes:
        if not _ready(table, column):
            continue
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    f"CREATE INDEX IF NOT EXISTS {index_name} ON {table} ({column})"
                ))
        except Exception as exc:  # noqa: BLE001
            logger.warning("资产发现索引 %s 创建失败: %s", index_name, exc)

    # API 资产表的大表复合索引（列表分页 + 全量清理）
    composite_indexes = (
        ("ix_tianqing_software_device_id", "tianqing_software", ("tianqing_device_id", "id")),
        (
            "ix_jiaotu_asset_items_device_module_id",
            "jiaotu_asset_items",
            ("jiaotu_device_id", "module", "id"),
        ),
    )
    for index_name, table, columns in composite_indexes:
        if not all(_ready(table, column) for column in columns):
            continue
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    f"CREATE INDEX IF NOT EXISTS {index_name} "
                    f"ON {table} ({', '.join(columns)})"
                ))
        except Exception as exc:  # noqa: BLE001
            logger.warning("资产发现复合索引 %s 创建失败: %s", index_name, exc)
    trgm_ok = False
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        trgm_ok = True
    except Exception as exc:  # noqa: BLE001
        try:
            with engine.connect() as conn:
                trgm_ok = conn.execute(
                    text("SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm'")
                ).first() is not None
        except Exception:  # noqa: BLE001
            trgm_ok = False
        if not trgm_ok:
            logger.warning("pg_trgm 不可用，资产发现名称搜索无法走索引: %s", exc)
    for index_name, table in extra_ip_indexes:
        if not _ready(table, "extra_excel"):
            continue
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    f"CREATE INDEX IF NOT EXISTS {index_name} "
                    f"ON {table} ((extra_excel->>'IP'))"
                ))
        except Exception as exc:  # noqa: BLE001
            logger.warning("资产发现扩展 IP 索引 %s 创建失败: %s", index_name, exc)
    if not trgm_ok:
        return
    for index_name, table, column in trgm_indexes:
        if not _ready(table, column):
            continue
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    f"CREATE INDEX IF NOT EXISTS {index_name} "
                    f"ON {table} USING gin ({column} gin_trgm_ops)"
                ))
        except Exception as exc:  # noqa: BLE001
            logger.warning("资产发现模糊索引 %s 创建失败: %s", index_name, exc)
    for index_name, table in extra_name_indexes:
        if not _ready(table, "extra_excel"):
            continue
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    f"CREATE INDEX IF NOT EXISTS {index_name} "
                    f"ON {table} USING gin ((extra_excel->>'实例名') gin_trgm_ops)"
                ))
                conn.execute(text(
                    f"CREATE INDEX IF NOT EXISTS {index_name}_ip "
                    f"ON {table} USING gin ((extra_excel->>'IP') gin_trgm_ops)"
                ))
        except Exception as exc:  # noqa: BLE001
            logger.warning("资产发现扩展字段模糊索引 %s 创建失败: %s", index_name, exc)


def _reset_govcloud_split_schema(engine) -> None:
    """资产发现分表迁移：去掉旧 JSON 单表；纠正列名；清空与空新表脱节的旧批次。"""
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS govcloud_assets"))
        insp2 = inspect(engine)
        rebuild = False
        if insp2.has_table("govcloud_cloud_hosts"):
            cols = {c["name"] for c in insp2.get_columns("govcloud_cloud_hosts")}
            if "cmdb_id" not in cols:
                rebuild = True
        if rebuild:
            for tbl in (
                "govcloud_cloud_hosts",
                "govcloud_bare_metals",
                "govcloud_networks",
                "govcloud_elastic_ips",
            ):
                conn.execute(text(f"DROP TABLE IF EXISTS {tbl}"))
            if insp2.has_table("govcloud_import_batches"):
                conn.execute(text("TRUNCATE TABLE govcloud_import_batches RESTART IDENTITY"))
            logger.info("轻量迁移: 已按 cmdb_id 重建政务云分表并清空旧导入批次")
            return
        if not insp2.has_table("govcloud_import_batches"):
            return
        live = 0
        if insp2.has_table("govcloud_cloud_hosts"):
            live = conn.execute(text("SELECT count(*) FROM govcloud_cloud_hosts")).scalar() or 0
        stale = conn.execute(text(
            "SELECT count(*) FROM govcloud_import_batches WHERE resource_type='cloud_host'"
        )).scalar() or 0
        if live == 0 and stale > 0:
            conn.execute(text("TRUNCATE TABLE govcloud_import_batches RESTART IDENTITY"))
            logger.info("轻量迁移: 新表为空，已清空旧导入批次避免误报未对齐")


def _backfill_agent_output_mode(engine) -> None:
    insp = inspect(engine)
    if not insp.has_table("agents"):
        return
    cols = {c["name"] for c in insp.get_columns("agents")}
    if "output_mode" not in cols:
        return
    with engine.begin() as conn:
        if engine.dialect.name != "postgresql":
            conn.execute(text("UPDATE agents SET output_mode = 'chat' WHERE output_mode IS NULL"))
            return
        conn.execute(text(
            """
            UPDATE agents
            SET output_mode = 'soc_decision'
            WHERE output_mode IS NULL
              AND (
                COALESCE(enabled_tools::text, '[]') NOT IN ('[]', 'null', '')
                OR COALESCE(enabled_kbs::text, '[]') NOT IN ('[]', 'null', '')
                OR COALESCE(enabled_asset_types::text, '[]') NOT IN ('[]', 'null', '')
                OR COALESCE(enabled_workflows::text, '[]') NOT IN ('[]', 'null', '')
              )
            """
        ))
        conn.execute(text(
            "UPDATE agents SET output_mode = 'chat' WHERE output_mode IS NULL"
        ))


def _ensure_asset_v7_migrations(engine) -> None:
    """资产模块 V7 轻量迁移（幂等，启动时调用）。

    对应《资产模块开发需求说明书 V7.0》§8.11 初始化与迁移步骤：

    - M-02 ``department_assets`` 扩展列（只 ADD COLUMN，既有数据保留）
    - M-07 索引与部分唯一索引
    - M-06 标签字典与来源同步状态种子
    - M-03 既有真资产回填（asset_code / lifecycle_status / inbound_mode）
    - M-04 信息系统种子（VDC 业务系统名称去重）
    - M-05 VDC 网段迁移到 ``network_segments``

    每一步独立 try/except：单步失败只告警，不阻断启动（与既有轻量迁移一致）。
    """
    # ---- M-02 department_assets 扩展列 ----
    ensure_columns(
        engine,
        "department_assets",
        {
            "asset_code": "VARCHAR(24)",
            "ip_external": "VARCHAR(256)",
            "ip_internal": "VARCHAR(256)",
            "mac": "VARCHAR(32)",
            # IPv6 只保存、只展示：不参与导入判重，不参与唯一键
            "ipv6": "VARCHAR(512) NOT NULL DEFAULT ''",
            "lifecycle_status": "VARCHAR(24) NOT NULL DEFAULT 'PENDING_INBOUND'",
            "review_status": "VARCHAR(16) NOT NULL DEFAULT 'PENDING'",
            "inbound_mode": "VARCHAR(16) NOT NULL DEFAULT 'MANUAL'",
            "inbound_at": "TIMESTAMP WITHOUT TIME ZONE",
            "outbound_at": "TIMESTAMP WITHOUT TIME ZONE",
            "system_id": "INTEGER",
            "subsystem_id": "INTEGER",
            "app_ops_org_id": "INTEGER",
            "app_ops_owner_phone": "VARCHAR(24)",
            "biz_owner": "VARCHAR(32)",
            "biz_owner_phone": "VARCHAR(24)",
            "net_sec_org_id": "INTEGER",
            "security_owner_phone": "VARCHAR(24)",
            "network_segment_id": "INTEGER",
            "ops_group": "VARCHAR(64)",
            "ops_org_id": "INTEGER",
            "ops_org_ext": "VARCHAR(128)",
            "ops_owner": "VARCHAR(32)",
            "ops_owner_phone": "VARCHAR(24)",
            "maintain_org_id": "INTEGER",
            "maintain_owner": "VARCHAR(32)",
            "middleware_ops_dept": "VARCHAR(128)",
            "db_ops_dept": "VARCHAR(128)",
            "system_ops_dept": "VARCHAR(128)",
            "middleware_ops_owner": "VARCHAR(64)",
            "db_ops_owner": "VARCHAR(64)",
            "system_ops_owner": "VARCHAR(64)",
            "terminal_group": "VARCHAR(128)",
            "terminal_user_phone": "VARCHAR(24)",
            "location": "VARCHAR(255)",
            "developer_name": "VARCHAR(128)",
            "developer_contact": "VARCHAR(32)",
            "developer_phone": "VARCHAR(24)",
            "device_vendor": "VARCHAR(64)",
            "device_model": "VARCHAR(64)",
            "serial_no": "VARCHAR(64)",
            "room_id": "INTEGER",
            "cabinet": "VARCHAR(32)",
            "u_position": "VARCHAR(32)",
            "asset_level": "VARCHAR(32)",
            "enable_date": "DATE",
            "database_name": "VARCHAR(128)",
            "os_name": "VARCHAR(128)",
            "app_name": "VARCHAR(64)",
            "web_app": "VARCHAR(64)",
            "domains": "TEXT[]",
            "frontend_url": "VARCHAR(256)",
            "backend_url": "VARCHAR(256)",
            "layer_business": "BOOLEAN",
            "layer_database": "BOOLEAN",
            "layer_system": "BOOLEAN",
            "layer_host": "BOOLEAN",
            "layer_network": "BOOLEAN",
            "layer_physical": "BOOLEAN",
            "layer_support": "BOOLEAN",
            "claim_id": "INTEGER",
            "batch_no": "VARCHAR(24)",
            "extra_fields": "JSONB DEFAULT '{}'::jsonb",
            "version": "INTEGER NOT NULL DEFAULT 1",
        },
    )

    # ---- 导入优化补充列：信息系统扩展字段、导入批次保存原文件与识别结果 ----
    ensure_columns(
        engine,
        "business_systems",
        {
            "system_status": "VARCHAR(16)",
            "deploy_location": "VARCHAR(64)",
            "mlps_name": "VARCHAR(128)",
            "mlps_evaluated": "VARCHAR(16)",
            "maintain_groups": "JSONB",
        },
    )
    ensure_columns(
        engine,
        "asset_import_batches",
        {
            "file_content": "BYTEA",
            "detection": "JSONB",
        },
    )

    # 清洗主机表、测绘表补 IPv6 列。总览补 MAC、认领匹配仍只用 IPv4，这列只存档。
    ensure_columns(
        engine,
        "std_asset_host",
        {"ipv6": "VARCHAR(512) NOT NULL DEFAULT ''"},
    )
    ensure_columns(
        engine,
        "std_asset_surface",
        {
            "ipv6": "VARCHAR(512) NOT NULL DEFAULT ''",
            "mac": "VARCHAR(64) NOT NULL DEFAULT ''",
        },
    )

    # ---- M-07 索引（含部分唯一索引）----
    index_statements = (
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_asset_code ON department_assets (asset_code)",
        "CREATE INDEX IF NOT EXISTS ix_asset_org_status "
        "ON department_assets (org_node_id, lifecycle_status, updated_at)",
        "CREATE INDEX IF NOT EXISTS ix_asset_lifecycle "
        "ON department_assets (lifecycle_status, review_status)",
        "CREATE INDEX IF NOT EXISTS ix_asset_system ON department_assets (system_id)",
        "CREATE INDEX IF NOT EXISTS ix_asset_inbound ON department_assets (inbound_at)",
        "CREATE INDEX IF NOT EXISTS ix_asset_outbound ON department_assets (outbound_at)",
        "CREATE INDEX IF NOT EXISTS ix_asset_batch ON department_assets (batch_no)",
        "CREATE INDEX IF NOT EXISTS ix_asset_layer_biz ON department_assets (layer_business)",
        "CREATE INDEX IF NOT EXISTS ix_asset_layer_db ON department_assets (layer_database)",
        # 清洗主机表按 IP+MAC 查询（判断已入库、按 IP 取 MAC 都走这个索引）
        "CREATE INDEX IF NOT EXISTS ix_std_host_ip_mac ON std_asset_host (ip, mac)",
        "CREATE INDEX IF NOT EXISTS ix_std_surface_ip_mac ON std_asset_surface (ip, mac)",
    )
    with engine.begin() as conn:
        for stmt in index_statements:
            try:
                conn.execute(text(stmt))
            except Exception as exc:  # noqa: BLE001
                logger.warning("资产 V7 索引创建失败（忽略）: %s", exc)

    # 部分唯一索引单独处理：历史数据冲突会导致建索引失败，
    # 按约定只输出冲突清单，不自动改值。
    # 唯一键 = 所属部门 + IP（不再按是否终端拆分）：
    #   MAC 有值：同一部门同一 IP 同一 MAC 唯一；MAC 为空：同一部门同一 IP 最多一条。
    # 部门为空按 0 比较，与应用层 find_ledger_conflict 同口径。
    with engine.begin() as conn:
        # 认领标记：一条台账记录允许对应多条来源记录（不同来源报到同一个匹配身份都算已入库）
        conn.execute(text("DROP INDEX IF EXISTS ux_asset_ip_active"))
        conn.execute(text("DROP INDEX IF EXISTS ux_mark_ledger"))
    active = "lifecycle_status <> 'OUT_OF_USE'"
    org_key_marker = "COALESCE(org_node_id, 0)"
    partial_unique = (
        (
            "ux_asset_org_ip_mac",
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_asset_org_ip_mac "
            "ON department_assets (COALESCE(org_node_id, 0), ip, mac) "
            f"WHERE {active} AND mac IS NOT NULL AND btrim(mac) <> ''",
            "SELECT COALESCE(org_node_id, 0), ip, mac, COUNT(*) FROM department_assets "
            f"WHERE {active} AND ip IS NOT NULL AND mac IS NOT NULL AND btrim(mac) <> '' "
            "GROUP BY 1, 2, 3 HAVING COUNT(*) > 1 LIMIT 20",
            org_key_marker,
        ),
        (
            "ux_asset_org_ip_nomac",
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_asset_org_ip_nomac "
            "ON department_assets (COALESCE(org_node_id, 0), ip) "
            f"WHERE {active} AND (mac IS NULL OR btrim(mac) = '')",
            "SELECT COALESCE(org_node_id, 0), ip, COUNT(*) FROM department_assets "
            f"WHERE {active} AND ip IS NOT NULL AND (mac IS NULL OR btrim(mac) = '') "
            "GROUP BY 1, 2 HAVING COUNT(*) > 1 LIMIT 20",
            org_key_marker,
        ),
        (
            "ux_asset_serial",
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_asset_serial "
            "ON department_assets (serial_no) WHERE serial_no IS NOT NULL",
            "SELECT serial_no FROM department_assets WHERE serial_no IS NOT NULL "
            "GROUP BY serial_no HAVING COUNT(*) > 1 LIMIT 20",
            None,
        ),
    )
    for name, ddl, conflict_sql, expect in partial_unique:
        try:
            # 索引已存在但生效条件是旧口径时（IF NOT EXISTS 不会更新定义），删掉重建
            if expect and _index_definition_outdated(engine, name, expect):
                with engine.begin() as conn:
                    conn.execute(text(f"DROP INDEX {name}"))
                logger.info("轻量迁移: 索引 %s 的生效条件已更新，重建", name)
            with engine.begin() as conn:
                conn.execute(text(ddl))
        except Exception as exc:  # noqa: BLE001
            logger.warning("资产 V7 唯一索引 %s 创建失败（历史数据冲突）: %s", name, exc)
            try:
                with engine.connect() as conn:
                    rows = conn.execute(text(conflict_sql)).fetchall()
                if rows:
                    logger.warning("资产 V7 迁移冲突清单 %s（前 20 条）: %s", name, rows)
            except Exception:  # noqa: BLE001
                pass

    # 旧的三套「按 IP / 终端 IP+MAC / 终端 IP 无 MAC」唯一索引：新索引建好后再删除，
    # 避免新索引因历史数据冲突建不出来时，库里连唯一约束都没有。
    with engine.begin() as conn:
        for stale in ("ux_asset_ip_nonterminal", "ux_asset_terminal_ip_mac", "ux_asset_terminal_ip_nomac"):
            conn.execute(text(f"DROP INDEX IF EXISTS {stale}"))

    # ---- 总览 IPv6 一次性回填 ----
    # 按台账 IPv4 到清洗主机表、测绘 IP 行取 IPv6 写入台账。回填后以台账字段为准，
    # 页面不再现查清洗表。用 system_configs 的标记保证只回填一次。
    try:
        with engine.begin() as conn:
            row = conn.execute(text(
                "SELECT value FROM system_configs WHERE key = 'asset_ledger_ipv6_backfilled'"
            )).first()
            if not row:
                from sqlalchemy.orm import Session

                from app.core.asset_ipv6_display import ledger_ipv6_map
                from app.models.department_asset import DepartmentAsset

                session = Session(bind=conn)
                try:
                    assets = (
                        session.query(DepartmentAsset)
                        .filter(
                            DepartmentAsset.ip.isnot(None),
                            DepartmentAsset.ip != "",
                            DepartmentAsset.ipv6 == "",
                        )
                        .all()
                    )
                    ipv6s = ledger_ipv6_map(session, assets)
                    filled = 0
                    for asset in assets:
                        value = ipv6s.get(int(asset.id)) or ""
                        if value:
                            conn.execute(
                                text("UPDATE department_assets SET ipv6 = :ipv6 WHERE id = :id"),
                                {"ipv6": value, "id": asset.id},
                            )
                            filled += 1
                    conn.execute(text(
                        "INSERT INTO system_configs (key, value, description) "
                        "VALUES ('asset_ledger_ipv6_backfilled', '1', "
                        "'资产总览 IPv6 一次性回填标记：按台账 IPv4 从清洗表取 IPv6 写入台账')"
                    ))
                    logger.info("轻量迁移: 总览 IPv6 回填 %d / %d 条 (一次性)", filled, len(assets))
                finally:
                    session.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("总览 IPv6 回填失败: %s", exc)

    # ---- M-03 既有真资产回填 ----
    try:
        with engine.begin() as conn:
            # 仅回填 V7 之前的遗留行（缺资产编号或缺生命周期状态）。
            # 不得以 inbound_at IS NULL / review_status 为命中条件：运行中的待入库
            # 资产 inbound_at 本就为空，若命中会被提前改写审核状态并写入入库时间。
            result = conn.execute(text(
                """
                UPDATE department_assets
                   SET asset_code = COALESCE(
                           asset_code,
                           'ZA-' || to_char(COALESCE(created_at, now()), 'YYYY') || '-'
                           || lpad(id::text, 6, '0')
                       ),
                       lifecycle_status = COALESCE(lifecycle_status, 'IN_USE'),
                       review_status = CASE
                           WHEN lifecycle_status IS NULL THEN 'APPROVED'
                           ELSE review_status
                       END,
                       inbound_mode = COALESCE(inbound_mode, 'MANUAL'),
                       inbound_at = CASE
                           WHEN lifecycle_status IS NULL
                               THEN COALESCE(inbound_at, created_at, now())
                           ELSE inbound_at
                       END,
                       layer_business = COALESCE(layer_business, false)
                 WHERE asset_code IS NULL
                    OR lifecycle_status IS NULL
                """
            ))
            if result.rowcount:
                logger.info("轻量迁移: 真资产回填 %d 条", result.rowcount)
            # 历史 15 条按 V7 §8.11 M-03 默认视为在用：迁移生成、无入库单、
            # 仍为待入库的数据修正为已入库（幂等，不影响用户真实提交的待入库单）
            fixed = conn.execute(text(
                """
                UPDATE department_assets a
                   SET lifecycle_status = 'IN_USE',
                       review_status = 'APPROVED',
                       inbound_at = COALESCE(a.inbound_at, a.created_at, now())
                 WHERE a.asset_code IS NOT NULL
                   AND a.lifecycle_status = 'PENDING_INBOUND'
                   AND a.review_status IN ('PENDING', 'APPROVED')
                   AND NOT EXISTS (
                       SELECT 1 FROM asset_lifecycle_orders o WHERE o.asset_id = a.id
                   )
                """
            ))
            if fixed.rowcount:
                logger.info("轻量迁移: 历史真资产置为已入库 %d 条", fixed.rowcount)
    except Exception as exc:  # noqa: BLE001
        logger.warning("真资产回填失败（忽略）: %s", exc)

    # ---- M-06 标签字典种子（风险 3 + 子类 8）----
    try:
        with engine.begin() as conn:
            conn.execute(text(
                """
                INSERT INTO asset_tag_dict
                    (dimension_code, tag_code, tag_name, applicable_category,
                     sort_no, is_system, status, created_at, updated_at)
                VALUES
                    ('RISK', 'RISK_HIGH',   '高', NULL, 1, true, 'ACTIVE', now(), now()),
                    ('RISK', 'RISK_MEDIUM', '中', NULL, 2, true, 'ACTIVE', now(), now()),
                    ('RISK', 'RISK_LOW',    '低', NULL, 3, true, 'ACTIVE', now(), now()),
                    ('ASSET_SUBTYPE', 'TERM_DESKTOP', '台式机', 'TERMINAL', 11, true, 'ACTIVE', now(), now()),
                    ('ASSET_SUBTYPE', 'TERM_LAPTOP',  '笔记本', 'TERMINAL', 12, true, 'ACTIVE', now(), now()),
                    ('ASSET_SUBTYPE', 'TERM_AIO',     '一体机', 'TERMINAL', 13, true, 'ACTIVE', now(), now()),
                    ('ASSET_SUBTYPE', 'TERM_BOX',     '终端盒子', 'TERMINAL', 14, true, 'ACTIVE', now(), now()),
                    ('ASSET_SUBTYPE', 'IOT_CAMERA',   '摄像头', 'IOT', 21, true, 'ACTIVE', now(), now()),
                    ('ASSET_SUBTYPE', 'IOT_ACCESS',   '门禁', 'IOT', 22, true, 'ACTIVE', now(), now()),
                    ('ASSET_SUBTYPE', 'IOT_SENSOR',   '传感器', 'IOT', 23, true, 'ACTIVE', now(), now()),
                    ('ASSET_SUBTYPE', 'IOT_ICS',      '工控终端', 'IOT', 24, true, 'ACTIVE', now(), now())
                ON CONFLICT DO NOTHING
                """
            ))
    except Exception as exc:  # noqa: BLE001
        logger.warning("标签字典种子失败（忽略）: %s", exc)

    # 分类改由 asset_categories 维护。旧的风险/子类标签不再作为分类使用。
    try:
        with engine.begin() as conn:
            conn.execute(text(
                """
                UPDATE asset_tag_dict
                SET status = 'DISABLED', updated_at = now()
                WHERE dimension_code IN ('RISK', 'ASSET_SUBTYPE') AND status = 'ACTIVE'
                """
            ))
    except Exception as exc:  # noqa: BLE001
        logger.warning("旧标签停用失败（忽略）: %s", exc)

    # ---- M-06 来源同步状态种子（按 2026-12-15 实测初始化）----
    try:
        with engine.begin() as conn:
            conn.execute(text(
                """
                INSERT INTO asset_source_sync_state
                    (source_code, source_name, last_status, affected_entity, message, updated_at)
                VALUES
                    ('QT', '青藤万相',   'PARTIAL', 'qingteng_components', '组件同步部分成功', now()),
                    ('JT', '椒图云锁',   'FAILED',  'jiaotu_asset_items',  '资产明细最近一次同步失败', now()),
                    ('TQ', '奇安信天擎', 'PARTIAL', 'tianqing_software',   '软件同步部分成功', now()),
                    ('GC', '综合运管平台', 'SUCCESS', NULL, NULL, now()),
                    ('FY', '内网资产测绘', 'SUCCESS', NULL, NULL, now()),
                    ('TY', '天眼',       'UNKNOWN', NULL, '本期未启用', now())
                ON CONFLICT (source_code) DO NOTHING
                """
            ))
    except Exception as exc:  # noqa: BLE001
        logger.warning("来源同步状态种子失败（忽略）: %s", exc)

    # ---- M-04 信息系统种子（VDC 业务系统名称去重）----
    try:
        with engine.begin() as conn:
            result = conn.execute(text(
                """
                INSERT INTO business_systems
                    (system_name, source_type, status, is_critical_infra,
                     version, created_at, updated_at)
                SELECT DISTINCT ON (btrim(extra_fields->>'business_system'))
                       btrim(extra_fields->>'business_system'),
                       'VDC_SEED', 'ACTIVE', false, 1, now(), now()
                  FROM assets
                 WHERE type_code = 'vdc'
                   AND extra_fields->>'business_system' IS NOT NULL
                   AND btrim(extra_fields->>'business_system') <> ''
                ON CONFLICT DO NOTHING
                """
            ))
            if result.rowcount:
                logger.info("轻量迁移: 信息系统种子导入 %d 条（VDC 名称）", result.rowcount)
    except Exception as exc:  # noqa: BLE001
        logger.warning("信息系统种子导入失败（忽略）: %s", exc)

    # ---- M-05 VDC 网段迁移到 network_segments ----
    try:
        with engine.begin() as conn:
            result = conn.execute(text(
                """
                INSERT INTO network_segments
                    (segment_name, segment_type, cidr, source, legacy_asset_id,
                     status, cross_conflict, created_at, updated_at, version)
                SELECT DISTINCT ON (identifier)
                       'VDC-' || identifier,
                       'VDC_SAFETY',
                       identifier,
                       'VDC_MIGRATION',
                       id,
                       'ACTIVE',
                       false,
                       now(), now(), 1
                  FROM assets
                 WHERE type_code = 'vdc'
                   AND identifier ~ '^[0-9]{1,3}(\\.[0-9]{1,3}){3}/[0-9]{1,2}$'
                ON CONFLICT DO NOTHING
                """
            ))
            migrated = result.rowcount
            if migrated:
                logger.info("轻量迁移: VDC 网段迁移 %d 条", migrated)
            # 网段 ↔ 信息系统关联（按资产 extra_fields.business_system 匹配）
            conn.execute(text(
                """
                INSERT INTO network_segment_systems (segment_id, system_id, created_at)
                SELECT ns.id, bs.id, now()
                  FROM network_segments ns
                  JOIN assets a ON a.id = ns.legacy_asset_id
                  JOIN business_systems bs
                    ON btrim(bs.system_name) = btrim(a.extra_fields->>'business_system')
                 WHERE ns.segment_type = 'VDC_SAFETY'
                   AND a.extra_fields->>'business_system' IS NOT NULL
                ON CONFLICT DO NOTHING
                """
            ))
    except Exception as exc:  # noqa: BLE001
        logger.warning("VDC 网段迁移失败（忽略）: %s", exc)

    # ---- VDC 网段对组织架构 ----
    # 用 VDC 原始行的三级 / 二级单位名称和组织节点名称精确对，对上的网段写入 org_node_id。
    # 只补还没有部门的网段，已有绑定不覆盖，每次启动都可以执行。
    try:
        with engine.begin() as conn:
            from sqlalchemy.orm import Session

            from app.core.vdc_segment_dept import bind_vdc_segments_to_org

            session = Session(bind=conn)
            try:
                stats = bind_vdc_segments_to_org(session)
            finally:
                session.close()
        if stats["bound"]:
            logger.info("轻量迁移: VDC 网段绑定部门 %s", stats)
    except Exception as exc:  # noqa: BLE001
        logger.warning("VDC 网段绑定部门失败（忽略）: %s", exc)

    # ---- 待认领池和总览的比较结果：认领标记表补列，启动时按批回写一次 ----
    ensure_columns(
        engine,
        "asset_discovery_marks",
        {
            "match_kind": "VARCHAR(16)",
            "match_org_node_id": "INTEGER",
        },
    )
    try:
        with engine.begin() as conn:
            from sqlalchemy.orm import Session

            from app.core.asset_pool_status import sync_pool_inbound_status

            session = Session(bind=conn)
            try:
                stats = sync_pool_inbound_status(session)
            finally:
                session.close()
        logger.info("轻量迁移: 待认领池比较结果回写 %s", stats)
    except Exception as exc:  # noqa: BLE001
        logger.warning("待认领池比较结果回写失败（忽略）: %s", exc)


def run_lightweight_migrations(engine) -> None:
    """运行所有轻量迁移（启动时调用）。

    当前覆盖：
    - alert_events 表新增 rule_id / log_type 列（解析引擎输出的规则元数据）。
    - workflows 表新增 webhook_secret / enabled 列。
    - users 表新增 role_id / failed_login_count / locked_until 列。
    - executions 表新增 agent_id 列（智能体执行记录关联）。
    - knowledge_bases 表新增 Dify 风格配置列（分段/索引/检索）。
    - knowledge_documents 表新增 updated_at / segment_count 列。
    - agents 表新增 enabled_skills 列（启用的技能 id 列表，注入 system prompt）。
    - tools 表新增 tool_type / http_config / category 列。
    - ban_hit_stats 表 hit_total / last_hit 列扩为 BIGINT（累计命中可超 int4）。

    线程安全：使用 PostgreSQL advisory lock 防止多实例并发执行 DDL。
    锁 ID 77001 为本项目专用，避免与其他应用冲突。
    """
    # advisory lock：使用独立 raw connection 防止多实例并发 DDL
    # pg_try_advisory_lock 是 session 级锁，必须用同一连接解锁，所以不能用连接池
    lock_conn = engine.raw_connection()
    locked = False
    try:
        cursor = lock_conn.cursor()
        cursor.execute("SELECT pg_try_advisory_lock(77001)")
        locked = cursor.fetchone()[0]
        cursor.close()
        if not locked:
            logger.info("轻量迁移：另一实例正在执行，跳过")
            return
        # alert_events 表新增 rule_id / log_type 列
        # （parser_engine 命中规则后注入 fields；此前模型缺列导致 AlertEvent(**fields) 入库崩溃）
        ensure_columns(
            engine,
            "alert_events",
            {
                "rule_id": "VARCHAR(64)",
                "log_type": "VARCHAR(64)",
            },
        )
        # alert_events 表新增 alert_rule_id / alert_rule_name 列
        # （告警规则引擎命中后写入；alert_rules/alert_rule_hits 表由
        #  Base.metadata.create_all 建表）
        ensure_columns(
            engine,
            "alert_events",
            {
                "alert_rule_id": "INTEGER",
                "alert_rule_name": "VARCHAR(255) NOT NULL DEFAULT ''",
            },
        )
        # alert_events 表新增关联本地资产列
        # （AssetLibEnricher 按 host→src→dst IP 匹配 assets 资产库命中后写入）
        ensure_columns(
            engine,
            "alert_events",
            {
                "relate_asset_id": "INTEGER",
                "relate_asset_name": "VARCHAR(255) NOT NULL DEFAULT ''",
                "relate_asset_ip": "VARCHAR(64) NOT NULL DEFAULT ''",
            },
        )
        # alert_events 表新增应用层标准字段（URL / 域名 / 请求响应、文件与病毒、登录）
        # 新接入设备按这套标准字段解析映射。
        # URL / 域名 / 请求头取值、文件信息、登录用户名来自被监控的请求或设备上报，
        # 长度不受系统控制，用 TEXT（定长列会让整条告警入库失败）
        ensure_columns(
            engine,
            "alert_events",
            {
                "url": "TEXT NOT NULL DEFAULT ''",
                "http_uri": "TEXT NOT NULL DEFAULT ''",
                "domain": "TEXT NOT NULL DEFAULT ''",
                "http_method": "VARCHAR(16) NOT NULL DEFAULT ''",
                "http_status": "INTEGER NOT NULL DEFAULT -1",
                "referer": "TEXT NOT NULL DEFAULT ''",
                "user_agent": "TEXT NOT NULL DEFAULT ''",
                "request_content_type": "TEXT NOT NULL DEFAULT ''",
                "response_content_type": "TEXT NOT NULL DEFAULT ''",
                "request_head": "TEXT NOT NULL DEFAULT ''",
                "request_body": "TEXT NOT NULL DEFAULT ''",
                "response_head": "TEXT NOT NULL DEFAULT ''",
                "response_body": "TEXT NOT NULL DEFAULT ''",
                "packet_data": "TEXT NOT NULL DEFAULT ''",
                "file_name": "TEXT NOT NULL DEFAULT ''",
                "file_path": "TEXT NOT NULL DEFAULT ''",
                "virus_name": "TEXT NOT NULL DEFAULT ''",
                "login_user": "TEXT NOT NULL DEFAULT ''",
                "login_type": "VARCHAR(32) NOT NULL DEFAULT ''",
                "login_success": "INTEGER NOT NULL DEFAULT -1",
            },
        )
        # 上述自由文本列由 VARCHAR 改为 TEXT：已按定长建列的库在这里升级，
        # 幂等（已是 TEXT 则跳过）
        try:
            insp_alert_text = inspect(engine)
            if insp_alert_text.has_table("alert_events"):
                alert_text_cols = (
                    "url", "http_uri", "domain", "referer", "user_agent",
                    "request_content_type", "response_content_type",
                    "file_name", "file_path", "virus_name", "login_user",
                )
                varchar_cols = [
                    c["name"] for c in insp_alert_text.get_columns("alert_events")
                    if c["name"] in alert_text_cols
                    and getattr(c.get("type"), "length", None) is not None
                ]
                if varchar_cols:
                    # 一条语句完成，只加一次表锁
                    alters = ", ".join(
                        f'ALTER COLUMN "{col}" TYPE TEXT' for col in varchar_cols
                    )
                    with engine.begin() as conn:
                        conn.execute(text(f'ALTER TABLE "alert_events" {alters}'))
                    logger.info(
                        "轻量迁移: alert_events 自由文本列已改为 TEXT: %s", ", ".join(varchar_cols)
                    )
        except Exception as exc:  # noqa: BLE001
            logger.warning("轻量迁移: alert_events 自由文本列改 TEXT 失败（忽略）: %s", exc)
        # alert_rules 表新增 created_by / updated_by 列（规则操作人，列表展示）
        ensure_columns(
            engine,
            "alert_rules",
            {
                "created_by": "VARCHAR(128) NOT NULL DEFAULT ''",
                "updated_by": "VARCHAR(128) NOT NULL DEFAULT ''",
            },
        )
        # alert_rules 表新增 XDR 风格扩展列（分组/统计配置/字段配置/告警聚合/草稿）
        ensure_columns(
            engine,
            "alert_rules",
            {
                "rule_group": "VARCHAR(64) NOT NULL DEFAULT '其他'",
                "stats_config": "TEXT",
                "field_mapping": "TEXT",
                "alert_aggregation": "TEXT",
                "draft": "INTEGER NOT NULL DEFAULT 0",
                "last_test_passed_at": "TIMESTAMP WITHOUT TIME ZONE",
            },
        )
        # alert_events 表新增告警聚合列（同键同窗合并：聚合计数 + 聚合键值串）
        ensure_columns(
            engine,
            "alert_events",
            {
                "aggregation_count": "INTEGER NOT NULL DEFAULT 1",
                "aggregation_key": "VARCHAR(255) NOT NULL DEFAULT ''",
            },
        )
        # A2：事件身份/去重指纹/版本（同 XDR 告警更新走版本，不新增重复行）
        ensure_columns(
            engine,
            "alert_events",
            {
                "xdr_alert_id": "VARCHAR(128) NOT NULL DEFAULT ''",
                "dedup_fingerprint": "VARCHAR(64) NOT NULL DEFAULT ''",
                "event_version": "INTEGER NOT NULL DEFAULT 1",
                # L3：Event v1 活动投影
                "event_schema_version": "VARCHAR(16) NOT NULL DEFAULT '1.0'",
                "actor_id": "VARCHAR(128) NOT NULL DEFAULT ''",
                "actor_kind": "VARCHAR(32) NOT NULL DEFAULT ''",
                "actor_name": "VARCHAR(255) NOT NULL DEFAULT ''",
                "action": "VARCHAR(128) NOT NULL DEFAULT ''",
                "resource_type": "VARCHAR(64) NOT NULL DEFAULT ''",
                "resource_id": "VARCHAR(128) NOT NULL DEFAULT ''",
                "resource_name": "VARCHAR(255) NOT NULL DEFAULT ''",
                "outcome": "VARCHAR(64) NOT NULL DEFAULT ''",
            },
        )
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    'CREATE INDEX IF NOT EXISTS "ix_alert_events_xdr_alert_id" '
                    'ON "alert_events" ("xdr_alert_id")'
                ))
                conn.execute(text(
                    'CREATE UNIQUE INDEX IF NOT EXISTS "uq_alert_events_dedup_fingerprint" '
                    'ON "alert_events" ("dedup_fingerprint") '
                    "WHERE \"dedup_fingerprint\" <> ''"
                ))
                # 默认告警合并查询：同规则 + 同聚合键 + 时间窗内
                conn.execute(text(
                    'CREATE INDEX IF NOT EXISTS "ix_alert_events_rule_agg_created" '
                    'ON "alert_events" ("alert_rule_id", "aggregation_key", "created_at")'
                ))
                # XDR 分类 / 关联日志补全任务：按设备类型 + 入库时间扫描告警表
                conn.execute(text(
                    'CREATE INDEX IF NOT EXISTS "ix_alert_events_device_type_created" '
                    'ON "alert_events" ("device_type", "created_at")'
                ))
        except Exception:  # noqa: BLE001
            logger.exception("轻量迁移: alert_events 事件身份索引创建失败（不阻塞启动）")
        # 工作流执行记录清理按 execution_id 删除子表记录：子表补索引
        for _exec_table in ("execution_logs", "execution_traces"):
            try:
                with engine.begin() as conn:
                    conn.execute(text(
                        f'CREATE INDEX IF NOT EXISTS "ix_{_exec_table}_execution_id" '
                        f'ON "{_exec_table}" ("execution_id")'
                    ))
            except Exception as exc:  # noqa: BLE001
                logger.warning("轻量迁移: %s.execution_id 索引创建失败（忽略）: %s", _exec_table, exc)
        # ban_records 表新增工单同步来源列
        # （工单应急处置节点提交后同步封禁记录：来源工单 + 封禁设备信息）
        ensure_columns(
            engine,
            "ban_records",
            {
                "ticket_id": "INTEGER",
                "ticket_no": "VARCHAR(32)",
                "ticket_node": "VARCHAR(64)",
                "ban_device": "VARCHAR(255)",
                # 封禁操作人账号（历史记录为空，仅后续新记录写入）
                "ban_operator": "VARCHAR(64)",
            },
        )
        # alert_rule_groups 表种子预置分组（表由 create_all 建立后补种子，幂等）
        try:
            from sqlalchemy import text as sa_text

            with engine.connect() as conn:
                count = conn.execute(
                    sa_text("SELECT COUNT(*) FROM alert_rule_groups")
                ).scalar()
                if not count:
                    for idx, name in enumerate(
                        ["暴力破解", "异常登录", "Web攻击", "恶意软件", "数据泄露", "内部违规", "其他"]
                    ):
                        conn.execute(
                            sa_text(
                                "INSERT INTO alert_rule_groups (name, sort_order, created_at) "
                                "VALUES (:name, :sort_order, NOW())"
                            ),
                            {"name": name, "sort_order": (idx + 1) * 10},
                        )
                    conn.commit()
                    logger.info("轻量迁移: 已种子预置告警规则分组")
        except Exception:  # noqa: BLE001
            logger.exception("轻量迁移: 告警规则分组种子失败（不阻塞启动）")
        # device_receive_logs 表新增解析命中信息列
        # （数据源条目详情「解析结果」面板：命中的模板/规则 + 解析后字段内容）
        ensure_columns(
            engine,
            "device_receive_logs",
            {
                "strategy_id": "INTEGER",
                "strategy_name": "VARCHAR(255) NOT NULL DEFAULT ''",
                "rule_id": "VARCHAR(128) NOT NULL DEFAULT ''",
                "log_type": "VARCHAR(128) NOT NULL DEFAULT ''",
                "parsed_fields": "TEXT",
            },
        )
        ensure_columns(
            engine,
            "workflows",
            {
                "webhook_secret": "VARCHAR(64)",
                "enabled": "BOOLEAN NOT NULL DEFAULT TRUE",
            },
        )
        # workflows 表新增工作流管理增强字段：触发方式/分类/标签/收藏/状态/描述
        ensure_columns(
            engine,
            "workflows",
            {
                "trigger_type": "VARCHAR(32) NOT NULL DEFAULT 'webhook'",
                "category": "VARCHAR(64)",
                "tags": "JSON",
                "favorite": "BOOLEAN NOT NULL DEFAULT FALSE",
                "status": "VARCHAR(32) NOT NULL DEFAULT 'published'",
                "description": "TEXT",
            },
        )
        # workflows 表新增 env_vars 列（环境变量 JSON 数组，value 加密存储）
        ensure_columns(
            engine,
            "workflows",
            {"env_vars": "JSON"},
        )
        # deliverables 表新增 content_hash 列（上传判重：同目录同内容自动跳过）
        ensure_columns(
            engine,
            "deliverables",
            {"content_hash": "VARCHAR(64)"},
        )
        # 判重查询条件为 (category_id, content_hash)，补复合索引避免全表扫描
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS ix_deliverables_category_content_hash "
                    "ON deliverables (category_id, content_hash)"
                ))
        except Exception as exc:  # noqa: BLE001
            logger.warning("deliverables 判重索引创建失败（忽略）: %s", exc)
        # users 表新增 role_id 列（关联 roles 表）
        ensure_columns(
            engine,
            "users",
            {"role_id": "INTEGER"},
        )
        # users 表新增等保安全字段：登录失败计数与锁定截止时间
        ensure_columns(
            engine,
            "users",
            {
                "failed_login_count": "INTEGER NOT NULL DEFAULT 0",
                "locked_until": "TIMESTAMP WITHOUT TIME ZONE",
            },
        )
        # users 表新增个人资料扩展字段：手机/部门/语言/时区/简介/头像
        ensure_columns(
            engine,
            "users",
            {
                "phone": "VARCHAR(32)",
                "department": "VARCHAR(128)",
                "language": "VARCHAR(16) NOT NULL DEFAULT 'zh-CN'",
                "timezone": "VARCHAR(64) NOT NULL DEFAULT 'Asia/Shanghai'",
                "bio": "TEXT",
                "avatar": "TEXT",
            },
        )
        # users 表新增 OTP / SSO / 登录方式字段
        ensure_columns(
            engine,
            "users",
            {
                "otp_secret": "VARCHAR(255)",
                "otp_enabled": "BOOLEAN NOT NULL DEFAULT FALSE",
                "sso_subject": "VARCHAR(255)",
                "allowed_login_methods": "JSON",
            },
        )
        # users 表新增首次登录强制改密标记
        ensure_columns(
            engine,
            "users",
            {"must_change_password": "BOOLEAN NOT NULL DEFAULT FALSE"},
        )
        # users 表新增组织数据范围字段（组织树与全量范围）
        ensure_columns(
            engine,
            "users",
            {
                "org_node_id": "INTEGER",
                "org_include_descendants": "BOOLEAN NOT NULL DEFAULT FALSE",
                "data_scope_all": "BOOLEAN NOT NULL DEFAULT FALSE",
            },
        )
        # user_org_grants 增加节点级能力开关：查看数据 / 维护节点
        ensure_columns(
            engine,
            "user_org_grants",
            {
                "can_view": "BOOLEAN NOT NULL DEFAULT TRUE",
                "can_maintain": "BOOLEAN NOT NULL DEFAULT FALSE",
            },
        )
        # resource_shares 表新增权限级别字段（view/edit）
        ensure_columns(
            engine,
            "resource_shares",
            {
                "permission": "VARCHAR(16) NOT NULL DEFAULT 'edit'",
                "shared_with_role": "INTEGER",
            },
        )
        # executions 表新增 agent_id 列（智能体测试执行记录关联）
        ensure_columns(
            engine,
            "executions",
            {"agent_id": "INTEGER"},
        )
        # alert_events 表新增 Sangfor XDR 策略覆盖列（账号/上报时间原始串/攻击状态/区域 ID）
        ensure_columns(
            engine,
            "alert_events",
            {
                "account_id": "VARCHAR(128) NOT NULL DEFAULT ''",
                "upload_timestamp": "TIMESTAMP WITHOUT TIME ZONE",
                "upload_time_raw": "VARCHAR(64) NOT NULL DEFAULT ''",
                "attack_state": "INTEGER NOT NULL DEFAULT -1",
                "attack_state_name": "VARCHAR(32) NOT NULL DEFAULT ''",
                "src_region_id": "VARCHAR(128) NOT NULL DEFAULT ''",
                "dst_region_id": "VARCHAR(128) NOT NULL DEFAULT ''",
                "relate_asset_type_name": "VARCHAR(16) NOT NULL DEFAULT ''",
                "src_ip_tag_name": "VARCHAR(16) NOT NULL DEFAULT ''",
                "direction_name": "VARCHAR(16) NOT NULL DEFAULT ''",
            },
        )
        # knowledge_bases 表新增 Dify 风格配置列
        ensure_columns(
            engine,
            "knowledge_bases",
            {
                "chunk_mode": "VARCHAR(32) NOT NULL DEFAULT 'auto'",
                "chunk_size": "INTEGER NOT NULL DEFAULT 500",
                "chunk_overlap": "INTEGER NOT NULL DEFAULT 50",
                "chunk_delimiter": "VARCHAR(256)",
                "ocr_enabled": "BOOLEAN NOT NULL DEFAULT FALSE",
                "index_mode": "VARCHAR(32) NOT NULL DEFAULT 'keyword'",
                "embedding_model": "VARCHAR(128) NOT NULL DEFAULT 'text-embedding-ada-002'",
                "embedding_dimension": "INTEGER NOT NULL DEFAULT 1536",
                "retrieval_top_k": "INTEGER NOT NULL DEFAULT 5",
                "score_threshold": "INTEGER NOT NULL DEFAULT 0",
                "rerank_enabled": "INTEGER NOT NULL DEFAULT 0",
                "rerank_model": "VARCHAR(128)",
                "hybrid_vector_weight": "INTEGER NOT NULL DEFAULT 70",
                "hybrid_keyword_weight": "INTEGER NOT NULL DEFAULT 30",
            },
        )
        # knowledge_documents 表新增 updated_at / segment_count 列 + 元数据/状态/权重
        ensure_columns(
            engine,
            "knowledge_documents",
            {
                "updated_at": "TIMESTAMP WITHOUT TIME ZONE DEFAULT NOW()",
                "segment_count": "INTEGER NOT NULL DEFAULT 1",
                "description": "TEXT",
                "category": "VARCHAR(255)",
                "tags": "JSON",
                "effective_from": "TIMESTAMP WITHOUT TIME ZONE",
                "effective_to": "TIMESTAMP WITHOUT TIME ZONE",
                "status": "VARCHAR(32) NOT NULL DEFAULT 'available'",
                "retrieval_weight": "INTEGER NOT NULL DEFAULT 1",
                "file_path": "VARCHAR(512)",
                "progress": "INTEGER NOT NULL DEFAULT 0",
                "enabled": "BOOLEAN NOT NULL DEFAULT TRUE",
                "error_message": "TEXT",
            },
        )
        # agents 表新增基础形象 / 模型参数扩展 / 记忆与高级机制字段
        ensure_columns(
            engine,
            "agents",
            {
                "avatar": "VARCHAR(512)",
                "greeting": "TEXT",
                "suggested_questions": "JSON",
                "context_turns": "INTEGER NOT NULL DEFAULT 10",
                "enable_memory": "BOOLEAN NOT NULL DEFAULT FALSE",
                "tone_style": "VARCHAR(32) NOT NULL DEFAULT 'professional'",
                "variables": "JSON",
                "tool_configs": "JSON",
                # 启用的技能 id 列表（注入到 system prompt，见 app/agent/prompt_assembler.py）
                "enabled_skills": "JSON",
                "enabled_workflows": "JSON",
                # 启用的资产类型 code 列表（关联 AssetTypeTemplate.code）
                "enabled_asset_types": "JSON",
                # 执行引擎：固定 hermes
                "engine": "VARCHAR(16) NOT NULL DEFAULT 'hermes'",
                "publish_status": "VARCHAR(16) NOT NULL DEFAULT 'published'",
                "output_mode": "VARCHAR(32)",
                # 智能体级深度思考参数（minimal/low/medium/high），
                # 优先于模型高级参数 llm_configs.reasoning_effort，NULL=跟随模型配置
                "reasoning_effort": "VARCHAR(32)",
            },
        )
        ensure_columns(
            engine,
            "chat_messages",
            {"user_id": "INTEGER"},
        )
        # chat_sessions 新增软删除墓碑：删除会话时保留记录，防止其它浏览器在途的
        # 流式请求落库时把已删除会话重新复活（列表只返回 deleted_at IS NULL 的会话）
        ensure_columns(
            engine,
            "chat_sessions",
            {"deleted_at": "TIMESTAMP"},
        )
        # chat_sessions 索引补建：create_all 只在建表时创建索引，不会给已存在的
        # 老表补建，需在此显式补齐（列表分页排序 + ON CONFLICT 依赖的唯一索引）
        try:
            with engine.begin() as conn:
                # 会话列表固定按 (agent_id, user_id) 过滤后 updated_at 倒序
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS ix_chat_sessions_agent_user_updated "
                    "ON chat_sessions (agent_id, user_id, updated_at)"
                ))
                # upsert / 删除回填的 ON CONFLICT (agent_id, user_id, session_id)
                # 依赖该唯一索引；若历史数据已有重复行则创建失败，仅告警不阻断启动
                conn.execute(text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_chat_session_owner "
                    "ON chat_sessions (agent_id, user_id, session_id)"
                ))
                logger.info("轻量迁移: chat_sessions 索引已确认存在 (agent_user_updated / uq_chat_session_owner)")
        except Exception as exc:  # noqa: BLE001
            logger.warning("chat_sessions 索引补建失败: %s", exc)
        # chat_messages 历史归属回填：user_id 列引入前的旧消息没有归属，
        # 服务端所有查询按 user_id 过滤后这些消息对任何账号都不可见，
        # 造成「有本地缓存的浏览器显示、新浏览器缺失」的跨端历史不一致。
        # 回填顺序：
        # 1) 会话元数据（chat_sessions）已有归属的，按 (agent_id, session_id) 对齐；
        # 2) 其余无主消息归属到 system_configs.chat_legacy_owner_id 指定的
        #    接管账号（部署方显式配置的一次性决策；未配置则告警并保留 NULL）。
        try:
            insp_cm = inspect(engine)
            if insp_cm.has_table("chat_messages"):
                with engine.begin() as conn:
                    attributed = conn.execute(text(
                        "UPDATE chat_messages m SET user_id = s.user_id "
                        "FROM chat_sessions s "
                        "WHERE m.user_id IS NULL "
                        "AND s.agent_id = m.agent_id AND s.session_id = m.session_id"
                    )).rowcount
                    if attributed:
                        logger.info(
                            "轻量迁移: 按会话元数据回填 chat_messages.user_id %s 行", attributed
                        )
                    legacy_uid = 0
                    if insp_cm.has_table("system_configs"):
                        legacy_row = conn.execute(text(
                            "SELECT value FROM system_configs WHERE key = 'chat_legacy_owner_id'"
                        )).first()
                        if legacy_row and legacy_row[0]:
                            try:
                                legacy_uid = int(str(legacy_row[0]).strip())
                            except (TypeError, ValueError):
                                logger.warning(
                                    "轻量迁移: chat_legacy_owner_id 配置非法: %r", legacy_row[0]
                                )
                    orphan = conn.execute(text(
                        "SELECT count(*) FROM chat_messages WHERE user_id IS NULL"
                    )).scalar() or 0
                    if legacy_uid > 0 and orphan:
                        owner_exists = conn.execute(
                            text("SELECT id FROM users WHERE id = :uid"), {"uid": legacy_uid}
                        ).first() if insp_cm.has_table("users") else None
                        if owner_exists:
                            taken = conn.execute(text(
                                "UPDATE chat_messages SET user_id = :uid WHERE user_id IS NULL"
                            ), {"uid": legacy_uid}).rowcount
                            logger.info(
                                "轻量迁移: %s 行无主消息已归属到接管账号 uid=%s", taken, legacy_uid
                            )
                            orphan = 0
                        else:
                            logger.warning(
                                "轻量迁移: chat_legacy_owner_id=%s 对应用户不存在，跳过无主消息回填",
                                legacy_uid,
                            )
                    if orphan:
                        # 一致性校验：无主消息对所有账号不可见，提示部署方处理
                        logger.warning(
                            "轻量迁移: chat_messages 存在 %s 行无归属(user_id IS NULL)消息，"
                            "对所有账号不可见；请在 system_configs 配置 chat_legacy_owner_id 后重启回填",
                            orphan,
                        )
                    else:
                        # 无主消息清零后收紧约束：后续写入必须携带归属
                        # （所有插入路径 persist_new_messages 均显式带 user_id）。
                        # 先检查当前列定义，已是 NOT NULL 时跳过——该 ALTER 语句
                        # 会加 ACCESS EXCLUSIVE 锁并重新校验全表，不应每次启动重复执行。
                        col_def = next(
                            (
                                c for c in insp_cm.get_columns("chat_messages")
                                if c["name"] == "user_id"
                            ),
                            None,
                        )
                        if col_def and col_def.get("nullable", True):
                            conn.execute(text(
                                'ALTER TABLE chat_messages ALTER COLUMN "user_id" SET NOT NULL'
                            ))
                            logger.info("轻量迁移: chat_messages.user_id 已收紧为 NOT NULL")
        except Exception as exc:  # noqa: BLE001
            logger.warning("chat_messages 归属回填失败: %s", exc)
        _backfill_agent_output_mode(engine)
        # tools 表新增声明式 HTTP 工具支持：tool_type + http_config + category + is_preset + tags
        ensure_columns(
            engine,
            "tools",
            {
                "tool_type": "VARCHAR(32) NOT NULL DEFAULT 'code'",
                "http_config": "JSON",
                "category": "VARCHAR(64)",
                # 内置工具标记：is_preset=True 的工具不可硬删除（只能禁用），
                # 防止容器重启后种子逻辑重新插入已被用户删除的内置工具
                "is_preset": "BOOLEAN NOT NULL DEFAULT FALSE",
                # 多标签：JSON 数组，如 ["安全运营", "网络资产"]，支持自定义
                "tags": "JSON",
                # 工具来源：builtin | framework | security | custom
                "tool_source": "VARCHAR(32)",
                # 生命周期状态：draft / active / disabled / deprecated
                # （工具目录同步与 Hermes 工具注册表按该列过滤，缺失会导致工具查询报错）
                "status": "VARCHAR(32) NOT NULL DEFAULT 'active'",
            },
        )
        # llm_configs 表新增 model_type 列（chat / embedding），区分对话模型与向量化模型
        ensure_columns(
            engine,
            "llm_configs",
            {"model_type": "VARCHAR(32) NOT NULL DEFAULT 'chat'"},
        )
        # llm_configs 表新增健康状态 + 高级参数 + 启用开关（模型设置页面增强）
        ensure_columns(
            engine,
            "llm_configs",
            {
                "health_status": "VARCHAR(32) NOT NULL DEFAULT 'untested'",
                "last_test_at": "TIMESTAMP WITHOUT TIME ZONE",
                "last_test_error": "TEXT",
                "last_test_latency_ms": "INTEGER",
                "temperature": "FLOAT",
                "max_tokens": "INTEGER",
                "top_p": "FLOAT",
                "timeout": "INTEGER",
                "max_retries": "INTEGER",
                "org_id": "VARCHAR(128)",
                "project_id": "VARCHAR(128)",
                "enabled": "BOOLEAN NOT NULL DEFAULT TRUE",
            },
        )
        # llm_configs 表新增 reasoning_effort 列（推理模型思考深度：minimal/low/medium/high，
        # NULL 表示不传用模型默认；GLM-5.3-Flash 实测 low 可将思考从 ~350 tokens 降至 ~40）
        ensure_columns(
            engine,
            "llm_configs",
            {"reasoning_effort": "VARCHAR(32)"},
        )
        # model_call_logs 表新增明细增强字段（请求/响应摘要、错误堆栈、来源 IP、用户、会话）
        ensure_columns(
            engine,
            "model_call_logs",
            {
                "prompt_summary": "TEXT",
                "response_summary": "TEXT",
                "error_stack": "TEXT",
                "source_ip": "VARCHAR(64)",
                "user_id": "INTEGER",
                "session_id": "VARCHAR(64)",
            },
        )
        # skills 表新增 tags / priority 列（多标签 + 注入顺序，老库补齐）
        ensure_columns(
            engine,
            "skills",
            {
                "tags": "JSON",
                "priority": "INTEGER NOT NULL DEFAULT 0",
            },
        )
        # backup_records 表新增备份策略相关列（名称/范围/校验/耗时/版本/过期）
        ensure_columns(
            engine,
            "backup_records",
            {
                "completed_at": "TIMESTAMP",
                "name": "VARCHAR(200)",
                "note": "TEXT",
                "scope": "VARCHAR(500) NOT NULL DEFAULT 'full'",
                "storage_location": "VARCHAR(20) NOT NULL DEFAULT 'local'",
                "is_encrypted": "BOOLEAN NOT NULL DEFAULT FALSE",
                "checksum": "VARCHAR(128)",
                "checksum_algo": "VARCHAR(20)",
                "duration_seconds": "FLOAT",
                "version": "VARCHAR(50)",
                "expired": "BOOLEAN NOT NULL DEFAULT FALSE",
            },
        )
        # banned_ips 表新增 source 列（来源标识：manual=手动添加，agent=智能体添加）
        ensure_columns(
            engine,
            "banned_ips",
            {"source": "VARCHAR(20) NOT NULL DEFAULT 'agent'"},
        )
        # banned_ips 表新增 device_id / device_name / action_response 列
        # （手动新增/CSV 导入时调用设备 block_ip 动作，记录封禁设备与响应）
        ensure_columns(
            engine,
            "banned_ips",
            {
                "device_id": "INTEGER",
                "device_name": "VARCHAR(255)",
                "action_response": "TEXT",
            },
        )
        # log_receivers 表新增异常通知间隔列（>0 时异常持续期间按分钟重复提醒）
        ensure_columns(
            engine,
            "log_receivers",
            {"notify_interval_minutes": "INTEGER NOT NULL DEFAULT 0"},
        )
        # log_receivers 表新增手动解析策略列（NULL/0=自动匹配，>0 固定用该策略解析）
        ensure_columns(
            engine,
            "log_receivers",
            {"strategy_id": "INTEGER"},
        )
        # log_receivers 表新增适配器配置 JSON 列（NGSOC 式多源采集：新源类型参数 +
        # 流水线覆盖段 + 轮询水位，加适配器零 DDL）
        ensure_columns(
            engine,
            "log_receivers",
            {"adapter_config": "TEXT NOT NULL DEFAULT '{}'"},
        )
        # log_receivers 表放开 device_id 非空约束：监听型接收器不强制绑定设备，
        # 归属走来源条目（按来源 IP 匹配 devices.ip_address）；拉取型仍由 API 层校验必填
        insp_lr = inspect(engine)
        if insp_lr.has_table("log_receivers"):
            lr_cols = {c["name"]: c for c in insp_lr.get_columns("log_receivers")}
            if lr_cols.get("device_id") and not lr_cols["device_id"].get("nullable", True):
                with engine.begin() as conn:
                    conn.execute(text(
                        'ALTER TABLE "log_receivers" ALTER COLUMN "device_id" DROP NOT NULL'
                    ))
                logger.info("轻量迁移: log_receivers.device_id 已放开 NOT NULL（监听型接收器可按条目归属）")
        # assets 表（资产管理智能体）：首次由 create_all 建表，此处为老库补列
        ensure_columns(
            engine,
            "assets",
            {
                "agent_id": "INTEGER NOT NULL",
                "kb_id": "INTEGER NOT NULL DEFAULT 0",
                "kb_name": "VARCHAR(255)",
                "identifier": "VARCHAR(255) NOT NULL",
                "identifier_type": "VARCHAR(32)",
                "name": "VARCHAR(255)",
                "asset_type": "VARCHAR(64)",
                "department": "VARCHAR(128)",
                "owner": "VARCHAR(128)",
                "location": "VARCHAR(128)",
                "ip": "VARCHAR(128)",
                "criticality": "VARCHAR(16)",
                "status": "VARCHAR(32) NOT NULL DEFAULT 'in_use'",
                "extra_fields": "JSON",
                "source": "VARCHAR(20) NOT NULL DEFAULT 'agent_add'",
                "raw_content": "TEXT",
                "created_at": "TIMESTAMP WITHOUT TIME ZONE",
                "updated_at": "TIMESTAMP WITHOUT TIME ZONE",
            },
        )
        # assets 表新增 type_code 列（资产类型模板代码）
        ensure_columns(
            engine,
            "assets",
            {"type_code": "VARCHAR(64)"},
        )
        # assets 表新增组织节点列（本期数据权限唯一归属字段）
        ensure_columns(
            engine,
            "assets",
            {"org_node_id": "INTEGER"},
        )
        # 组织树相关索引（新表由 create_all 建，老库/新列在此补齐）
        try:
            with engine.begin() as conn:
                for stmt in (
                    "CREATE INDEX IF NOT EXISTS ix_users_org_node_id ON users (org_node_id)",
                    "CREATE INDEX IF NOT EXISTS ix_assets_org_node_id ON assets (org_node_id)",
                    "CREATE INDEX IF NOT EXISTS ix_org_nodes_parent_id ON org_nodes (parent_id)",
                    "CREATE INDEX IF NOT EXISTS ix_org_nodes_status ON org_nodes (status)",
                    "CREATE INDEX IF NOT EXISTS idx_org_nodes_parent_sort ON org_nodes (parent_id, sort_order)",
                    "CREATE INDEX IF NOT EXISTS ix_user_org_grants_user_id ON user_org_grants (user_id)",
                    "CREATE INDEX IF NOT EXISTS ix_user_org_grants_org_node_id ON user_org_grants (org_node_id)",
                    "CREATE INDEX IF NOT EXISTS ix_user_org_grants_expires_at ON user_org_grants (expires_at)",
                ):
                    conn.execute(text(stmt))
        except Exception as exc:  # noqa: BLE001
            logger.warning("组织树索引创建失败（忽略）: %s", exc)
        # assets.ip 列扩宽：多 IP/网段逗号列表合并存储可超 256 字符
        # （实测导入单条可达 800+ 字符），模型已改为 String(2048)，
        # 此处为老库把 varchar(<2048) 扩到 varchar(2048)，幂等（已达标则跳过）
        try:
            insp_assets = inspect(engine)
            if insp_assets.has_table("assets"):
                ip_col = next(
                    (c for c in insp_assets.get_columns("assets") if c["name"] == "ip"),
                    None,
                )
                # get_columns 返回 dict：{"name":..., "type": String(...), ...}
                cur_len = getattr(ip_col.get("type"), "length", None) if ip_col else None
                if cur_len is not None and cur_len < 2048:
                    with engine.begin() as conn:
                        conn.execute(text(
                            'ALTER TABLE "assets" ALTER COLUMN "ip" TYPE VARCHAR(2048)'
                        ))
                    logger.info(
                        "轻量迁移: assets.ip 列已扩为 VARCHAR(2048)（原 %s 字符）", cur_len
                    )
        except Exception as exc:  # noqa: BLE001
            logger.warning("assets.ip 列扩宽失败: %s", exc)
        # 设备动作描述列扩宽：内置 XDR 动作描述含接口口径/参数说明可超 512 字符，
        # 模型已改为 String(2000)，此处为老库把 varchar(<2000) 扩到 varchar(2000)，
        # 幂等（已达标则跳过）
        for _desc_table in ("device_actions", "device_builtin_template_actions"):
            try:
                _insp_desc = inspect(engine)
                if not _insp_desc.has_table(_desc_table):
                    continue
                _desc_col = next(
                    (
                        c
                        for c in _insp_desc.get_columns(_desc_table)
                        if c["name"] == "description"
                    ),
                    None,
                )
                _cur_len = (
                    getattr(_desc_col.get("type"), "length", None) if _desc_col else None
                )
                if _cur_len is not None and _cur_len < 2000:
                    with engine.begin() as conn:
                        conn.execute(text(
                            f'ALTER TABLE "{_desc_table}" '
                            f'ALTER COLUMN "description" TYPE VARCHAR(2000)'
                        ))
                    logger.info(
                        "轻量迁移: %s.description 列已扩为 VARCHAR(2000)（原 %s 字符）",
                        _desc_table, _cur_len,
                    )
            except Exception as exc:  # noqa: BLE001
                logger.warning("%s.description 列扩宽失败: %s", _desc_table, exc)
        # asset_tags 表新增 category 列（标签分类）
        ensure_columns(
            engine,
            "asset_tags",
            {"category": "VARCHAR(64)"},
        )
        # ban_hit_stats 表 hit_total / last_hit 列扩为 BIGINT：
        # 高频拦截 IP 的累计命中可超 int4 上限（21.4 亿），实测已有条目逼近该值，
        # 同步 UPDATE 报 integer out of range 导致大屏封禁IP统计/重保拦截趋势 500。
        # 模型已改为 BigInteger，此处为老库把 integer 扩为 bigint，幂等（已达标则跳过）
        try:
            insp_bhs = inspect(engine)
            if insp_bhs.has_table("ban_hit_stats"):
                for col_name in ("hit_total", "last_hit"):
                    col = next(
                        (c for c in insp_bhs.get_columns("ban_hit_stats") if c["name"] == col_name),
                        None,
                    )
                    if col is not None and str(col.get("type")).upper() == "INTEGER":
                        with engine.begin() as conn:
                            conn.execute(text(
                                f'ALTER TABLE "ban_hit_stats" ALTER COLUMN "{col_name}" TYPE BIGINT'
                            ))
                        logger.info(
                            "轻量迁移: ban_hit_stats.%s 列已扩为 BIGINT", col_name
                        )
        except Exception as exc:  # noqa: BLE001
            logger.warning("ban_hit_stats 列扩宽失败: %s", exc)
        # assets 表索引变更：从唯一索引改为普通索引
        # 聚合模式（allow_aggregate=True）下同一标识可有多条不同部门记录，
        # 唯一性由应用层根据模板配置控制，不再用 DB 唯一约束。
        try:
            with engine.begin() as conn:
                # 删除旧索引（可能是唯一索引或普通索引）
                conn.execute(text("DROP INDEX IF EXISTS idx_assets_agent_identifier"))
                conn.execute(text("DROP INDEX IF EXISTS idx_assets_type_identifier"))
                # 创建普通索引（非唯一）
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS idx_assets_type_identifier "
                    "ON assets (type_code, identifier)"
                ))
                logger.info("轻量迁移: assets 索引已变更为普通索引 (type_code, identifier)")
        except Exception as exc:  # noqa: BLE001
            logger.warning("assets 索引变更失败: %s", exc)
        # asset_type_templates 表新增 allow_aggregate 列（标识聚合开关）
        ensure_columns(
            engine,
            "asset_type_templates",
            {"allow_aggregate": "BOOLEAN DEFAULT FALSE"},
        )
        # 一次性迁移：为 network_segment 预设模板设置 allow_aggregate=True
        # 用 system_configs 表的标记记录是否已迁移，避免覆盖用户后续在 UI 上的修改
        try:
            with engine.begin() as conn:
                row = conn.execute(
                    text("SELECT value FROM system_configs WHERE key = 'asset_agg_migrated'")
                ).first()
                if not row:
                    # 首次迁移：把 network_segment 模板的 allow_aggregate 设为 True
                    conn.execute(text(
                        "UPDATE asset_type_templates SET allow_aggregate = TRUE "
                        "WHERE code = 'network_segment'"
                    ))
                    conn.execute(text(
                        "INSERT INTO system_configs (key, value, description) "
                        "VALUES ('asset_agg_migrated', '1', "
                        "'资产标识聚合功能首次迁移标记：network_segment 默认开启聚合')"
                    ))
                    logger.info("轻量迁移: network_segment 模板 allow_aggregate 已设为 True (一次性)")
        except Exception as exc:  # noqa: BLE001
            logger.warning("network_segment allow_aggregate 迁移失败: %s", exc)
        # 一次性迁移：解析模板 uuid 校验正则补大写 hex
        # （^[0-9a-f]{40}$ → ^[0-9a-fA-F]{40}$，避免大写 hex 的合法 UUID 被判校验失败；
        #   存量策略 config 为 TEXT，SQL replace 批量修复）
        try:
            with engine.begin() as conn:
                row = conn.execute(
                    text("SELECT value FROM system_configs WHERE key = 'parse_uuid_regex_migrated'")
                ).first()
                if not row:
                    result = conn.execute(text(
                        "UPDATE parse_strategies SET config = replace("
                        "config, '\"^[0-9a-f]{40}$\"', '\"^[0-9a-fA-F]{40}$\"') "
                        "WHERE config LIKE '%^[0-9a-f]{40}$%'"
                    ))
                    conn.execute(text(
                        "INSERT INTO system_configs (key, value, description) "
                        "VALUES ('parse_uuid_regex_migrated', '1', "
                        "'解析模板 uuid 校验正则补大写 hex 一次性迁移标记')"
                    ))
                    logger.info(
                        "轻量迁移: 解析模板 uuid 校验正则已补大写 hex，修复 %d 行 (一次性)",
                        result.rowcount,
                    )
        except Exception as exc:  # noqa: BLE001
            logger.warning("解析模板 uuid 校验正则迁移失败: %s", exc)
        # parse_strategies 表新增草稿/发布机制列
        # （draft_config 草稿副本 + published_version_no 线上版本号；
        #   版本快照表 parse_strategy_versions 由 create_all 创建）
        ensure_columns(
            engine,
            "parse_strategies",
            {
                "draft_config": "TEXT",
                "published_version_no": "INTEGER",
            },
        )
        # knowledge_bases 表新增 embedding_config_id 列（关联 embedding 类型 LLMConfig）
        ensure_columns(
            engine,
            "knowledge_bases",
            {"embedding_config_id": "INTEGER"},
        )
        # knowledge_bases 表新增 asset_mapping_config 列（资产精准录入映射配置，JSON）
        # 启用后资产扫描走受控提取引擎从分段精准提取资产
        ensure_columns(
            engine,
            "knowledge_bases",
            {"asset_mapping_config": "JSON"},
        )
        # agent_memories 表 GIN 索引（中文全文检索）
        # 表本身由 Base.metadata.create_all 创建，但 GIN 索引需原生 SQL
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS idx_agent_memories_tsv "
                    "ON agent_memories USING gin(to_tsvector('chinese', content))"
                ))
                logger.info("轻量迁移: agent_memories GIN 索引已确保存在")
        except Exception as exc:  # noqa: BLE001
            # 中文分词配置可能不存在（如 SQLite 测试环境），降级用 ILIKE
            logger.warning("agent_memories GIN 索引创建失败（降级为 ILIKE 检索）: %s", exc)
        # ban_records 模糊搜索 GIN trgm 索引：关键词/设备/操作人筛选使用前后通配符 ILIKE，
        # 普通 btree 索引无法命中，数据量增长后会退化为全表扫描。
        if engine.dialect.name == "postgresql":
            try:
                with engine.begin() as conn:
                    for index_name, column in (
                        ("ix_ban_records_ip_trgm", "ip"),
                        ("ix_ban_records_record_id_trgm", "record_id"),
                        ("ix_ban_records_reason_trgm", "reason"),
                        ("ix_ban_records_ban_device_trgm", "ban_device"),
                        ("ix_ban_records_ticket_no_trgm", "ticket_no"),
                        ("ix_ban_records_ban_operator_trgm", "ban_operator"),
                        ("ix_ban_records_unban_operator_trgm", "unban_operator"),
                    ):
                        conn.execute(text(
                            f"CREATE INDEX IF NOT EXISTS {index_name} "
                            f"ON ban_records USING gin ({column} gin_trgm_ops)"
                        ))
                logger.info("轻量迁移: ban_records 模糊搜索 GIN 索引已确保存在")
            except Exception as exc:  # noqa: BLE001
                logger.warning("ban_records 模糊搜索 GIN 索引创建失败（降级为顺序扫描）: %s", exc)
        # devices 表新增连接状态、心跳、标签、认证方式、连接参数等（设备对接页面增强）
        ensure_columns(
            engine,
            "devices",
            {
                "status": "VARCHAR(32) NOT NULL DEFAULT 'unconfigured'",
                "last_heartbeat": "TIMESTAMP WITHOUT TIME ZONE",
                "last_test_error": "TEXT",
                "last_test_latency_ms": "INTEGER",
                "tags": "TEXT NOT NULL DEFAULT '[]'",
                "auth_type": "VARCHAR(32) NOT NULL DEFAULT 'api_key'",
                "timeout": "INTEGER",
                "max_retries": "INTEGER",
                "verify_tls": "BOOLEAN NOT NULL DEFAULT FALSE",
                "icon": "VARCHAR(32) NOT NULL DEFAULT ''",
                "ip_address": "VARCHAR(64) NOT NULL DEFAULT ''",
                # 设备版本（固件/软件版本号，接入指引填写）
                "version": "VARCHAR(64) NOT NULL DEFAULT ''",
                # 设备级解析策略绑定（parse_strategies.id）
                "parser_strategy_id": "INTEGER",
            },
        )
        # device_actions 表新增分类、风险等级、版本、调用统计、示例数据
        ensure_columns(
            engine,
            "device_actions",
            {
                "category": "VARCHAR(32) NOT NULL DEFAULT 'other'",
                "risk_level": "VARCHAR(32) NOT NULL DEFAULT 'readonly'",
                "version": "INTEGER NOT NULL DEFAULT 1",
                "last_call_at": "TIMESTAMP WITHOUT TIME ZONE",
                "call_count_24h": "INTEGER NOT NULL DEFAULT 0",
                "success_count_24h": "INTEGER NOT NULL DEFAULT 0",
                "avg_latency_ms": "INTEGER",
                "example_payload": "TEXT",
                "example_response": "TEXT",
            },
        )
        # 资源级 owner 权限控制：5 个资源表新增 created_by 列（创建者用户ID）
        # resource_shares 表由 Base.metadata.create_all 自动创建（新表）
        for _owner_tbl in ("workflows", "agents", "tools", "skills", "knowledge_bases"):
            ensure_columns(engine, _owner_tbl, {"created_by": "INTEGER"})
        # 历史数据迁移：created_by 为 NULL 的记录回填为 admin（id=1），
        # 保证老数据有明确 owner（默认归属 admin），避免历史资源无人可编辑。
        try:
            with engine.begin() as conn:
                for _owner_tbl in ("workflows", "agents", "tools", "skills", "knowledge_bases"):
                    conn.execute(text(
                        f"UPDATE {_owner_tbl} SET created_by = 1 WHERE created_by IS NULL"
                    ))
                logger.info("轻量迁移: 5 个资源表 created_by 历史数据已回填为 admin(id=1)")
        except Exception as exc:  # noqa: BLE001
            logger.warning("资源表 created_by 历史数据回填失败: %s", exc)
        # service_categories 表新增 parent_id / level 列（树形目录，最多 10 级）
        ensure_columns(
            engine,
            "service_categories",
            {
                "parent_id": "INTEGER",
                "level": "INTEGER NOT NULL DEFAULT 1",
            },
        )
        # service_categories 表 name 唯一约束 → 同级唯一（parent_id + name 普通索引）
        # 旧表 name 列上有 unique 约束/唯一索引，需删除后改为普通索引。
        # 同级唯一性由应用层校验，避免不同父级下同名子目录被误拒。
        try:
            with engine.begin() as conn:
                # 删除 name 列上的唯一约束/索引（多种可能名称，逐一尝试）
                for _idx_drop in (
                    "DROP INDEX IF EXISTS ix_service_categories_name",
                    "ALTER TABLE service_categories DROP CONSTRAINT IF EXISTS service_categories_name_key",
                ):
                    conn.execute(text(_idx_drop))
                # 创建 parent_id 普通索引（ensure_columns 已建列，此处补索引）
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS ix_service_categories_parent_id "
                    "ON service_categories (parent_id)"
                ))
                logger.info("轻量迁移: service_categories 树形目录列/索引已就绪")
        except Exception as exc:  # noqa: BLE001
            logger.warning("service_categories 索引调整失败: %s", exc)
        # duty_leave_logs 表新增 approve_reason 列（审批意见，nullable）
        ensure_columns(
            engine,
            "duty_leave_logs",
            {"approve_reason": "TEXT"},
        )
        # duty_records 表新增值班表类型列：DAILY=日常运营 / RESERVE=重保值班。
        # 同一日期两类值班表可并存，旧数据统一归为 DAILY。
        ensure_columns(
            engine,
            "duty_records",
            {"roster_type": "VARCHAR(20) NOT NULL DEFAULT 'DAILY'"},
        )
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS ix_duty_records_roster_type "
                    "ON duty_records (roster_type)"
                ))
        except Exception as exc:  # noqa: BLE001
            logger.warning("duty_records.roster_type 索引创建失败: %s", exc)
        # duty_records 支持一个班次多人：新增逗号分隔的人员ID列，并从旧单值列回填
        ensure_columns(
            engine,
            "duty_records",
            {
                "day_member_ids": "TEXT",
                "night_member_ids": "TEXT",
            },
        )
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    "UPDATE duty_records SET day_member_ids = CAST(day_member_id AS TEXT) "
                    "WHERE day_member_ids IS NULL AND day_member_id IS NOT NULL"
                ))
                conn.execute(text(
                    "UPDATE duty_records SET night_member_ids = CAST(night_member_id AS TEXT) "
                    "WHERE night_member_ids IS NULL AND night_member_id IS NOT NULL"
                ))
            logger.info("轻量迁移: duty_records 多人员ID列已就绪并完成回填")
        except Exception as exc:  # noqa: BLE001
            logger.warning("duty_records 多人员ID回填失败: %s", exc)
        # alert_events 表新增处置闭环列（指派人 + 处置时间）
        ensure_columns(
            engine,
            "alert_events",
            {
                "assignee_id": "INTEGER",
                "assignee_name": "VARCHAR(128) NOT NULL DEFAULT ''",
                "handled_at": "TIMESTAMP WITHOUT TIME ZONE",
            },
        )
        # agent_files 表新增归属隔离列：agent_id（归属智能体，NULL=公共）、
        # created_by（上传用户 id，NULL=非用户上传）；旧文件保持 agent_id NULL 即公共；
        # source（文件来源，upload=用户上传 / agent=对话中工具生成）历史数据默认 upload
        ensure_columns(
            engine,
            "agent_files",
            {
                "agent_id": "INTEGER",
                "created_by": "INTEGER",
                "source": "VARCHAR(20) NOT NULL DEFAULT 'upload'",
            },
        )
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS ix_agent_files_agent_id "
                    "ON agent_files (agent_id)"
                ))
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS ix_agent_files_created_by "
                    "ON agent_files (created_by)"
                ))
                logger.info("轻量迁移: agent_files 归属隔离列/索引已就绪")
        except Exception as exc:  # noqa: BLE001
            logger.warning("agent_files 索引调整失败: %s", exc)
        ensure_columns(
            engine,
            "govcloud_import_batches",
            {
                "import_mode": "VARCHAR(16) DEFAULT 'full'",
                # 异步同步进度（青藤组件同步）：历史批次视为已完成
                "status": "VARCHAR(16) NOT NULL DEFAULT 'success'",
                "phase": "VARCHAR(32) NOT NULL DEFAULT ''",
                "percent": "INTEGER NOT NULL DEFAULT 100",
                "stats": "JSONB NOT NULL DEFAULT '{}'::jsonb",
            },
        )
        # tickets 表新增阶段2 列：节点停留超时提醒（到达时间/提醒进度）+ 归档标记
        ensure_columns(
            engine,
            "tickets",
            {
                "arrived_at": "TIMESTAMP WITHOUT TIME ZONE",
                "first_reminded_at": "TIMESTAMP WITHOUT TIME ZONE",
                "last_reminded_at": "TIMESTAMP WITHOUT TIME ZONE",
                "remind_count": "INTEGER NOT NULL DEFAULT 0",
                "archived": "BOOLEAN NOT NULL DEFAULT FALSE",
                # 发起时自动研判结果（资产匹配 + 威胁情报，src_ip/dst_ip），随工单流转
                "enrichment_data": "JSON",
                # 认领锁定：组内成员认领后仅认领人（或 admin）可提交
                "claimed_by_id": "INTEGER",
                # 并行会签：当前待处理分组 CSV（",3,5,"），普通节点为单分组
                "current_group_ids": "VARCHAR(255)",
                # 暂停（临时挂起）：状态 paused + 活动暂停记录 + 冻结计时快照
                "pause_type": "VARCHAR(32)",
                "active_pause_id": "INTEGER",
                "paused_at": "TIMESTAMP WITHOUT TIME ZONE",
                "pause_expire_at": "TIMESTAMP WITHOUT TIME ZONE",
                "paused_by_id": "INTEGER",
                "paused_by_name": "VARCHAR(64) DEFAULT ''",
                "pause_count": "INTEGER NOT NULL DEFAULT 0",
                "pause_total_minutes": "INTEGER NOT NULL DEFAULT 0",
                "pause_snapshot": "JSON",
            },
        )
        ensure_columns(
            engine,
            "ticket_node_records",
            {"device_result": "JSON"},
        )
        # 暂停到期扫描索引（ticket_pauses 为新表，create_all 自动建表建索引）
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS ix_tickets_status_pause_expire "
                    "ON tickets (status, pause_expire_at)"
                ))
                # "已超时"筛选按 ticket_id + action 做相关子查询
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS ix_ticket_node_records_ticket_action "
                    "ON ticket_node_records (ticket_id, action)"
                ))
        except Exception as exc:  # noqa: BLE001
            logger.warning("tickets 暂停到期索引创建失败（忽略）: %s", exc)
        # 存量工单回填 current_group_ids（幂等：仅补 NULL 行），
        # 使旧工单的"待我处理"筛选走 CSV 条件
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    "UPDATE tickets SET current_group_ids = ',' || current_group_id || ',' "
                    "WHERE current_group_id IS NOT NULL AND current_group_ids IS NULL"
                ))
        except Exception as exc:  # noqa: BLE001
            logger.warning("tickets.current_group_ids 回填失败（忽略）: %s", exc)
        try:
            _reset_govcloud_split_schema(engine)
        except Exception as extra_exc:  # noqa: BLE001
            logger.warning("重置政务云分表/批次失败（忽略）: %s", extra_exc)
        try:
            _ensure_govcloud_search_indexes(engine)
        except Exception as index_exc:  # noqa: BLE001
            logger.warning("资产发现查询索引创建失败（忽略）: %s", index_exc)
        # 资产 IP 区间索引（asset_ip_intervals，int8range + GiST，
        # 见 app/core/asset_ip_index）：
        # 1) 早期版本误用 int4range——IPv4 整数是无符号 32 位，超过 int4
        #    上限 2147483647（=127.255.255.255），128.0.0.0 起 IP 插入报
        #    integer out of range。检测到旧列类型时 DROP 重建（纯索引表，
        #    数据由下方回填自动重建），并清除回填水位重新全量；
        # 2) 检测重复行（并发回填可能产生）时同样清表重灌；
        # 3) 建唯一索引 (asset_id, ip_range) + 插入侧 ON CONFLICT DO NOTHING，
        #    保证并发写入（ORM 事件与回填交错）不产生重复行；
        # 4) 增量回填存量资产（首次全量 98k 约 3-5 秒，之后每次启动通常 0 行）；
        #    写入路径由 ORM 事件实时同步，此处只兜底首次上线与漏网数据。
        try:
            from app.core.asset_ip_index import backfill_asset_ip_intervals
            from app.models.asset import AssetIpInterval

            insp_ip = inspect(engine)
            if insp_ip.has_table(AssetIpInterval.__tablename__):
                ip_range_col = next(
                    (
                        c
                        for c in insp_ip.get_columns(AssetIpInterval.__tablename__)
                        if c["name"] == "ip_range"
                    ),
                    None,
                )
                rebuild = ip_range_col is not None and "INT4RANGE" in str(
                    ip_range_col.get("type")
                ).upper()
                if not rebuild:
                    # 唯一索引建立前必须先清重复行；表可随时由回填重建，直接清空
                    with engine.connect() as conn:
                        dup = conn.execute(text(
                            "SELECT 1 FROM asset_ip_intervals "
                            "GROUP BY asset_id, ip_range HAVING COUNT(*) > 1 LIMIT 1"
                        )).first()
                        rebuild = dup is not None
                if rebuild:
                    with engine.begin() as conn:
                        conn.execute(
                            text(f"DROP TABLE {AssetIpInterval.__tablename__}")
                        )
                        conn.execute(text(
                            "DELETE FROM system_configs "
                            "WHERE key = 'asset_ip_index_backfill_max_id'"
                        ))
                    logger.info(
                        "轻量迁移: asset_ip_intervals 重建（int4range 版本或存在重复行）"
                    )
            # DROP 后单表重建（不依赖外层迁移后的第二次 create_all）；
            # 老表补建唯一索引（模型定义已含，create_all 只对新建表生效）
            AssetIpInterval.__table__.create(bind=engine, checkfirst=True)
            with engine.begin() as conn:
                conn.execute(text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_asset_ip_intervals_asset_range "
                    "ON asset_ip_intervals (asset_id, ip_range)"
                ))

            # IPv6 区间索引独立表（numrange + GiST）：int8range 无法容纳 128 位地址
            from app.models.asset import AssetIpv6Interval

            AssetIpv6Interval.__table__.create(bind=engine, checkfirst=True)
            with engine.begin() as conn:
                conn.execute(text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_asset_ipv6_intervals_asset_range "
                    "ON asset_ipv6_intervals (asset_id, ip_range)"
                ))
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS idx_asset_ipv6_intervals_gist "
                    "ON asset_ipv6_intervals USING GIST (ip_range)"
                ))

            # 封禁目标列扩宽：支持 CIDR / 范围 / 多值表达式（原 varchar(45) 只够单 IPv6）
            for table, column, target_len in (
                ("banned_ips", "ip", 2048),
                ("approval_tickets", "ip", 2048),
                ("ban_records", "ip", 2048),
            ):
                try:
                    insp_col = inspect(engine)
                    if not insp_col.has_table(table):
                        continue
                    col = next(
                        (c for c in insp_col.get_columns(table) if c["name"] == column),
                        None,
                    )
                    cur_len = getattr(col.get("type"), "length", None) if col else None
                    if cur_len is not None and cur_len < target_len:
                        with engine.begin() as conn:
                            conn.execute(text(
                                f'ALTER TABLE "{table}" ALTER COLUMN "{column}" '
                                f"TYPE VARCHAR({target_len})"
                            ))
                        logger.info(
                            "轻量迁移: %s.%s 列已扩为 VARCHAR(%d)（原 %s 字符）",
                            table, column, target_len, cur_len,
                        )
                except Exception as widen_exc:  # noqa: BLE001
                    logger.warning("列扩宽失败 %s.%s（忽略）: %s", table, column, widen_exc)

            from app.database import SessionLocal

            bf_db = SessionLocal()
            try:
                backfilled = backfill_asset_ip_intervals(bf_db)
            finally:
                bf_db.close()
            if backfilled:
                logger.info("轻量迁移: 资产IP区间索引回填 %d 条资产", backfilled)
        except Exception as backfill_exc:  # noqa: BLE001
            logger.warning("资产IP区间索引迁移/回填失败（忽略）: %s", backfill_exc)

        # 资产模块 V7：department_assets 扩列、索引、种子与历史回填（幂等）
        try:
            _ensure_asset_v7_migrations(engine)
        except Exception as v7_exc:  # noqa: BLE001
            logger.warning("资产 V7 迁移失败（忽略继续）: %s", v7_exc)
    except Exception as exc:  # noqa: BLE001
        logger.warning("轻量迁移失败（忽略继续）: %s", exc)
    finally:
        if locked:
            try:
                cursor = lock_conn.cursor()
                cursor.execute("SELECT pg_advisory_unlock(77001)")
                cursor.close()
                lock_conn.commit()
            except Exception:  # noqa: BLE001
                pass
        lock_conn.close()
