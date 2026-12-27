"""Config persistence (comment-preserving TOML via tomlkit) and small atomic-file helpers."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

import tomlkit
from tomlkit import TOMLDocument
from tomlkit.items import Table

from .config import (
    Config,
    DaemonConfig,
    ServerConfig,
    TunnelConfig,
    daemon_to_dict,
    server_to_dict,
    tunnel_to_dict,
)
from .errors import ConfigError


def write_text_atomic(path: Path, text: str) -> None:
    """Write UTF-8 text via a temp file in the same directory + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_json_atomic(path: Path, data: Any) -> None:
    write_text_atomic(path, json.dumps(data, ensure_ascii=False, indent=2))


def read_json(path: Path) -> Any | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _is_aot(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(x, dict) for x in value)


def _sync_table(doc: TOMLDocument, name: str, target: dict[str, Any] | None) -> None:
    """Replace the root key `name` with a fresh table built from `target` (None removes it)."""
    if target is None or not target:
        if name in doc:
            del doc[name]
        return
    table = tomlkit.table()
    for k, v in target.items():
        table[k] = v
    doc[name] = table


def render_config(config: Config, existing_text: str | None = None) -> str:
    """Serialise `config` to TOML.

    When existing_text is given, comments attached to unchanged tables/keys are kept:
    we only touch keys whose values changed and add/remove tables that appeared/disappeared.
    """
    if existing_text:
        try:
            doc = tomlkit.parse(existing_text)
        except Exception:
            doc = tomlkit.document()
    else:
        doc = tomlkit.document()

    # --- daemon ---
    dtarget = daemon_to_dict(config.daemon)
    if dtarget:
        if "daemon" not in doc or not isinstance(doc.get("daemon"), Table):
            doc["daemon"] = tomlkit.table()
        dtab = doc["daemon"]
        assert isinstance(dtab, Table)
        for k, v in dtarget.items():
            if k not in dtab or dtab.unwrap().get(k) != v:
                dtab[k] = v
        for k in list(dtab.keys()):
            if k not in dtarget:
                del dtab[k]
    elif "daemon" in doc:
        del doc["daemon"]

    # --- servers ---
    for section, model, to_dict in (("servers", config.servers, server_to_dict), ("tunnels", config.tunnels, tunnel_to_dict)):
        if section not in doc or not isinstance(doc.get(section), Table):
            if model:
                doc[section] = tomlkit.table()
            else:
                continue
        parent = doc[section]
        assert isinstance(parent, Table)
        for k in list(parent.keys()):
            if k not in model:
                del parent[k]
        for entity_id, entity in model.items():
            target = to_dict(entity)
            existing = parent.get(entity_id)
            if existing is None or not isinstance(existing, Table):
                parent[entity_id] = target
                continue
            current = existing.unwrap()
            for k, v in target.items():
                if k not in current or current.get(k) != v:
                    existing[k] = v
            for k in list(existing.keys()):
                if k not in target:
                    del existing[k]
    return doc.as_string()


def write_config(path: Path, config: Config) -> None:
    existing: str | None = None
    try:
        if path.is_file():
            existing = path.read_text(encoding="utf-8")
    except OSError:
        existing = None
    try:
        text = render_config(config, existing)
    except Exception as exc:  # pragma: no cover - defensive
        raise ConfigError(f"序列化配置失败：{exc}") from exc
    try:
        write_text_atomic(path, text)
    except OSError as exc:
        raise ConfigError(f"写入配置文件 {path} 失败：{exc}") from exc


SAMPLE_CONFIG = """# sshtm 配置文件（TOML）
# 字段说明见 docs/configuration.md；修改后如守护进程正在运行，请执行 `sshtm restart`。
# 敏感信息建议用 *_env / *_file 引用，不要直接写入明文。

[daemon]
# 本地控制接口（只允许回环地址）
host = "127.0.0.1"
port = 17321
log_level = "info"            # debug / info / warning / error
reconnect_min_delay = 1.0     # 重连首次等待（秒）
reconnect_max_delay = 30.0    # 重连最大等待（秒）
reconnect_factor = 2.0        # 退避倍数
reconnect_jitter = 0.2        # 抖动比例（±20%）
stable_after = 10.0           # 连接稳定超过该秒数后，下次断线重新从最小退避开始

# ---- 服务端（SSH 跳板/中转主机）示例：取消注释后使用 ----
# [servers.vps]
# host = "203.0.113.10"
# port = 22
# user = "tunnel"
# host_key_policy = "accept-new"   # strict（默认，校验 known_hosts）/ accept-new（首次信任并记录指纹）/ insecure（不校验，不推荐）
# key_files = ["~/.ssh/id_ed25519"]
# passphrase_env = "VPS_KEY_PASSPHRASE"   # 私钥有口令时使用
# # 也可以使用密码：password_env = "VPS_SSH_PASSWORD"，或 password_file = "secrets/vps.pass"
# keepalive_interval = 15.0
# keepalive_count_max = 3
# connect_timeout = 15.0

# ---- 隧道示例：取消注释后使用 ----
# [tunnels.web]
# server = "vps"
# type = "remote"              # remote（ssh -R）/ local（ssh -L）/ dynamic（ssh -D，SOCKS5）
# listen_host = "0.0.0.0"      # remote 为空字符串时由服务端决定；实际绑定地址受服务端 GatewayPorts 策略影响
# listen_port = 8080
# target_host = "127.0.0.1"
# target_port = 8000
# enabled = true

# [tunnels.ssh-local]
# server = "vps"
# type = "local"
# listen_host = "127.0.0.1"
# listen_port = 2222
# target_host = "10.0.0.5"
# target_port = 22

# [tunnels.socks]
# server = "vps"
# type = "dynamic"
# listen_host = "127.0.0.1"
# listen_port = 1080
"""


def render_sample_config() -> str:
    """Sample config text, validated to be parseable."""
    Config().validate()
    return SAMPLE_CONFIG
