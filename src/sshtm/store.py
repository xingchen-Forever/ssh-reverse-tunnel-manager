"""SQLite storage for tunnels (non-secret settings only).

The schema lives in the application's own data directory
(%LOCALAPPDATA%/sshtm/tunnels.sqlite3 on Windows, ~/.local/share/sshtm on POSIX) and is
separate from the reference Tk application's database. Secrets never touch SQLite.
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterator

from .config import GUI_AUTH_METHODS, HOST_KEY_POLICIES, TUNNEL_TYPES

SCHEMA_VERSION = 1

_COLUMNS: list[tuple[str, str]] = [
    ("id", "TEXT PRIMARY KEY"),
    ("name", "TEXT NOT NULL UNIQUE COLLATE NOCASE"),
    ("type", "TEXT NOT NULL DEFAULT 'remote'"),
    ("ssh_host", "TEXT NOT NULL"),
    ("ssh_port", "INTEGER"),
    ("username", "TEXT"),
    ("remote_host", "TEXT NOT NULL DEFAULT '127.0.0.1'"),
    ("remote_port", "INTEGER NOT NULL DEFAULT 0"),
    ("local_host", "TEXT NOT NULL DEFAULT '127.0.0.1'"),
    ("local_port", "INTEGER"),
    ("auth_method", "TEXT NOT NULL DEFAULT 'auto'"),
    ("key_file", "TEXT"),
    ("ssh_config_file", "TEXT"),
    ("host_key_policy", "TEXT NOT NULL DEFAULT 'strict'"),
    ("known_hosts_file", "TEXT"),
    ("proxy_jump", "TEXT"),
    ("keepalive_interval", "REAL NOT NULL DEFAULT 15.0"),
    ("enabled", "INTEGER NOT NULL DEFAULT 1"),
    ("created_at", "REAL NOT NULL DEFAULT 0"),
    ("updated_at", "REAL NOT NULL DEFAULT 0"),
]


class DuplicateNameError(ValueError):
    """A tunnel with the same name (case-insensitive) already exists."""


@dataclass(frozen=True)
class Tunnel:
    id: str
    name: str
    type: str
    ssh_host: str
    ssh_port: int | None
    username: str | None
    remote_host: str
    remote_port: int
    local_host: str
    local_port: int | None
    auth_method: str
    key_file: str | None
    ssh_config_file: str | None
    host_key_policy: str
    known_hosts_file: str | None
    proxy_jump: str | None
    keepalive_interval: float
    enabled: bool
    created_at: float = 0.0
    updated_at: float = 0.0

    def public_dict(self) -> dict[str, Any]:
        return asdict(self)


def default_data_dir() -> Path:
    """Directory for the database and state (honours SSHTM_GUI_DATA_DIR for tests/portable use)."""
    override = os.environ.get("SSHTM_GUI_DATA_DIR")
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "sshtm"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "sshtm"


# --------------------------------------------------------------------------- validation


def _text(payload: dict[str, Any], key: str, label: str, *, required: bool = False, default: str | None = None) -> str | None:
    raw = payload.get(key, default)
    if raw is None:
        raw = ""
    if not isinstance(raw, str):
        raise ValueError(f"“{label}”必须是文本。")
    value = raw.strip()
    if any(ord(ch) < 32 for ch in value):
        raise ValueError(f"“{label}”不能包含控制字符。")
    if required and not value:
        raise ValueError(f"请填写“{label}”。")
    if len(value) > 255:
        raise ValueError(f"“{label}”过长（最多 255 个字符）。")
    return value or None


def _port(payload: dict[str, Any], key: str, label: str, *, optional: bool = False, allow_zero: bool = False) -> int | None:
    raw = payload.get(key)
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        if optional:
            return None
        raise ValueError(f"请填写“{label}”。")
    if isinstance(raw, bool):
        raise ValueError(f"“{label}”必须是数字端口号。")
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw.isdigit():
            raise ValueError(f"“{label}”必须是数字端口号。")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"“{label}”必须是数字端口号。") from exc
    low = 0 if allow_zero else 1
    if not low <= value <= 65535:
        raise ValueError(f"“{label}”必须在 {low} 到 65535 之间。")
    return value


def parse_tunnel(payload: object, tunnel_id: str, *, now: float = 0.0, allow_zero_remote_port: bool = False) -> Tunnel:
    """Validate user input (dict of raw form values) into a Tunnel. Raises ValueError with a user-facing message."""
    if not isinstance(payload, dict):
        raise ValueError("隧道信息格式无效。")
    name = _text(payload, "name", "隧道名称", required=True)
    assert name is not None
    type_ = (_text(payload, "type", "转发类型", default="remote") or "remote").lower()
    if type_ not in TUNNEL_TYPES:
        raise ValueError("转发类型只能是“远程转发（-R）”“本地转发（-L）”或“动态代理（-D）”。")
    ssh_host = _text(payload, "ssh_host", "SSH 服务器", required=True)
    assert ssh_host is not None
    if any(ch.isspace() for ch in ssh_host):
        raise ValueError("“SSH 服务器”不能包含空格。")
    ssh_port = _port(payload, "ssh_port", "SSH 端口", optional=True)
    username = _text(payload, "username", "SSH 用户名")
    if username and any(ch.isspace() for ch in username):
        raise ValueError("“SSH 用户名”不能包含空格。")
    auth_method = (_text(payload, "auth_method", "认证方式", default="auto") or "auto").lower()
    if auth_method not in GUI_AUTH_METHODS:
        raise ValueError("请选择有效的认证方式。")
    key_file = _text(payload, "key_file", "私钥文件")
    if auth_method == "key" and not key_file:
        raise ValueError("使用私钥认证时必须选择私钥文件。")
    ssh_config_file = _text(payload, "ssh_config_file", "SSH 配置文件")
    policy = (_text(payload, "host_key_policy", "主机密钥策略", default="strict") or "strict").lower()
    if policy not in HOST_KEY_POLICIES:
        raise ValueError("请选择有效的主机密钥校验策略。")
    known_hosts_file = _text(payload, "known_hosts_file", "known_hosts 文件")
    proxy_jump = _text(payload, "proxy_jump", "跳板机")
    if proxy_jump and "," in proxy_jump and any(not part.strip() for part in proxy_jump.split(",")):
        raise ValueError("“跳板机”格式无效：多个跳板请用逗号分隔，例如 jump@bastion:2222。")
    keepalive_raw = payload.get("keepalive_interval", 15.0)
    try:
        if isinstance(keepalive_raw, bool):
            raise ValueError
        keepalive = float(keepalive_raw if keepalive_raw not in (None, "") else 15.0)
    except (TypeError, ValueError) as exc:
        raise ValueError("“保活间隔”必须是数字（秒）。") from exc
    if not 0 <= keepalive <= 3600:
        raise ValueError("“保活间隔”必须在 0 到 3600 秒之间（0 表示关闭保活）。")

    remote_host = _text(payload, "remote_host", "监听地址（远端）", default="127.0.0.1") or "127.0.0.1"
    local_host = _text(payload, "local_host", "目标地址（本机）", default="127.0.0.1") or "127.0.0.1"
    for host, label in ((remote_host, "监听地址（远端）"), (local_host, "目标地址（本机）")):
        if any(ch.isspace() for ch in host):
            raise ValueError(f"“{label}”不能包含空格。")
    if type_ == "remote":
        remote_port = _port(payload, "remote_port", "远程监听端口", allow_zero=allow_zero_remote_port)
        assert remote_port is not None
        local_port = _port(payload, "local_port", "本地目标端口")
        assert local_port is not None
        if remote_host == "*":
            remote_host = ""
    elif type_ == "local":
        remote_host = "127.0.0.1"
        remote_port = _port(payload, "remote_port", "本地监听端口")
        assert remote_port is not None
        local_host = _text(payload, "local_host", "目标地址（远端）", required=True) or local_host
        local_port = _port(payload, "local_port", "目标端口（远端）")
        assert local_port is not None
    else:  # dynamic
        remote_host = _text(payload, "remote_host", "监听地址", default="127.0.0.1") or "127.0.0.1"
        remote_port = _port(payload, "remote_port", "监听端口")
        assert remote_port is not None
        local_host = ""
        local_port = None

    enabled_raw = payload.get("enabled", True)
    enabled = bool(enabled_raw) if isinstance(enabled_raw, bool) else str(enabled_raw).strip().lower() not in ("0", "false", "no", "off")
    return Tunnel(
        id=tunnel_id,
        name=name,
        type=type_,
        ssh_host=ssh_host,
        ssh_port=ssh_port,
        username=username,
        remote_host=remote_host,
        remote_port=remote_port,
        local_host=local_host,
        local_port=local_port,
        auth_method=auth_method,
        key_file=key_file,
        ssh_config_file=ssh_config_file,
        host_key_policy=policy,
        known_hosts_file=known_hosts_file,
        proxy_jump=proxy_jump,
        keepalive_interval=keepalive,
        enabled=enabled,
        created_at=now,
        updated_at=now,
    )


class TunnelStore:
    """SQLite-backed tunnel settings store (thread-safe: one connection per operation)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            try:
                self.path.parent.chmod(0o700)
            except OSError:
                pass
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as conn:
            existing = {row["name"] for row in conn.execute("PRAGMA table_info(tunnels)")}
            if not existing:
                cols = ", ".join(f"{name} {ddl}" for name, ddl in _COLUMNS)
                conn.execute(f"CREATE TABLE tunnels ({cols})")
            else:
                # Forward-compatible migrations for databases created by earlier builds.
                defaults = {
                    "type": " DEFAULT 'remote'",
                    "remote_host": " DEFAULT '127.0.0.1'",
                    "local_host": " DEFAULT '127.0.0.1'",
                    "remote_port": " DEFAULT 0",
                    "auth_method": " DEFAULT 'auto'",
                    "host_key_policy": " DEFAULT 'strict'",
                    "keepalive_interval": " DEFAULT 15.0",
                    "enabled": " DEFAULT 1",
                    "created_at": " DEFAULT 0",
                    "updated_at": " DEFAULT 0",
                }
                for name, ddl in _COLUMNS:
                    if name not in existing:
                        base_type = ddl.split()[0]
                        conn.execute(f"ALTER TABLE tunnels ADD COLUMN {name} {base_type}{defaults.get(name, '')}")
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        if os.name == "posix":
            try:
                self.path.chmod(0o600)
            except OSError:
                pass

    @staticmethod
    def _from_row(row: sqlite3.Row) -> Tunnel:
        return Tunnel(
            id=row["id"],
            name=row["name"],
            type=row["type"] or "remote",
            ssh_host=row["ssh_host"],
            ssh_port=row["ssh_port"],
            username=row["username"],
            remote_host=row["remote_host"],
            remote_port=row["remote_port"],
            local_host=row["local_host"],
            local_port=row["local_port"],
            auth_method=row["auth_method"] or "auto",
            key_file=row["key_file"],
            ssh_config_file=row["ssh_config_file"],
            host_key_policy=row["host_key_policy"] or "strict",
            known_hosts_file=row["known_hosts_file"],
            proxy_jump=row["proxy_jump"],
            keepalive_interval=float(row["keepalive_interval"] if row["keepalive_interval"] is not None else 15.0),
            enabled=bool(row["enabled"]) if row["enabled"] is not None else True,
            created_at=float(row["created_at"] or 0.0),
            updated_at=float(row["updated_at"] or 0.0),
        )

    def list_tunnels(self) -> list[Tunnel]:
        with self._connection() as conn:
            rows = conn.execute("SELECT * FROM tunnels ORDER BY created_at ASC, name COLLATE NOCASE ASC").fetchall()
        return [self._from_row(r) for r in rows]

    def get_tunnel(self, tunnel_id: str) -> Tunnel | None:
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM tunnels WHERE id = ?", (tunnel_id,)).fetchone()
        return self._from_row(row) if row else None

    def add_tunnel(self, tunnel: Tunnel) -> None:
        cols = [name for name, _ in _COLUMNS if name != "created_at" and name != "updated_at"]
        values = [getattr(tunnel, c) for c in cols]
        values = [int(v) if isinstance(v, bool) else v for v in values]
        placeholders = ", ".join("?" for _ in cols)
        try:
            with self._connection() as conn:
                conn.execute(f"INSERT INTO tunnels ({', '.join(cols)}, created_at, updated_at) VALUES ({placeholders}, ?, ?)", (*values, tunnel.created_at or _now(), tunnel.updated_at or _now()))
        except sqlite3.IntegrityError as exc:
            raise DuplicateNameError(f"已存在名为“{tunnel.name}”的隧道，请换一个名称。") from exc

    def update_tunnel(self, tunnel: Tunnel) -> bool:
        cols = [name for name, _ in _COLUMNS if name not in ("id", "created_at", "updated_at")]
        assignments = ", ".join(f"{c} = ?" for c in cols)
        values = [int(getattr(tunnel, c)) if isinstance(getattr(tunnel, c), bool) else getattr(tunnel, c) for c in cols]
        try:
            with self._connection() as conn:
                cur = conn.execute(f"UPDATE tunnels SET {assignments}, updated_at = ? WHERE id = ?", (*values, _now(), tunnel.id))
                return cur.rowcount > 0
        except sqlite3.IntegrityError as exc:
            raise DuplicateNameError(f"已存在名为“{tunnel.name}”的隧道，请换一个名称。") from exc

    def set_enabled(self, tunnel_id: str, enabled: bool) -> bool:
        with self._connection() as conn:
            cur = conn.execute("UPDATE tunnels SET enabled = ?, updated_at = ? WHERE id = ?", (int(enabled), _now(), tunnel_id))
            return cur.rowcount > 0

    def delete_tunnel(self, tunnel_id: str) -> bool:
        with self._connection() as conn:
            cur = conn.execute("DELETE FROM tunnels WHERE id = ?", (tunnel_id,))
            return cur.rowcount > 0

    def delete_tunnels(self, ids: list[str]) -> int:
        if not ids:
            return 0
        marks = ", ".join("?" for _ in ids)
        with self._connection() as conn:
            cur = conn.execute(f"DELETE FROM tunnels WHERE id IN ({marks})", tuple(ids))
            return cur.rowcount


def _now() -> float:
    import time

    return time.time()


# --------------------------------------------------------------------------- settings


@dataclass
class GuiSettings:
    """Application preferences persisted next to the database (non-secret)."""

    reconnect_min_delay: float = 1.0
    reconnect_max_delay: float = 30.0
    reconnect_factor: float = 2.0
    reconnect_jitter: float = 0.2
    stable_after: float = 8.0
    theme: str = "light"
    accent: str = "#5E6AD2"
    close_to_tray: bool = False
    autostart: bool = False

    def validate(self) -> None:
        if not 0.1 <= self.reconnect_min_delay <= 600:
            raise ValueError("初始重连间隔必须在 0.1 到 600 秒之间。")
        if not 0.1 <= self.reconnect_max_delay <= 3600:
            raise ValueError("最大重连间隔必须在 0.1 到 3600 秒之间。")
        if self.reconnect_max_delay < self.reconnect_min_delay:
            raise ValueError("最大重连间隔不能小于初始重连间隔。")
        if not 1.0 <= self.reconnect_factor <= 10.0:
            raise ValueError("退避倍数必须在 1 到 10 之间。")
        if not 0.0 <= self.reconnect_jitter <= 0.9:
            raise ValueError("抖动比例必须在 0 到 0.9 之间。")
        if not 0.0 <= self.stable_after <= 3600:
            raise ValueError("稳定判定时间必须在 0 到 3600 秒之间。")
        if self.theme not in ("light", "dark"):
            raise ValueError("主题只能是浅色或深色。")
        if not (
            isinstance(self.accent, str)
            and len(self.accent) == 7
            and self.accent.startswith("#")
            and all(ch in "0123456789abcdefABCDEF" for ch in self.accent[1:])
        ):
            raise ValueError("强调色必须是 #RRGGBB 格式。")


class SettingsStore:
    """JSON settings file (tolerates missing/corrupt files by falling back to defaults)."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def load(self) -> GuiSettings:
        settings = GuiSettings()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return settings
        if not isinstance(raw, dict):
            return settings
        for name in settings.__dataclass_fields__:
            if name in raw and raw[name] is not None:
                try:
                    setattr(settings, name, raw[name] if name in ("theme", "accent", "close_to_tray", "autostart") else float(raw[name]))
                except (TypeError, ValueError):
                    pass
        try:
            settings.validate()
        except ValueError:
            return GuiSettings()
        return settings

    def save(self, settings: GuiSettings) -> None:
        settings.validate()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(asdict(settings), ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)


def check_tunnel_input(payload: object) -> tuple[dict[str, str], bool]:
    """Field-level validation used by the dialog before calling the service.

    Returns (errors_by_field, ok). The service performs the authoritative validation again.
    """
    errors: dict[str, str] = {}
    if not isinstance(payload, dict):
        return {"name": "隧道信息格式无效。"}, False
    text = lambda k: str(payload.get(k) or "").strip()
    if not text("name"):
        errors["name"] = "请填写隧道名称。"
    elif len(text("name")) > 60:
        errors["name"] = "名称最多 60 个字符。"
    if not text("ssh_host"):
        errors["ssh_host"] = "请填写服务器地址或 ssh_config 别名。"
    port = text("ssh_port")
    if port and not (port.isdigit() and 1 <= int(port) <= 65535):
        errors["ssh_port"] = "端口应为 1–65535 的整数。"
    kind = text("type") or "remote"
    remote_port = text("remote_port")
    if not remote_port:
        errors["remote_port"] = "请填写监听端口。"
    elif not (remote_port.isdigit() and 1 <= int(remote_port) <= 65535):
        errors["remote_port"] = "端口应为 1–65535 的整数。"
    if kind != "dynamic":
        local_port = text("local_port")
        if not local_port:
            errors["local_port"] = "请填写目标端口。"
        elif not (local_port.isdigit() and 1 <= int(local_port) <= 65535):
            errors["local_port"] = "端口应为 1–65535 的整数。"
        if not text("local_host"):
            errors["local_host"] = "请填写目标地址。"
    if not text("remote_host"):
        errors["remote_host"] = "请填写监听地址。"
    keepalive = text("keepalive_interval") or "15"
    try:
        value = float(keepalive)
        if not 0 <= value <= 3600:
            errors["keepalive_interval"] = "保活间隔应在 0–3600 秒之间。"
    except ValueError:
        errors["keepalive_interval"] = "保活间隔必须是数字。"
    auth = text("auth_method") or "auto"
    if auth == "key" and not text("key_file"):
        errors["key_file"] = "请选择私钥文件。"
    return errors, not errors
