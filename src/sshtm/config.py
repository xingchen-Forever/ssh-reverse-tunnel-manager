"""Configuration data model.

Plain dataclasses with strict validation. Values are normalised (ports, paths,
timeouts) so that the rest of the program never re-interprets raw input.
"""

from __future__ import annotations

import os
import re
import socket
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, get_args, get_origin

from .errors import ConfigError

TUNNEL_TYPES = ("remote", "local", "dynamic")
HOST_KEY_POLICIES = ("strict", "accept-new", "insecure")
AUTH_METHODS = ("agent", "publickey", "password", "keyboard-interactive", "gssapi")
# GUI authentication methods (the dialog offers these four; config.py also keeps the
# low-level method names above for CLI/advanced use).
GUI_AUTH_METHODS = ("auto", "agent", "key", "password")
LOG_LEVELS = ("debug", "info", "warning", "error")

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
# Credential names must never be usable as values; used for redaction.
_SECRET_FIELD_NAMES = frozenset({"password", "passphrase"})

DEFAULT_DAEMON_HOST = "127.0.0.1"
DEFAULT_DAEMON_PORT = 17321
DEFAULT_SSH_PORT = 22


# --------------------------------------------------------------------------- helpers


def validate_id(value: Any, kind: str) -> str:
    if not isinstance(value, str) or not _ID_RE.match(value):
        raise ConfigError(
            f"{kind} ID 非法：{value!r}；只允许字母、数字、下划线、点和短横线，以字母或数字开头，最长 64 个字符"
        )
    return value


def validate_port(value: Any, what: str, *, allow_zero: bool = False) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{what} 必须是整数端口号，收到 {value!r}")
    low = 0 if allow_zero else 1
    if not low <= value <= 65535:
        raise ConfigError(f"{what} 超出端口范围 {low}-65535：{value}")
    return value


def validate_host(value: Any, what: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{what} 必须是字符串，收到 {value!r}")
    v = value.strip()
    if not v:
        if allow_empty:
            return ""
        raise ConfigError(f"{what} 不能为空")
    if any(ch.isspace() for ch in v) or any(ord(ch) < 32 for ch in v):
        raise ConfigError(f"{what} 不能包含空白或控制字符：{value!r}")
    if len(v) > 255:
        raise ConfigError(f"{what} 过长（>255）")
    return v


def validate_host_or_ip(value: Any, what: str) -> str:
    v = validate_host(value, what)
    # IPv6 literal without brackets (bracketed form is accepted by callers stripping []).
    return v


def validate_positive_float(value: Any, what: str, *, maximum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{what} 必须是数字，收到 {value!r}")
    v = float(value)
    if not (v > 0) or v != v or v == float("inf"):
        raise ConfigError(f"{what} 必须是正数：{value!r}")
    if maximum is not None and v > maximum:
        raise ConfigError(f"{what} 不能超过 {maximum}：{value!r}")
    return v


def validate_nonneg_float(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{what} 必须是数字，收到 {value!r}")
    v = float(value)
    if v < 0 or v != v or v == float("inf"):
        raise ConfigError(f"{what} 必须是非负数：{value!r}")
    return v


def validate_nonneg_int(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{what} 必须是整数，收到 {value!r}")
    if value < 0:
        raise ConfigError(f"{what} 必须是非负整数：{value!r}")
    return value


def _check_str_list(value: Any, what: str) -> list[str]:
    if not isinstance(value, (list, tuple)):
        raise ConfigError(f"{what} 必须是字符串列表")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ConfigError(f"{what} 的元素必须是非空字符串，收到 {item!r}")
        out.append(item)
    return out


def _check_optional_str(value: Any, what: str, *, allow_empty: bool = False) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(f"{what} 必须是字符串，收到 {value!r}")
    if not allow_empty and value == "":
        return None
    return value


def _check_optional_str_list(value: Any, what: str) -> list[str] | None:
    if value is None:
        return None
    return _check_str_list(value, what)


# --------------------------------------------------------------------------- data model


@dataclass
class DaemonConfig:
    host: str = DEFAULT_DAEMON_HOST
    port: int = DEFAULT_DAEMON_PORT
    log_level: str = "info"
    reconnect_min_delay: float = 1.0
    reconnect_max_delay: float = 30.0
    reconnect_factor: float = 2.0
    reconnect_jitter: float = 0.2
    stable_after: float = 10.0

    def validate(self) -> "DaemonConfig":
        self.host = validate_host(self.host, "daemon.host")
        if self.host not in ("127.0.0.1", "localhost", "::1"):
            raise ConfigError("daemon.host 只允许回环地址（127.0.0.1 / localhost / ::1），控制接口不应暴露到网络")
        self.port = validate_port(self.port, "daemon.port")
        if self.log_level not in LOG_LEVELS:
            raise ConfigError(f"daemon.log_level 必须是 {LOG_LEVELS} 之一，收到 {self.log_level!r}")
        self.reconnect_min_delay = validate_positive_float(self.reconnect_min_delay, "daemon.reconnect_min_delay")
        self.reconnect_max_delay = validate_positive_float(self.reconnect_max_delay, "daemon.reconnect_max_delay")
        if self.reconnect_max_delay < self.reconnect_min_delay:
            raise ConfigError("daemon.reconnect_max_delay 不能小于 daemon.reconnect_min_delay")
        self.reconnect_factor = validate_positive_float(self.reconnect_factor, "daemon.reconnect_factor")
        if self.reconnect_factor < 1.0:
            raise ConfigError("daemon.reconnect_factor 必须 >= 1.0")
        self.reconnect_jitter = validate_nonneg_float(self.reconnect_jitter, "daemon.reconnect_jitter")
        if self.reconnect_jitter > 1.0:
            raise ConfigError("daemon.reconnect_jitter 必须在 0.0-1.0 之间")
        self.stable_after = validate_nonneg_float(self.stable_after, "daemon.stable_after")
        return self


@dataclass
class ServerConfig:
    """How to reach and authenticate to one SSH server (the "jump host" of reverse tunnels)."""

    host: str
    # port/user omitted in config = "not set" (None) so ssh_config values can apply;
    # effective defaults (22, current user) are resolved when building connection options.
    port: int | None = None
    user: str | None = None
    # --- credentials ---
    password: str | None = None
    password_env: str | None = None
    password_file: str | None = None
    key_files: list[str] = field(default_factory=list)
    certificate_files: list[str] = field(default_factory=list)
    passphrase: str | None = None
    passphrase_env: str | None = None
    passphrase_file: str | None = None
    # --- authentication method toggles ---
    use_agent: bool = True
    agent_path: str | None = None
    use_default_keys: bool = True
    identities_only: bool = False
    preferred_auth: list[str] | None = None
    # GUI "密码" method: password only, never fall back to agent/keys.
    password_only: bool = False
    gssapi: bool = False
    gss_host: str | None = None
    pkcs11_provider: str | None = None
    pkcs11_pin: str | None = None
    # --- ssh_config / proxy ---
    ssh_config: list[str] | None = None
    proxy_jump: str | None = None
    proxy_command: str | list[str] | None = None
    # --- host key policy ---
    host_key_policy: str = "strict"
    known_hosts: str | None = None
    host_key_alias: str | None = None
    # --- timeouts / keepalive ---
    connect_timeout: float = 15.0
    keepalive_interval: float = 15.0
    keepalive_count_max: int = 3
    tcp_keepalive: bool = True
    # --- algorithm overrides (OpenSSH-style names accepted) ---
    kex_algs: list[str] | None = None
    encryption_algs: list[str] | None = None
    mac_algs: list[str] | None = None
    server_host_key_algs: list[str] | None = None
    # --- misc ---
    description: str | None = None

    def validate(self) -> "ServerConfig":
        self.host = validate_host(self.host, "server.host")
        if self.port is not None:
            self.port = validate_port(self.port, "server.port")
        if self.user is not None:
            if not isinstance(self.user, str) or not self.user.strip() or any(ch.isspace() for ch in self.user):
                raise ConfigError(f"server.user 非法：{self.user!r}")
            self.user = self.user.strip()
        for name in ("password", "passphrase"):
            val = getattr(self, name)
            if val is not None and not isinstance(val, str):
                raise ConfigError(f"server.{name} 必须是字符串")
        for name in ("password_env", "passphrase_env"):
            val = getattr(self, name)
            if val is not None and (not isinstance(val, str) or not val.strip()):
                raise ConfigError(f"server.{name} 必须是非空环境变量名")
        for name in ("password_file", "passphrase_file", "agent_path", "known_hosts", "host_key_alias", "gss_host", "pkcs11_provider", "pkcs11_pin", "proxy_jump", "description"):
            val = getattr(self, name)
            if val is not None and not isinstance(val, str):
                raise ConfigError(f"server.{name} 必须是字符串")
            if isinstance(val, str) and val == "":
                setattr(self, name, None)
        for name in ("password_file", "passphrase_file"):
            val = getattr(self, name)
            if val is not None:
                expanded = os.path.expanduser(os.path.expandvars(val))
                setattr(self, name, expanded)
        self.key_files = _check_str_list(self.key_files, "server.key_files")
        self.certificate_files = _check_str_list(self.certificate_files, "server.certificate_files")
        for name in ("use_agent", "use_default_keys", "identities_only", "password_only", "gssapi", "tcp_keepalive"):
            if not isinstance(getattr(self, name), bool):
                raise ConfigError(f"server.{name} 必须是布尔值")
        self.preferred_auth = _check_optional_str_list(self.preferred_auth, "server.preferred_auth")
        if self.preferred_auth is not None:
            bad = [m for m in self.preferred_auth if m not in AUTH_METHODS]
            if bad:
                raise ConfigError(f"server.preferred_auth 含未知方法 {bad}；允许值：{list(AUTH_METHODS)}")
        self.ssh_config = _check_optional_str_list(self.ssh_config, "server.ssh_config")
        for name in ("kex_algs", "encryption_algs", "mac_algs", "server_host_key_algs"):
            setattr(self, name, _check_optional_str_list(getattr(self, name), f"server.{name}"))
        if self.proxy_command is not None:
            if isinstance(self.proxy_command, str):
                if not self.proxy_command.strip():
                    self.proxy_command = None
            elif isinstance(self.proxy_command, (list, tuple)):
                self.proxy_command = _check_str_list(self.proxy_command, "server.proxy_command")
            else:
                raise ConfigError("server.proxy_command 必须是字符串或字符串列表")
        if self.host_key_policy not in HOST_KEY_POLICIES:
            raise ConfigError(f"server.host_key_policy 必须是 {list(HOST_KEY_POLICIES)} 之一，收到 {self.host_key_policy!r}")
        self.connect_timeout = validate_positive_float(self.connect_timeout, "server.connect_timeout")
        self.keepalive_interval = validate_nonneg_float(self.keepalive_interval, "server.keepalive_interval")
        self.keepalive_count_max = validate_nonneg_int(self.keepalive_count_max, "server.keepalive_count_max")
        return self

    @property
    def effective_port(self) -> int:
        """Configured port or the SSH default (ssh_config Port may still override when None)."""
        return self.port if self.port is not None else DEFAULT_SSH_PORT

    # Secrets must never leak through repr/str (logs, error messages, snapshots).
    def __repr__(self) -> str:  # pragma: no cover - defensive
        return f"ServerConfig(host={self.host!r}, port={self.port!r}, user={self.user!r}, ...)"

    __str__ = __repr__


@dataclass
class TunnelConfig:
    server: str
    type: str = "remote"
    listen_host: str = ""
    listen_port: int = 0
    target_host: str | None = None
    target_port: int | None = None
    enabled: bool = True
    description: str | None = None

    def validate(self) -> "TunnelConfig":
        self.server = validate_id(self.server, "tunnel.server")
        if self.type not in TUNNEL_TYPES:
            raise ConfigError(f"tunnel.type 必须是 {list(TUNNEL_TYPES)} 之一，收到 {self.type!r}")
        self.listen_port = validate_port(self.listen_port, "tunnel.listen_port", allow_zero=True)
        if self.type == "dynamic":
            if self.listen_host == "" or self.listen_host is None:
                self.listen_host = "127.0.0.1"
            self.listen_host = validate_host(self.listen_host, "tunnel.listen_host")
            if self.target_host not in (None, "") or self.target_port is not None:
                raise ConfigError("dynamic 类型的隧道不能设置 target_host / target_port")
            self.target_host = None
            self.target_port = None
        else:
            if self.listen_host is None or self.listen_host == "":
                self.listen_host = "" if self.type == "remote" else "127.0.0.1"
            if self.type == "remote":
                # remote: "" (or "*") asks the server to bind all interfaces (sshd GatewayPorts policy applies).
                self.listen_host = validate_host(self.listen_host, "tunnel.listen_host", allow_empty=True)
            else:
                # local: this client opens the listener itself, so an explicit address is required.
                self.listen_host = validate_host(self.listen_host, "tunnel.listen_host")
            self.target_host = validate_host(self.target_host, "tunnel.target_host")
            if self.target_port is None:
                raise ConfigError("remote/local 类型的隧道必须指定 target_port")
            self.target_port = validate_port(self.target_port, "tunnel.target_port")
        if not isinstance(self.enabled, bool):
            raise ConfigError("tunnel.enabled 必须是布尔值")
        if self.description is not None and not isinstance(self.description, str):
            raise ConfigError("tunnel.description 必须是字符串")
        return self

    def describe(self) -> str:
        """Human readable forwarding rule without credentials."""
        if self.type == "dynamic":
            return f"local socks5 {self.listen_host}:{self.listen_port}"
        return f"{self.type} {self.listen_host or '*'}:{self.listen_port} -> {self.target_host}:{self.target_port}"


@dataclass
class Config:
    daemon: DaemonConfig = field(default_factory=DaemonConfig)
    servers: dict[str, ServerConfig] = field(default_factory=dict)
    tunnels: dict[str, TunnelConfig] = field(default_factory=dict)

    def validate(self) -> "Config":
        if not isinstance(self.daemon, DaemonConfig):
            raise ConfigError("daemon 必须是表")
        self.daemon.validate()
        seen_ids: set[str] = set()
        for sid, srv in self.servers.items():
            validate_id(sid, "server")
            if sid.lower() in seen_ids:
                raise ConfigError(f"ID 冲突（不区分大小写）：{sid}")
            seen_ids.add(sid.lower())
            if not isinstance(srv, ServerConfig):
                raise ConfigError(f"servers.{sid} 必须是表")
            srv.validate()
        tunnel_ids: set[str] = set()
        for tid, tun in self.tunnels.items():
            validate_id(tid, "tunnel")
            if tid.lower() in tunnel_ids:
                raise ConfigError(f"ID 冲突（不区分大小写）：{tid}")
            tunnel_ids.add(tid.lower())
            if not isinstance(tun, TunnelConfig):
                raise ConfigError(f"tunnels.{tid} 必须是表")
            tun.validate()
            if tun.server not in self.servers:
                raise ConfigError(f"tunnels.{tid} 引用了不存在的服务端 {tun.server!r}")
        return self

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_public_dict(self) -> dict[str, Any]:
        """Dictionary safe for display/export: secrets replaced by presence markers."""
        d = self.to_dict()
        for srv in d.get("servers", {}).values():
            for name in _SECRET_FIELD_NAMES:
                if srv.get(name) is not None:
                    srv[name] = "***"
            if srv.get("pkcs11_pin"):
                srv["pkcs11_pin"] = "***"
        return d


# --------------------------------------------------------------------------- (de)serialisation


def daemon_from_dict(data: Any) -> DaemonConfig:
    if not isinstance(data, dict):
        raise ConfigError("[daemon] 必须是表")
    return _fill_dataclass(DaemonConfig, data, "daemon")


def server_from_dict(sid: str, data: Any) -> ServerConfig:
    if not isinstance(data, dict):
        raise ConfigError(f"servers.{sid} 必须是表")
    return _fill_dataclass(ServerConfig, data, f"servers.{sid}")


def tunnel_from_dict(tid: str, data: Any) -> TunnelConfig:
    if not isinstance(data, dict):
        raise ConfigError(f"tunnels.{tid} 必须是表")
    return _fill_dataclass(TunnelConfig, data, f"tunnels.{tid}")


def _fill_dataclass(cls: type, data: dict[str, Any], where: str):
    names = {f.name: f for f in fields(cls)}
    unknown = sorted(set(data) - set(names))
    if unknown:
        raise ConfigError(f"{where} 含未知字段：{', '.join(unknown)}")
    kwargs: dict[str, Any] = {name: data[name] for name in names if name in data}
    try:
        return cls(**kwargs)
    except TypeError as exc:  # missing required field
        raise ConfigError(f"{where} 字段错误：{exc}") from exc


def config_from_dict(data: Any) -> Config:
    if not isinstance(data, dict):
        raise ConfigError("配置根必须是表")
    allowed = {"daemon", "servers", "tunnels"}
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise ConfigError(f"配置根含未知表：{', '.join(unknown)}（只允许 daemon / servers / tunnels）")
    daemon = daemon_from_dict(data.get("daemon", {}))
    servers_raw = data.get("servers", {})
    tunnels_raw = data.get("tunnels", {})
    if not isinstance(servers_raw, dict):
        raise ConfigError("[servers] 必须是表")
    if not isinstance(tunnels_raw, dict):
        raise ConfigError("[tunnels] 必须是表")
    servers = {str(k): server_from_dict(str(k), v) for k, v in servers_raw.items()}
    tunnels = {str(k): tunnel_from_dict(str(k), v) for k, v in tunnels_raw.items()}
    return Config(daemon=daemon, servers=servers, tunnels=tunnels).validate()


def server_to_dict(srv: ServerConfig, *, include_defaults: bool = False) -> dict[str, Any]:
    """Serialise a server.

    By default fields equal to their default are omitted (keeps TOML concise). port and
    user default to None ("unset", so ssh_config values apply); an explicit port 22 is
    preserved because it overrides ssh_config.
    """
    out: dict[str, Any] = {}
    defaults = ServerConfig(host=srv.host)
    for f in fields(ServerConfig):
        val = getattr(srv, f.name)
        if not include_defaults and val == getattr(defaults, f.name):
            continue
        out[f.name] = val
    ordered = {"host": srv.host}
    ordered.update({k: v for k, v in out.items() if k != "host"})
    return ordered


def tunnel_to_dict(tun: TunnelConfig) -> dict[str, Any]:
    out: dict[str, Any] = {"server": tun.server, "type": tun.type}
    listen_host = tun.listen_host
    if tun.type == "dynamic" and not listen_host:
        listen_host = "127.0.0.1"
    out["listen_host"] = listen_host
    out["listen_port"] = tun.listen_port
    if tun.type != "dynamic":
        out["target_host"] = tun.target_host
        out["target_port"] = tun.target_port
    if tun.enabled is not True:
        out["enabled"] = tun.enabled
    if tun.description is not None:
        out["description"] = tun.description
    return out


def daemon_to_dict(daemon: DaemonConfig) -> dict[str, Any]:
    defaults = DaemonConfig()
    return {f.name: getattr(daemon, f.name) for f in fields(DaemonConfig) if getattr(daemon, f.name) != getattr(defaults, f.name)}


def load_toml_text(text: str) -> Config:
    import tomlkit
    from tomlkit.exceptions import TOMLKitError

    try:
        doc = tomlkit.parse(text)
    except TOMLKitError as exc:
        raise ConfigError(f"TOML 语法错误：{exc}") from exc
    try:
        data = doc.unwrap()
    except Exception as exc:  # pragma: no cover - defensive
        raise ConfigError(f"TOML 解析失败：{exc}") from exc
    return config_from_dict(data)


def load_config(path: str | os.PathLike[str]) -> Config:
    p = Path(path)
    if not p.exists():
        raise ConfigError(f"配置文件不存在：{p}")
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"无法读取配置文件 {p}：{exc}") from exc
    return load_toml_text(text)


def resolve_config_path(explicit: str | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    env = os.environ.get("SSHTM_CONFIG")
    if env:
        return Path(env).expanduser()
    cwd = Path.cwd() / "sshtm.toml"
    if cwd.exists():
        return cwd
    return user_config_dir() / "config.toml"


def user_config_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("APPDATA")
        if base:
            return Path(base) / "sshtm"
    else:
        base = os.environ.get("XDG_CONFIG_HOME")
        if base:
            return Path(base) / "sshtm"
    return Path.home() / ".config" / "sshtm"


def default_state_dir() -> Path:
    env = os.environ.get("SSHTM_STATE_DIR")
    if env:
        return Path(env).expanduser()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA")
        if base:
            return Path(base) / "sshtm"
    else:
        base = os.environ.get("XDG_STATE_HOME")
        if base:
            return Path(base) / "sshtm"
    return Path.home() / ".local" / "state" / "sshtm"


def resolve_state_dir(explicit: str | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    return default_state_dir()
