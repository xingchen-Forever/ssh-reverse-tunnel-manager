"""SSH connection factory: turns ServerConfig into asyncssh connections.

Credential resolution, ssh_config integration, host-key policy (strict / accept-new /
insecure) and jump-host / proxy-command chains live here. Nothing in this module logs
secrets; error messages returned to callers are sanitised by classify_error().
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import asyncssh
from asyncssh import ChannelListenError, ConnectionLost, HostKeyNotVerifiable, KeyEncryptionError, KeyImportError, PermissionDenied

from .config import ServerConfig
from .errors import ConfigError

logger = logging.getLogger("sshtm.ssh")


def classify_error(exc: BaseException) -> tuple[str, str]:
    """Map an exception to (category, human-readable Chinese message). Never includes secrets."""
    if isinstance(exc, (HostKeyNotVerifiable,)):
        return "host_key", "主机密钥校验失败（服务端指纹与已信任记录不一致，或不在 known_hosts 中）"
    if isinstance(exc, (PermissionDenied, KeyImportError, KeyEncryptionError)):
        return "auth", "认证失败（凭据无效、口令错误或服务端不允许对应认证方式）"
    if isinstance(exc, (asyncssh.KeyExchangeFailed,)):
        return "kex", "SSH 算法协商失败（客户端与服务端没有共同支持的算法）"
    if isinstance(exc, (ChannelListenError,)):
        return "forward_failed", "转发请求被服务端拒绝或监听失败（远端端口可能已被占用，或 sshd 不允许转发）"
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "timeout", "连接超时"
    if isinstance(exc, ConnectionRefusedError):
        return "refused", "连接被拒绝（服务端未监听该地址端口）"
    if isinstance(exc, (asyncssh.ConnectionLost, ConnectionLost)):
        return "connection_lost", "连接已断开"
    if isinstance(exc, ConfigError):
        return "config_error", exc.message
    if isinstance(exc, OSError):
        return "network", f"网络错误（{type(exc).__name__}）"
    if isinstance(exc, asyncssh.Error):
        return "ssh_error", f"SSH 错误（{type(exc).__name__}）"
    return "error", f"{type(exc).__name__}: {str(exc)[:200]}"


# --------------------------------------------------------------------------- credentials


def _read_secret_file(path: str, what: str) -> str:
    p = Path(os.path.expanduser(os.path.expandvars(path)))
    try:
        data = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"无法读取{what}文件 {p}：{exc.strerror or exc}") from None
    # Files frequently carry a trailing newline; strip only that.
    if data.endswith("\r\n"):
        data = data[:-2]
    elif data.endswith("\n"):
        data = data[:-1]
    if data == "":
        raise ConfigError(f"{what}文件 {p} 为空")
    return data


def _resolve_secret(explicit: str | None, file_path: str | None, env_name: str | None, what: str, environ: dict[str, str] | None) -> str | None:
    """Priority: explicit value > file > environment variable."""
    env = os.environ if environ is None else environ
    if explicit is not None:
        return explicit
    if file_path:
        return _read_secret_file(file_path, what)
    if env_name:
        val = env.get(env_name)
        if val is None:
            raise ConfigError(f"环境变量 {env_name} 未设置（配置通过它引用{what}）")
        return val
    return None


def resolve_password(srv: ServerConfig, environ: dict[str, str] | None = None) -> str | None:
    return _resolve_secret(srv.password, srv.password_file, srv.password_env, "密码", environ)


def resolve_passphrase(srv: ServerConfig, environ: dict[str, str] | None = None) -> str | None:
    return _resolve_secret(srv.passphrase, srv.passphrase_file, srv.passphrase_env, "私钥口令", environ)


@dataclass
class ResolvedCredentials:
    password: str | None = None
    passphrase: str | None = None
    key_files: list[str] = field(default_factory=list)
    certificate_files: list[str] = field(default_factory=list)


def _expand_path(p: str, environ: dict[str, str] | None) -> str:
    expanded = os.path.expandvars(p) if environ is None else os.path.expandvars(p, environ)
    return os.path.expanduser(expanded)


def resolve_credentials(srv: ServerConfig, environ: dict[str, str] | None = None) -> ResolvedCredentials:
    return ResolvedCredentials(
        password=resolve_password(srv, environ),
        passphrase=resolve_passphrase(srv, environ),
        key_files=[_expand_path(p, environ) for p in srv.key_files],
        certificate_files=[_expand_path(p, environ) for p in srv.certificate_files],
    )


# --------------------------------------------------------------------------- kwargs builders


_EMPTY_SSH_CONFIG: str | None = None


def _empty_ssh_config_file() -> str:
    """Path to an empty ssh_config file used to disable all config files.

    asyncssh treats an empty list as "load defaults" and raises FileNotFoundError for a
    missing path, so an existing empty file is the only way to say "no ssh_config".
    """
    global _EMPTY_SSH_CONFIG
    if _EMPTY_SSH_CONFIG is None or not os.path.exists(_EMPTY_SSH_CONFIG):
        path = os.path.join(tempfile.gettempdir(), f"sshtm-empty-ssh-config-{os.getuid() if hasattr(os, 'getuid') else 'win'}")
        if not os.path.exists(path):
            with open(path, "w", encoding="utf-8"):
                pass
        _EMPTY_SSH_CONFIG = path
    return _EMPTY_SSH_CONFIG


def _config_arg(srv: ServerConfig) -> Any:
    if srv.ssh_config is None:
        return ()  # asyncssh default: load the user's ~/.ssh/config
    if not srv.ssh_config:
        # ssh_config = [] explicitly disables config files.
        return [_empty_ssh_config_file()]
    return [os.path.expanduser(os.path.expandvars(p)) for p in srv.ssh_config]


def _config_identity_files(srv: ServerConfig) -> tuple[list[str], list[str]]:
    """IdentityFile / CertificateFile entries that ssh_config resolves for this server.

    Used when default keys are disabled: explicit IdentityFile lines from ssh_config
    should still be honoured, unlike the implicit ~/.ssh/id_* defaults.
    """
    try:
        from asyncssh.config import SSHClientConfig

        cfg = _config_arg(srv)
        if cfg == ():
            default = Path("~", ".ssh", "config").expanduser()
            cfg = [str(default)] if os.access(default, os.R_OK) else []
        import getpass

        local_user = getpass.getuser()
        config = SSHClientConfig.load(None, cfg, False, False, True, local_user, srv.user or local_user, srv.host, srv.effective_port)
        files = [os.path.expanduser(str(p)) for p in (config.get("IdentityFile", []) or [])]
        certs = [os.path.expanduser(str(p)) for p in (config.get("CertificateFile", []) or [])]
        return files, certs
    except Exception:
        return [], []


def _apply_auth_kwargs(kwargs: dict[str, Any], srv: ServerConfig, creds: ResolvedCredentials) -> None:
    if creds.key_files or creds.certificate_files:
        kwargs["client_keys"] = list(creds.key_files) if creds.key_files else []
        if creds.certificate_files:
            kwargs["client_certs"] = list(creds.certificate_files)
    elif srv.use_default_keys:
        # () lets asyncssh use ssh_config IdentityFile if present, else ~/.ssh/id_* defaults.
        kwargs["client_keys"] = ()
    else:
        # No implicit ~/.ssh/id_* keys, but explicit IdentityFile entries from ssh_config still apply.
        id_files, cert_files = _config_identity_files(srv)
        if id_files:
            kwargs["client_keys"] = id_files
            if cert_files:
                kwargs["client_certs"] = cert_files
        else:
            kwargs["client_keys"] = None
    if creds.passphrase is not None:
        kwargs["passphrase"] = creds.passphrase
    if creds.password is not None:
        kwargs["password"] = creds.password
    if not srv.use_agent:
        kwargs["agent_path"] = None
    elif srv.agent_path:
        kwargs["agent_path"] = srv.agent_path
    if srv.identities_only:
        if creds.key_files or creds.certificate_files:
            # Only the explicitly configured identities may be used: do not offer agent keys.
            kwargs["agent_path"] = None
        else:
            kwargs["agent_identities"] = None
    if srv.password_only:
        # Password-only authentication (GUI "密码" method): never offer agent, key or
        # default identities, and only attempt password / keyboard-interactive.
        kwargs["client_keys"] = None
        kwargs["agent_path"] = None
        kwargs["preferred_auth"] = ["password", "keyboard-interactive"]
    if srv.preferred_auth:
        kwargs["preferred_auth"] = list(srv.preferred_auth)
    if srv.gssapi:
        kwargs["gss_auth"] = True
        kwargs["gss_kex"] = True
        if srv.gss_host:
            kwargs["gss_host"] = srv.gss_host
    if srv.pkcs11_provider:
        kwargs["pkcs11_provider"] = srv.pkcs11_provider
        if srv.pkcs11_pin is not None:
            kwargs["pkcs11_pin"] = srv.pkcs11_pin


def _apply_alg_kwargs(kwargs: dict[str, Any], srv: ServerConfig) -> None:
    for key in ("kex_algs", "encryption_algs", "mac_algs", "server_host_key_algs"):
        val = getattr(srv, key)
        if val:
            kwargs[key] = list(val)


def build_connect_kwargs(
    srv: ServerConfig,
    *,
    environ: dict[str, str] | None = None,
    client_factory: Callable[[], asyncssh.SSHClient] | None = None,
) -> dict[str, Any]:
    """Keyword arguments for asyncssh.connect() from a validated ServerConfig.

    `known_hosts` is deliberately not set here: open_connection() decides the
    host-key policy per attempt. Jump hops reuse the same credentials when they were
    explicitly configured on the server.
    """
    creds = resolve_credentials(srv, environ)
    cfg = _config_arg(srv)
    kwargs: dict[str, Any] = {
        "host": srv.host,
        "connect_timeout": srv.connect_timeout,
        "keepalive_interval": srv.keepalive_interval if srv.keepalive_interval > 0 else None,
        "keepalive_count_max": srv.keepalive_count_max if srv.keepalive_count_max > 0 else None,
        "tcp_keepalive": srv.tcp_keepalive,
        "encoding": None,
        "config": cfg,
    }
    # Port/User: when ssh_config files are in play, only override the config value if the
    # user set it explicitly in sshtm; otherwise let HostName/Port/User from ssh_config apply.
    # (asyncssh treats any non-empty port as an override; port=() means "not specified".)
    if srv.port is not None:
        kwargs["port"] = srv.port
    else:
        kwargs["port"] = ()
    if srv.user:
        kwargs["username"] = srv.user
    _apply_auth_kwargs(kwargs, srv, creds)
    _apply_alg_kwargs(kwargs, srv)
    if srv.proxy_command:
        kwargs["proxy_command"] = srv.proxy_command
    if srv.host_key_alias:
        kwargs["host_key_alias"] = srv.host_key_alias
    if client_factory is not None:
        kwargs["client_factory"] = client_factory
    return kwargs


def _build_hop_kwargs(srv: ServerConfig, hop: "JumpHop", creds: ResolvedCredentials) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "host": hop.host,
        # A hop alias may get its real Port/User from ssh_config, so only pass explicit values.
        "port": hop.port if hop.port is not None else (),
        "connect_timeout": srv.connect_timeout,
        "keepalive_interval": srv.keepalive_interval if srv.keepalive_interval > 0 else None,
        "keepalive_count_max": srv.keepalive_count_max if srv.keepalive_count_max > 0 else None,
        "tcp_keepalive": srv.tcp_keepalive,
        "encoding": None,
        "config": _config_arg(srv),
    }
    if hop.user or srv.user:
        kwargs["username"] = hop.user or srv.user
    _apply_auth_kwargs(kwargs, srv, creds)
    _apply_alg_kwargs(kwargs, srv)
    return kwargs


# --------------------------------------------------------------------------- ProxyJump parsing


@dataclass
class JumpHop:
    user: str | None
    host: str
    port: int | None = None


def parse_proxy_jump(value: str) -> list[JumpHop]:
    """Parse an OpenSSH ProxyJump value: [user@]host[:port][,[user@]host[:port]...].

    IPv6 literals must be bracketed: [::1]:2222. Raises ConfigError on malformed input.
    """
    hops: list[JumpHop] = []
    for raw in value.split(","):
        item = raw.strip()
        if not item:
            raise ConfigError(f"proxy_jump 含空跳段：{value!r}")
        user: str | None = None
        if "@" in item:
            user, item = item.rsplit("@", 1)
            if not user:
                raise ConfigError(f"proxy_jump 用户名缺失：{raw!r}")
        port: int | None = None
        if item.startswith("["):
            end = item.find("]")
            if end < 0:
                raise ConfigError(f"proxy_jump IPv6 地址缺少 ']'：{raw!r}")
            host = item[1:end]
            rest = item[end + 1 :]
            if rest:
                if not rest.startswith(":"):
                    raise ConfigError(f"proxy_jump 格式非法：{raw!r}")
                port = _parse_jump_port(rest[1:], raw)
        else:
            if item.count(":") > 1:
                raise ConfigError(f"proxy_jump 的 IPv6 地址需要用方括号包裹：{raw!r}")
            if ":" in item:
                host, port_s = item.rsplit(":", 1)
                port = _parse_jump_port(port_s, raw)
            else:
                host = item
        if not host:
            raise ConfigError(f"proxy_jump 主机名为空：{raw!r}")
        hops.append(JumpHop(user=user, host=host, port=port))
    if not hops:
        raise ConfigError("proxy_jump 不能为空")
    return hops


def _parse_jump_port(text: str, raw: str) -> int:
    try:
        port = int(text)
    except ValueError:
        raise ConfigError(f"proxy_jump 端口非法：{raw!r}") from None
    if not 1 <= port <= 65535:
        raise ConfigError(f"proxy_jump 端口超出范围：{raw!r}")
    return port


# --------------------------------------------------------------------------- trust store


class TrustStore:
    """Persistent record of host key fingerprints for accept-new servers.

    JSON {"host:port": {"algorithm": ..., "fingerprint": "SHA256:...", "recorded_at": ...}}.
    Keyed by the effective connect endpoint so an ssh_config alias shares the record
    with the real host.
    """

    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path)
        self._data: dict[str, dict[str, Any]] | None = None

    def _load(self) -> dict[str, dict[str, Any]]:
        if self._data is None:
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                self._data = raw if isinstance(raw, dict) else {}
            except (OSError, ValueError):
                self._data = {}
        return self._data

    @staticmethod
    def key(host: str, port: int) -> str:
        h = host.strip("[]")
        if ":" in h:
            h = f"[{h}]"
        return f"{h}:{port}"

    def get(self, host: str, port: int) -> dict[str, Any] | None:
        return self._load().get(self.key(host, port))

    def record(self, host: str, port: int, algorithm: str, fingerprint: str) -> None:
        data = self._load()
        data[self.key(host, port)] = {"algorithm": algorithm, "fingerprint": fingerprint, "recorded_at": time.time()}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def remove(self, host: str, port: int) -> bool:
        data = self._load()
        k = self.key(host, port)
        if k not in data:
            return False
        del data[k]
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)
        return True


def _normalise_fp(fp: str) -> str:
    return fp.strip()


class _FingerprintClient(asyncssh.SSHClient):
    """Accepts any host key and remembers what the server offered."""

    def __init__(self) -> None:
        self.offered: list[tuple[str, str]] = []

    def validate_host_public_key(self, host: str, addr: str, port: int, key: asyncssh.SSHKey) -> bool:
        self.offered.append((key.get_algorithm(), key.get_fingerprint("sha256")))
        return True


def _fixed_fp_client(expected_fp: str) -> Callable[[], asyncssh.SSHClient]:
    class _Fixed(asyncssh.SSHClient):
        def __init__(self) -> None:
            self.offered: list[tuple[str, str]] = []

        def validate_host_public_key(self, host: str, addr: str, port: int, key: asyncssh.SSHKey) -> bool:
            fp = key.get_fingerprint("sha256")
            self.offered.append((key.get_algorithm(), fp))
            return _normalise_fp(fp) == _normalise_fp(expected_fp)

    return _Fixed


# --------------------------------------------------------------------------- endpoint helpers


def _config_files(srv: ServerConfig) -> Any:
    return _config_arg(srv)


def resolve_effective_endpoint(srv: ServerConfig, *, environ: dict[str, str] | None = None) -> tuple[str, int]:
    """Resolve host/port after applying ssh_config aliases (HostName / Port / ProxyJump).

    Mirrors what asyncssh.connect() will actually dial, so trust-store keys and logs
    refer to the real endpoint rather than the configured alias.
    """
    fallback = (srv.host, srv.effective_port)
    try:
        from asyncssh.connection import SSHClientConnectionOptions

        cfg = _config_files(srv)
        opts = SSHClientConnectionOptions(config=cfg)
        opts.prepare(host=srv.host, port=srv.port if srv.port is not None else (), username=srv.user or (), config=cfg)
        # opts.host/opts.port are the *target* after HostName/Port substitution; a jump
        # host (explicit or from ProxyJump in ssh_config) only carries the traffic.
        return str(opts.host), int(opts.port)
    except Exception:
        return fallback


def resolve_effective_hop(hop: JumpHop, srv: ServerConfig) -> tuple[str, int]:
    try:
        from asyncssh.connection import SSHClientConnectionOptions

        cfg = _config_files(srv)
        opts = SSHClientConnectionOptions(config=cfg)
        opts.prepare(host=hop.host, port=hop.port if hop.port is not None else (), username=hop.user or (), config=cfg)
        return str(opts.host), int(opts.port)
    except Exception:
        return hop.host, hop.port or 22


def _load_known_hosts_for_strict(srv: ServerConfig) -> Any:
    if srv.known_hosts is not None:
        path = Path(os.path.expanduser(os.path.expandvars(srv.known_hosts)))
        if not path.is_file():
            raise ConfigError(f"server.known_hosts 指定的文件不存在：{path}")
        return str(path)
    # Let asyncssh consult ssh_config UserKnownHostsFile / ~/.ssh/known_hosts.
    return ()


# --------------------------------------------------------------------------- connections


@dataclass
class ConnectionBundle:
    """An established connection plus the jump chain that must be closed with it."""

    conn: asyncssh.SSHClientConnection
    chain: list[asyncssh.SSHClientConnection] = field(default_factory=list)

    async def close(self) -> None:
        """Close the target connection and every jump hop; abort if graceful close stalls."""
        conns = [self.conn, *self.chain]
        self.chain = []
        for c in conns:
            try:
                c.close()
            except Exception:  # pragma: no cover - defensive
                pass
        for c in conns:
            try:
                await asyncio.wait_for(c.wait_closed(), timeout=3.0)
            except Exception:
                try:
                    c.abort()
                except Exception:  # pragma: no cover
                    pass
                try:
                    await asyncio.wait_for(c.wait_closed(), timeout=1.0)
                except Exception:
                    pass


async def _close_chain(opened: list[asyncssh.SSHClientConnection]) -> None:
    for c in reversed(opened):
        try:
            c.close()
        except Exception:
            pass
    for c in reversed(opened):
        try:
            await asyncio.wait_for(c.wait_closed(), timeout=2.0)
        except Exception:
            try:
                c.abort()
            except Exception:
                pass


async def _connect_jump_chain(
    srv: ServerConfig,
    hops: list[JumpHop],
    *,
    creds: ResolvedCredentials,
    trust_store: TrustStore,
) -> list[asyncssh.SSHClientConnection]:
    """Open jump hops in order; each hop tunnels through the previous one."""
    opened: list[asyncssh.SSHClientConnection] = []
    previous: asyncssh.SSHClientConnection | None = None
    try:
        for hop in hops:
            kwargs = _build_hop_kwargs(srv, hop, creds)
            if previous is not None:
                kwargs["tunnel"] = previous
            if srv.host_key_policy == "insecure":
                kwargs["known_hosts"] = None
            elif srv.host_key_policy == "accept-new":
                ep_host, ep_port = resolve_effective_hop(hop, srv)
                recorded = trust_store.get(ep_host, ep_port)
                kwargs["known_hosts"] = b""
                if recorded is not None:
                    kwargs["client_factory"] = _fixed_fp_client(str(recorded.get("fingerprint", "")))
                else:
                    kwargs["client_factory"] = _FingerprintClient
            conn = await asyncssh.connect(**kwargs)
            if srv.host_key_policy == "accept-new":
                ep_host, ep_port = resolve_effective_hop(hop, srv)
                if trust_store.get(ep_host, ep_port) is None:
                    owner = conn.get_owner()
                    offered = getattr(owner, "offered", []) if owner is not None else []
                    if offered:
                        alg, fp = offered[-1]
                        trust_store.record(ep_host, ep_port, alg, fp)
                        logger.info("首次信任跳板 %s:%s 主机密钥 %s（%s），已记录指纹", ep_host, ep_port, alg, fp)
            opened.append(conn)
            previous = conn
        return opened
    except BaseException:
        await _close_chain(opened)
        raise


async def open_connection(
    srv: ServerConfig,
    *,
    trust_store: TrustStore,
    environ: dict[str, str] | None = None,
) -> ConnectionBundle:
    """Establish an authenticated SSH connection according to ServerConfig.

    strict: verify against known_hosts (server.known_hosts or ssh_config default);
    accept-new: first contact records the fingerprint, later changes are rejected;
    insecure: no host-key verification (explicit opt-in).

    The whole attempt is bounded by server.connect_timeout (which also covers the
    ProxyJump chain and authentication, not only the TCP connect).
    """
    policy = srv.host_key_policy
    creds = resolve_credentials(srv, environ)
    kwargs = build_connect_kwargs(srv, environ=environ)
    chain: list[asyncssh.SSHClientConnection] = []

    try:
        return await asyncio.wait_for(
            _open_connection_inner(srv, policy=policy, creds=creds, kwargs=kwargs, trust_store=trust_store, environ=environ),
            timeout=srv.connect_timeout,
        )
    except asyncio.TimeoutError:
        raise asyncio.TimeoutError("连接超时") from None


async def _open_connection_inner(
    srv: ServerConfig,
    *,
    policy: str,
    creds: ResolvedCredentials,
    kwargs: dict[str, Any],
    trust_store: TrustStore,
    environ: dict[str, str] | None,
) -> ConnectionBundle:
    chain: list[asyncssh.SSHClientConnection] = []
    if srv.proxy_jump:
        chain = await _connect_jump_chain(srv, parse_proxy_jump(srv.proxy_jump), creds=creds, trust_store=trust_store)
        kwargs["tunnel"] = chain[-1]
    # Resolve after the jump chain is set up: for ProxyJump the effective endpoint is the
    # final hop, not necessarily srv.host (which may be an ssh_config alias).
    endpoint_host, endpoint_port = resolve_effective_endpoint(srv, environ=environ)

    try:
        if policy == "strict":
            kwargs["known_hosts"] = _load_known_hosts_for_strict(srv)
        elif policy == "insecure":
            kwargs["known_hosts"] = None
        else:  # accept-new
            recorded = trust_store.get(endpoint_host, endpoint_port)
            kwargs["known_hosts"] = b""
            kwargs["client_factory"] = _fixed_fp_client(str(recorded.get("fingerprint", ""))) if recorded is not None else _FingerprintClient
        conn = await asyncssh.connect(**kwargs)
    except BaseException:
        await _close_chain(chain)
        raise

    bundle = ConnectionBundle(conn=conn, chain=chain)
    if policy == "accept-new" and trust_store.get(endpoint_host, endpoint_port) is None:
        owner = conn.get_owner()
        offered = getattr(owner, "offered", []) if owner is not None else []
        if offered:
            alg, fp = offered[-1]
            try:
                trust_store.record(endpoint_host, endpoint_port, alg, fp)
                logger.info("首次信任服务端 %s:%s 主机密钥 %s（%s），已记录指纹", endpoint_host, endpoint_port, alg, fp)
            except OSError as exc:
                logger.warning("无法保存首次信任的主机密钥指纹：%s", exc)
    return bundle


async def fetch_host_key(srv: ServerConfig, *, environ: dict[str, str] | None = None) -> "HostKeyInfo":
    """Fetch the server's presented host key without authenticating (ssh-keyscan style)."""
    endpoint_host, endpoint_port = resolve_effective_endpoint(srv, environ=environ)
    full = build_connect_kwargs(srv, environ=environ)
    # get_server_host_key() only performs the key exchange and accepts a small subset
    # of connect() keyword arguments; credentials and timeouts are irrelevant here.
    allowed = ("host", "port", "tunnel", "proxy_command", "family", "local_addr", "kex_algs", "server_host_key_algs", "config")
    kwargs = {k: full[k] for k in allowed if k in full}
    if srv.proxy_jump:
        # Fetch through the same jump chain the data connection would use. Jump hops may
        # carry their own credentials (ssh_config, agent, or the server's credentials).
        creds = resolve_credentials(srv, environ)
        chain = await _connect_jump_chain(srv, parse_proxy_jump(srv.proxy_jump), creds=creds, trust_store=TrustStore(os.path.join(tempfile.gettempdir(), "sshtm-unused-trust.json")))
        try:
            kwargs["tunnel"] = chain[-1]
            key = await asyncio.wait_for(asyncssh.get_server_host_key(**kwargs), timeout=srv.connect_timeout)
        finally:
            await _close_chain(chain)
    else:
        key = await asyncio.wait_for(asyncssh.get_server_host_key(**kwargs), timeout=srv.connect_timeout)
    if key is None:
        raise asyncssh.KeyExchangeFailed("服务端未提供主机密钥")
    return HostKeyInfo(host=endpoint_host, port=endpoint_port, algorithm=key.get_algorithm(), fingerprint=key.get_fingerprint("sha256"))


@dataclass
class HostKeyInfo:
    host: str
    port: int
    algorithm: str
    fingerprint: str

    def to_dict(self) -> dict[str, Any]:
        return {"host": self.host, "port": self.port, "algorithm": self.algorithm, "fingerprint": self.fingerprint}
