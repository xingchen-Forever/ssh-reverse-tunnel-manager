"""Command line interface for sshtm."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import sys
from pathlib import Path
from typing import Any, Sequence

from . import __version__, client
from .backend import Backend
from .config import (
    AUTH_METHODS,
    Config,
    HOST_KEY_POLICIES,
    LOG_LEVELS,
    TUNNEL_TYPES,
    load_config,
    resolve_config_path,
    resolve_state_dir,
)
from .errors import (
    ConfigError,
    DaemonNotRunningError,
    EXIT_ALREADY_RUNNING,
    EXIT_BAD_REQUEST,
    EXIT_CONFIG,
    EXIT_ERROR,
    EXIT_NOT_RUNNING,
    EXIT_OK,
    SshtmError,
    ValidationError,
)
from .mutations import build_port_tunnels, parse_port_spec
from .storage import render_sample_config, write_text_atomic

# --------------------------------------------------------------------------- output helpers


class Output:
    def __init__(self, as_json: bool = False):
        self.as_json = as_json

    def emit(self, payload: Any, text: str) -> None:
        if self.as_json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(text)

    @staticmethod
    def line(text: str = "") -> None:
        print(text)


def _fmt_state(s: dict[str, Any]) -> str:
    state = s.get("state", "?")
    extra = []
    if s.get("connected_since"):
        extra.append(f"since {s['connected_since']}")
    if s.get("retry_count"):
        extra.append(f"retries={s['retry_count']}")
    if s.get("next_retry"):
        extra.append(f"next={s['next_retry']}")
    if s.get("last_error"):
        extra.append(f"error={s['last_error'].get('category')}")
    return state + (f" ({', '.join(extra)})" if extra else "")


def render_status_text(st: dict[str, Any]) -> str:
    out: list[str] = []
    sm = st.get("summary", {})
    out.append(
        f"sshtm {st.get('version', '')}  PID {st.get('pid')}  uptime {st.get('uptime_seconds', 0)}s  config {st.get('config_path')}"
    )
    out.append(
        f"servers: {sm.get('servers_connected', 0)}/{sm.get('servers', 0)} connected | tunnels: {sm.get('tunnels_active', 0)}/{sm.get('tunnels_enabled', 0)} active (enabled) / {sm.get('tunnels', 0)} total"
    )
    for s in st.get("servers", []):
        out.append("")
        out.append(f"[server {s['id']}] {s.get('host')}:{s.get('port')} user={s.get('user') or '(default)'}  {_fmt_state(s)}")
        if s.get("last_error"):
            out.append(f"  last error: [{s['last_error'].get('category')}] {s['last_error'].get('message')}")
        for t in s.get("tunnels", []):
            if t["type"] == "dynamic":
                rule = f"socks5 {t['listen_host']}:{t['listen_port']}"
            else:
                lh = t["listen_host"] or "*"
                rule = f"{t['type']} {lh}:{t['listen_port']} -> {t['target_host']}:{t['target_port']}"
            line = f"  - {t['id']}: {rule}  [{t['state']}]"
            if t.get("bound_port") and t["type"] == "remote" and t["bound_port"] != t["listen_port"]:
                line += f" bound={t['bound_port']}"
            if t.get("active_since"):
                line += f" since {t['active_since']}"
            if t.get("next_retry") and t["state"] in ("retrying", "connecting"):
                line += f" next_retry={t['next_retry']}"
            out.append(line)
            if t.get("last_error"):
                out.append(f"      last error: [{t['last_error'].get('category')}] {t['last_error'].get('message')}")
    return "\n".join(out)


def render_tunnels_text(tunnels: list[dict[str, Any]], *, with_state: bool = False) -> str:
    if not tunnels:
        return "(没有隧道)"
    rows = []
    for t in tunnels:
        if t["type"] == "dynamic":
            rule = f"socks5 {t['listen_host']}:{t['listen_port']}"
        else:
            lh = t["listen_host"] or "*"
            rule = f"{lh}:{t['listen_port']} -> {t['target_host']}:{t['target_port']}"
        flags = "" if t.get("enabled", True) else " (disabled)"
        state = f"  [{t['state']}]" if with_state and t.get("state") else ""
        rows.append(f"{t['id']:<24} {t['server']:<14} {t['type']:<8} {rule}{flags}{state}")
    return "\n".join(rows)


def render_servers_text(servers: list[dict[str, Any]]) -> str:
    if not servers:
        return "(没有服务端)"
    rows = []
    for s in servers:
        auth: list[str] = []
        if s.get("key_files"):
            auth.append(f"keys={len(s['key_files'])}")
        if s.get("certificate_files"):
            auth.append(f"certs={len(s['certificate_files'])}")
        if s.get("password") is not None or s.get("password_env") or s.get("password_file"):
            auth.append("password")
        if s.get("password_env"):
            auth.append(f"env:{s['password_env']}")
        if s.get("password_file"):
            auth.append(f"file:{s['password_file']}")
        if not auth:
            auth.append("defaults")
        rows.append(f"{s['id']:<16} {s['host']}:{s.get('port', 22)} user={s.get('user') or '(default)'} auth={','.join(auth)} host_key={s.get('host_key_policy', 'strict')}")
    return "\n".join(rows)


def render_logs_text(logs: list[dict[str, Any]]) -> str:
    if not logs:
        return "(没有日志)"
    lines = []
    for r in logs:
        t = r.get("time") or ""
        lines.append(f"{t} {r.get('level', 'info').upper():<7} {r.get('message', '')}".strip())
    return "\n".join(lines)


# --------------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default=argparse.SUPPRESS, help="配置文件路径（默认 ./sshtm.toml 或用户配置目录）")
    common.add_argument("--state-dir", default=argparse.SUPPRESS, help="运行状态目录（默认 %%LOCALAPPDATA%%\\sshtm 或 ~/.local/state/sshtm）")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="输出 JSON")

    # `ctl` adds the control-port override; server subcommands must not inherit it because
    # their own --port means the SSH port of the server.
    ctl = argparse.ArgumentParser(add_help=False, parents=[common])
    ctl.add_argument("--port", type=int, default=argparse.SUPPRESS, help="覆盖守护进程控制端口")

    p = argparse.ArgumentParser(prog="sshtm", description="SSH 常驻隧道管理器：像 frpc 一样管理多个 SSH 端口转发", parents=[ctl])
    p.add_argument("--version", action="version", version=f"sshtm {__version__}")
    sub = p.add_subparsers(dest="command", metavar="<command>")

    def add(name: str, help_: str, **kw: Any) -> argparse.ArgumentParser:
        return sub.add_parser(name, help=help_, parents=[ctl], **kw)

    add("version", "显示版本")
    sp = add("gui", "打开桌面应用（常驻隧道管理器）")
    sp.add_argument("--data-dir", default=None, help="数据目录（默认 %%LOCALAPPDATA%%\\sshtm 或 ~/.local/share/sshtm）")
    sp.add_argument("--db", default=None, help="SQLite 数据库路径（默认 <data-dir>/tunnels.sqlite3）")
    sp.add_argument("--log-level", choices=LOG_LEVELS, default="info")
    sp = add("init", "生成示例配置文件")
    sp.add_argument("--force", action="store_true", help="覆盖已存在的配置文件")

    sp = add("check", "校验配置文件")
    sp.add_argument("--strict", action="store_true", help="同时检查凭据文件/环境变量是否存在")

    # ---- run / start / stop / restart
    sp = add("run", "前台运行守护进程")
    sp.add_argument("--host", default=None, help="覆盖控制接口监听地址（仅回环）")
    sp.add_argument("--log-level", choices=LOG_LEVELS, default=None)

    sp = add("start", "后台启动守护进程")
    sp.add_argument("--host", default=None)
    sp.add_argument("--log-level", choices=LOG_LEVELS, default=None)
    sp.add_argument("--wait", type=float, default=15.0, help="等待就绪的秒数")

    add("stop", "停止守护进程")
    sp = add("restart", "重启守护进程（后台）")
    sp.add_argument("--host", default=None)
    sp.add_argument("--log-level", choices=LOG_LEVELS, default=None)
    sp.add_argument("--wait", type=float, default=15.0, help="等待就绪的秒数")
    sp = add("status", "查看运行状态")
    sp = add("list", "列出已配置的隧道（--live 附带实时状态）")
    sp.add_argument("--live", action="store_true", help="守护进程运行时附带实时状态")
    sp.add_argument("--server", default=None, help="只列出指定服务端的隧道")

    sp = add("logs", "查看日志")
    sp.add_argument("-n", "--lines", type=int, default=50)
    sp.add_argument("--level", choices=LOG_LEVELS + ("critical",), default=None)

    sp = add("reconnect", "手动触发重连（立即重连，不等待退避）")
    sp.add_argument("server", nargs="?", default=None)
    sp.add_argument("--all", action="store_true")

    sp = add("trust", "主动获取并固定服务端主机密钥指纹")
    sp.add_argument("server")
    sp = add("untrust", "移除已记录的主机密钥指纹")
    sp.add_argument("server")

    # ---- tunnels
    sp = add("add", "添加隧道（单条或按端口批量）")
    sp.add_argument("id", nargs="?", default=None, help="隧道 ID（单条添加时必填；批量时作为名称前缀的替代：用 --name-prefix）")
    sp.add_argument("--server", required=True)
    sp.add_argument("--type", choices=TUNNEL_TYPES, default="remote", dest="type")
    sp.add_argument("--listen-host", default=None, help="监听地址；remote 默认空（由服务端决定），local/dynamic 默认 127.0.0.1")
    sp.add_argument("--listen-port", type=int, default=None)
    sp.add_argument("--listen", default=None, help="监听地址:端口（可省地址）")
    sp.add_argument("--target-host", default=None)
    sp.add_argument("--target-port", type=int, default=None)
    sp.add_argument("--target", default=None, help="目标地址:端口")
    sp.add_argument("--ports", default=None, help="批量：端口列表/范围，如 8000-8010,9000")
    sp.add_argument("--target-ports", default=None, help="批量：与 --ports 一一对应的目标端口列表/范围")
    sp.add_argument("--name-prefix", default=None, help="批量：隧道 ID 前缀（默认服务端 ID，生成 <前缀>-<端口>）")
    sp.add_argument("--disabled", action="store_true", help="添加为停用状态")
    sp.add_argument("--description", default=None)

    sp = add("remove", "删除隧道（可批量）")
    sp.add_argument("ids", nargs="*", help="隧道 ID 列表")
    sp.add_argument("--server", default=None, help="只删除该服务端的隧道（配合 --all）")
    sp.add_argument("--all", action="store_true", help="删除全部隧道（可与 --server 连用）")

    sp = add("enable", "启用隧道")
    sp.add_argument("ids", nargs="+")
    sp = add("disable", "停用隧道")
    sp.add_argument("ids", nargs="+")
    sp = add("restart-tunnel", "重建单条隧道的转发")
    sp.add_argument("id")

    sp = add("update", "修改隧道的部分字段")
    sp.add_argument("id")
    sp.add_argument("--server", default=None)
    sp.add_argument("--type", choices=TUNNEL_TYPES, default=None, dest="type")
    sp.add_argument("--listen-host", default=None)
    sp.add_argument("--listen-port", type=int, default=None)
    sp.add_argument("--target-host", default=None)
    sp.add_argument("--target-port", type=int, default=None)
    sp.add_argument("--description", default=None)
    sp.add_argument("--enabled", choices=("true", "false"), default=None)

    # ---- servers
    srv = sub.add_parser("server", help="管理 SSH 服务端", parents=[common])
    ssub = srv.add_subparsers(dest="server_command", metavar="<subcommand>")

    def sadd(name: str, help_: str) -> argparse.ArgumentParser:
        return ssub.add_parser(name, help=help_, parents=[common])

    s = sadd("add", "添加服务端")
    s.add_argument("id")
    s.add_argument("--host", required=True)
    s.add_argument("--port", type=int, default=None, help="SSH 端口（默认 22；不指定时允许 ssh_config 中的 Port 生效）")
    s.add_argument("--user", default=None, help="SSH 用户名（默认当前用户；不指定时允许 ssh_config 中的 User 生效）")
    s.add_argument("--password", default=None, help="明文密码（不推荐，会写入配置）")
    s.add_argument("--password-env", default=None, help="保存密码的环境变量名")
    s.add_argument("--password-file", default=None, help="保存密码的文件")
    s.add_argument("--key", "--key-file", dest="key_files", action="append", default=None, help="私钥文件（可重复）")
    s.add_argument("--certificate", dest="certificate_files", action="append", default=None, help="OpenSSH 用户证书文件（可重复）")
    s.add_argument("--passphrase", default=None, help="私钥口令明文（不推荐）")
    s.add_argument("--passphrase-env", default=None)
    s.add_argument("--passphrase-file", default=None)
    s.add_argument("--no-agent", action="store_true", help="不使用 ssh-agent")
    s.add_argument("--agent-path", default=None)
    s.add_argument("--no-default-keys", action="store_true", help="不尝试 ~/.ssh/id_* 默认密钥")
    s.add_argument("--identities-only", action="store_true", help="仅使用显式配置的密钥/身份")
    s.add_argument("--preferred-auth", default=None, help=f"逗号分隔的认证顺序，可选：{','.join(AUTH_METHODS)}")
    s.add_argument("--gssapi", action="store_true", help="启用 GSSAPI（需安装可选依赖 gssapi）")
    s.add_argument("--gss-host", default=None)
    s.add_argument("--pkcs11-provider", default=None)
    s.add_argument("--pkcs11-pin", default=None)
    s.add_argument("--ssh-config", action="append", default=None, help="ssh_config 文件路径（可重复）；传入空值 '' 表示不读取任何 ssh_config")
    s.add_argument("--proxy-jump", default=None, help="跳板机：[user@]host[:port][,...]")
    s.add_argument("--proxy-command", default=None, help="ProxyCommand 字符串")
    s.add_argument("--host-key-policy", choices=HOST_KEY_POLICIES, default="strict")
    s.add_argument("--known-hosts", default=None, help="strict 策略使用的 known_hosts 文件（默认 ~/.ssh/known_hosts）")
    s.add_argument("--host-key-alias", default=None)
    s.add_argument("--connect-timeout", type=float, default=15.0)
    s.add_argument("--keepalive-interval", type=float, default=15.0)
    s.add_argument("--keepalive-count-max", type=int, default=3)
    s.add_argument("--no-tcp-keepalive", action="store_true")
    s.add_argument("--kex-algs", default=None, help="逗号分隔的 KexAlgorithms")
    s.add_argument("--encryption-algs", default=None, help="逗号分隔的 Ciphers")
    s.add_argument("--mac-algs", default=None)
    s.add_argument("--server-host-key-algs", default=None, help="逗号分隔的 HostKeyAlgorithms")
    s.add_argument("--description", default=None)

    sadd("list", "列出服务端")

    s = sadd("update", "修改服务端字段（未指定的保持不变）")
    s.add_argument("id")
    s.add_argument("--host", default=None)
    s.add_argument("--port", type=int, default=None)
    s.add_argument("--user", default=None)
    s.add_argument("--password", default=None)
    s.add_argument("--password-env", default=None)
    s.add_argument("--password-file", default=None)
    s.add_argument("--clear-password", action="store_true")
    s.add_argument("--key", "--key-file", dest="key_files", action="append", default=None)
    s.add_argument("--clear-keys", action="store_true")
    s.add_argument("--certificate", dest="certificate_files", action="append", default=None)
    s.add_argument("--clear-certificates", action="store_true")
    s.add_argument("--passphrase", default=None)
    s.add_argument("--passphrase-env", default=None)
    s.add_argument("--passphrase-file", default=None)
    s.add_argument("--clear-passphrase", action="store_true")
    s.add_argument("--host-key-policy", choices=HOST_KEY_POLICIES, default=None)
    s.add_argument("--known-hosts", default=None)
    s.add_argument("--proxy-jump", default=None)
    s.add_argument("--proxy-command", default=None)
    s.add_argument("--connect-timeout", type=float, default=None)
    s.add_argument("--keepalive-interval", type=float, default=None)
    s.add_argument("--keepalive-count-max", type=int, default=None)
    s.add_argument("--preferred-auth", default=None)
    s.add_argument("--description", default=None)
    s.add_argument("--no-agent", action="store_true", default=None)
    s.add_argument("--use-agent", action="store_true", default=None)
    s.add_argument("--no-default-keys", action="store_true", default=None)
    s.add_argument("--use-default-keys", action="store_true", default=None)
    s.add_argument("--ssh-config", action="append", default=None)

    s = sadd("remove", "删除服务端")
    s.add_argument("id")
    s.add_argument("--force", action="store_true", help="同时删除引用它的隧道")

    # ---- batch
    sp = add("batch", "按 JSON 操作清单批量执行")
    sp.add_argument("--file", required=True, help="操作清单 JSON 文件；'-' 表示标准输入")

    return p


# --------------------------------------------------------------------------- context


class Ctx:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.as_json = bool(getattr(args, "json", False))
        self.config_path = resolve_config_path(getattr(args, "config", None))
        self.state_dir = resolve_state_dir(getattr(args, "state_dir", None))
        self.port_override = getattr(args, "port", None)
        self.backend = Backend(self.config_path, self.state_dir, port_override=self.port_override)
        self.out = Output(self.as_json)


def _split_host_port(value: str, what: str) -> tuple[str, int]:
    """Parse 'host:port' / ':port' / '[::1]:port'."""
    text = value.strip()
    if text.startswith("["):
        end = text.find("]")
        if end < 0 or end + 1 >= len(text) or text[end + 1] != ":":
            raise ValidationError(f"{what} 格式错误：{value!r}（IPv6 请写成 [地址]:端口）")
        host = text[1:end]
        port_s = text[end + 2 :]
    elif ":" in text:
        host, port_s = text.rsplit(":", 1)
    else:
        raise ValidationError(f"{what} 需要 地址:端口 格式：{value!r}")
    if not port_s.isdigit():
        raise ValidationError(f"{what} 端口非法：{value!r}")
    port = int(port_s)
    if not 1 <= port <= 65535:
        raise ValidationError(f"{what} 端口超出范围：{value!r}")
    return host, port


def _csv(value: str | None) -> list[str] | None:
    if value is None:
        return None
    items = [x.strip() for x in value.split(",") if x.strip()]
    return items


# --------------------------------------------------------------------------- command handlers


def cmd_gui(ctx: Ctx) -> int:
    """Launch the PySide6 desktop app (the primary entry point)."""
    try:
        from .gui.__main__ import main as gui_main
    except ImportError as exc:  # pragma: no cover - depends on optional install
        print("错误：桌面界面需要 PySide6-Essentials（含 Qt Quick Controls FluentWinUI3）与 keyring。请执行 pip install -e . 或按 requirements.lock.txt 安装后重试。", file=sys.stderr)
        print(f"详细信息：{exc}", file=sys.stderr)
        return EXIT_ERROR
    args = ["--log-level", getattr(ctx.args, "log_level", "info") or "info"]
    if getattr(ctx.args, "data_dir", None):
        args += ["--data-dir", ctx.args.data_dir]
    if getattr(ctx.args, "db", None):
        args += ["--db", ctx.args.db]
    return int(gui_main(args))


def cmd_version(ctx: Ctx) -> int:
    print(f"sshtm {__version__}")
    return EXIT_OK


def cmd_init(ctx: Ctx) -> int:
    path = ctx.config_path
    if path.exists() and not ctx.args.force:
        raise SshtmError(f"配置文件已存在：{path}（使用 --force 覆盖）", code="already_exists", details={"path": str(path)})
    write_text_atomic(path, render_sample_config())
    ctx.out.emit({"created": str(path)}, f"已生成示例配置：{path}")
    return EXIT_OK


def cmd_check(ctx: Ctx) -> int:
    cfg = load_config(ctx.config_path)
    problems: list[str] = []
    if ctx.args.strict:
        from .ssh import resolve_credentials

        for sid, srv in cfg.servers.items():
            try:
                creds = resolve_credentials(srv)
            except ConfigError as exc:
                problems.append(f"servers.{sid}: {exc.message}")
                continue
            for p in creds.key_files + creds.certificate_files:
                if not Path(p).is_file():
                    problems.append(f"servers.{sid}: 文件不存在 {p}")
            for p in (srv.password_file, srv.passphrase_file, srv.known_hosts):
                if p and not Path(p).is_file():
                    problems.append(f"servers.{sid}: 文件不存在 {p}")
    payload = {
        "valid": not problems,
        "config_path": str(ctx.config_path),
        "daemon_online": ctx.backend.online,
        "servers": len(cfg.servers),
        "tunnels": len(cfg.tunnels),
        "problems": problems,
    }
    text = f"配置有效：{ctx.config_path}（服务端 {len(cfg.servers)} 个，隧道 {len(cfg.tunnels)} 条）"
    if ctx.backend.online:
        text += "\n注意：守护进程正在运行，手工修改配置文件后需要 `sshtm restart` 才会生效。"
    if problems:
        text = "发现问题：\n" + "\n".join(f"  - {p}" for p in problems)
    ctx.out.emit(payload, text)
    return EXIT_OK if not problems else EXIT_CONFIG


def cmd_server(ctx: Ctx) -> int:
    a = ctx.args
    sub = getattr(a, "server_command", None)
    if sub is None:
        ctx.out.line("用法：sshtm server {add,list,update,remove} ...")
        return EXIT_BAD_REQUEST
    if sub == "list":
        servers = ctx.backend.list_servers()
        ctx.out.emit({"servers": servers}, render_servers_text(servers))
        return EXIT_OK
    if sub == "add":
        data: dict[str, Any] = {
            "host": a.host,
            "port": a.port,
            "user": a.user,
            "password": a.password,
            "password_env": a.password_env,
            "password_file": a.password_file,
            "key_files": a.key_files or [],
            "certificate_files": a.certificate_files or [],
            "passphrase": a.passphrase,
            "passphrase_env": a.passphrase_env,
            "passphrase_file": a.passphrase_file,
            "use_agent": not a.no_agent,
            "agent_path": a.agent_path,
            "use_default_keys": not a.no_default_keys,
            "identities_only": a.identities_only,
            "preferred_auth": _csv(a.preferred_auth),
            "gssapi": a.gssapi,
            "gss_host": a.gss_host,
            "pkcs11_provider": a.pkcs11_provider,
            "pkcs11_pin": a.pkcs11_pin,
            "ssh_config": a.ssh_config,
            "proxy_jump": a.proxy_jump,
            "proxy_command": a.proxy_command,
            "host_key_policy": a.host_key_policy,
            "known_hosts": a.known_hosts,
            "host_key_alias": a.host_key_alias,
            "connect_timeout": a.connect_timeout,
            "keepalive_interval": a.keepalive_interval,
            "keepalive_count_max": a.keepalive_count_max,
            "tcp_keepalive": not a.no_tcp_keepalive,
            "kex_algs": _csv(a.kex_algs),
            "encryption_algs": _csv(a.encryption_algs),
            "mac_algs": _csv(a.mac_algs),
            "server_host_key_algs": _csv(a.server_host_key_algs),
            "description": a.description,
        }
        if a.ssh_config and "" in a.ssh_config:
            data["ssh_config"] = []
        res = ctx.backend.add_server(a.id, data)
        ctx.out.emit(res, f"已添加服务端 {a.id}（{a.host}:{a.port}）" + ("" if ctx.backend.online else "；守护进程未运行，配置已保存"))
        return EXIT_OK
    if sub == "update":
        changes: dict[str, Any] = {}
        for k in ("host", "port", "user", "password", "password_env", "password_file", "passphrase", "passphrase_env", "passphrase_file", "host_key_policy", "known_hosts", "proxy_jump", "proxy_command", "connect_timeout", "keepalive_interval", "keepalive_count_max", "description"):
            v = getattr(a, k, None)
            if v is not None:
                changes[k] = v
        if a.key_files is not None:
            changes["key_files"] = a.key_files
        if a.certificate_files is not None:
            changes["certificate_files"] = a.certificate_files
        if a.preferred_auth is not None:
            changes["preferred_auth"] = _csv(a.preferred_auth)
        if a.ssh_config is not None:
            changes["ssh_config"] = [] if "" in a.ssh_config else a.ssh_config
        for flag, field in (("no_agent", "use_agent"), ("use_agent", "use_agent"), ("no_default_keys", "use_default_keys"), ("use_default_keys", "use_default_keys")):
            v = getattr(a, flag, None)
            if v is not None:
                changes[field] = (not v) if flag.startswith("no_") else v
        if a.clear_password:
            changes.update({"password": None, "password_env": None, "password_file": None})
        if a.clear_passphrase:
            changes.update({"passphrase": None, "passphrase_env": None, "passphrase_file": None})
        if a.clear_keys:
            changes["key_files"] = []
        if a.clear_certificates:
            changes["certificate_files"] = []
        if not changes:
            raise ValidationError("没有指定要修改的字段")
        res = ctx.backend.update_server(a.id, changes)
        ctx.out.emit(res, f"已更新服务端 {a.id}")
        return EXIT_OK
    if sub == "remove":
        res = ctx.backend.remove_server(a.id, force=a.force)
        removed = res.get("removed_tunnels", [])
        msg = f"已删除服务端 {a.id}"
        if removed:
            msg += f"，同时删除隧道：{', '.join(removed)}"
        ctx.out.emit(res, msg)
        return EXIT_OK
    raise ValidationError(f"未知 server 子命令 {sub!r}")


def _build_tunnel_items(a: argparse.Namespace) -> list[dict[str, Any]]:
    if a.ports:
        if a.id or a.listen_port is not None or a.listen is not None or a.target_port is not None or a.target is not None:
            raise ValidationError("批量模式（--ports）不能同时指定 id / --listen-port / --target-port；单条批量目标可用 --target-ports")
        ports = parse_port_spec(a.ports)
        target_ports = parse_port_spec(a.target_ports, dedupe=False) if a.target_ports else None
        if a.type == "dynamic" and (a.target_host or a.target_ports):
            raise ValidationError("dynamic 隧道不需要 --target-host / --target-ports")
        if a.type != "dynamic" and a.target_ports is None and a.target_host is None:
            a.target_host = "127.0.0.1"
        built = build_port_tunnels(
            server=a.server,
            type_=a.type,
            listen_host=a.listen_host,
            target_host=a.target_host,
            ports=ports,
            target_ports=target_ports,
            name_prefix=a.name_prefix or (a.id if a.id else None),
            enabled=not a.disabled,
            description=a.description,
        )
        return [{"id": tid, **data} for tid, data in built]
    if a.name_prefix or a.target_ports:
        raise ValidationError("--name-prefix / --target-ports 只能与 --ports 一起使用")
    if not a.id:
        raise ValidationError("添加单条隧道需要 ID；批量添加请使用 --ports")
    listen_host = a.listen_host
    listen_port = a.listen_port
    if a.listen:
        h, p = _split_host_port(a.listen, "--listen")
        if listen_port is not None:
            raise ValidationError("--listen 与 --listen-port 不能同时使用")
        listen_host = h
        listen_port = p
    target_host = a.target_host
    target_port = a.target_port
    if a.target:
        if target_port is not None:
            raise ValidationError("--target 与 --target-port 不能同时使用")
        target_host, target_port = _split_host_port(a.target, "--target")
    if listen_port is None:
        raise ValidationError("缺少监听端口：使用 --listen-port 或 --listen 地址:端口")
    data: dict[str, Any] = {"id": a.id, "server": a.server, "type": a.type, "enabled": not a.disabled}
    if listen_host is not None:
        data["listen_host"] = listen_host
    data["listen_port"] = listen_port
    if a.type != "dynamic":
        if not target_host:
            target_host = "127.0.0.1"
        if target_port is None:
            target_port = listen_port
        data["target_host"] = target_host
        data["target_port"] = target_port
    if a.description:
        data["description"] = a.description
    return [data]


def cmd_add(ctx: Ctx) -> int:
    items = _build_tunnel_items(ctx.args)
    res = ctx.backend.add_tunnels(items)
    added = res.get("added", [])
    lines = [f"已添加 {len(added)} 条隧道" + ("" if ctx.backend.online else "（守护进程未运行，配置已保存，启动后生效）")]
    for item in added:
        t = item["tunnel"]
        if t["type"] == "dynamic":
            rule = f"socks5 {t.get('listen_host', '127.0.0.1')}:{t['listen_port']}"
        else:
            rule = f"{t.get('listen_host') or '*'}:{t['listen_port']} -> {t['target_host']}:{t['target_port']}"
        lines.append(f"  {item['id']}: {rule}")
    ctx.out.emit(res, "\n".join(lines))
    return EXIT_OK


def cmd_remove(ctx: Ctx) -> int:
    a = ctx.args
    if not a.ids and a.server is None and not a.all:
        raise ValidationError("请指定要删除的隧道 ID，或使用 --server NAME --all / --all")
    res = ctx.backend.remove_tunnels(a.ids or None, server=a.server, all_=a.all)
    removed = res.get("removed", [])
    if not removed:
        msg = "没有匹配的隧道可删除"
    else:
        msg = f"已删除 {len(removed)} 条隧道：{', '.join(removed)}"
    ctx.out.emit(res, msg)
    return EXIT_OK


def cmd_enable(ctx: Ctx) -> int:
    res = ctx.backend.set_enabled(list(ctx.args.ids), True)
    ctx.out.emit(res, f"已启用：{', '.join(res.get('ids', []))}")
    return EXIT_OK


def cmd_disable(ctx: Ctx) -> int:
    res = ctx.backend.set_enabled(list(ctx.args.ids), False)
    ctx.out.emit(res, f"已停用：{', '.join(res.get('ids', []))}")
    return EXIT_OK


def cmd_update(ctx: Ctx) -> int:
    a = ctx.args
    changes: dict[str, Any] = {}
    for k in ("server", "type", "listen_host", "listen_port", "target_host", "target_port", "description"):
        v = getattr(a, k, None)
        if v is not None:
            changes[k] = v
    if a.enabled is not None:
        changes["enabled"] = a.enabled == "true"
    if not changes:
        raise ValidationError("没有指定要修改的字段")
    res = ctx.backend.update_tunnel(a.id, changes)
    ctx.out.emit(res, f"已更新隧道 {a.id}")
    return EXIT_OK


def cmd_restart_tunnel(ctx: Ctx) -> int:
    res = ctx.backend.restart_tunnel(ctx.args.id)
    ctx.out.emit(res, f"已请求重建隧道 {ctx.args.id}" + ("" if res.get("restarted", True) else "（已停用，未重建）"))
    return EXIT_OK


def cmd_list(ctx: Ctx) -> int:
    tunnels = ctx.backend.list_tunnels()
    if ctx.args.server:
        tunnels = [t for t in tunnels if t["server"] == ctx.args.server]
    live: dict[str, dict[str, Any]] = {}
    online = ctx.backend.online
    if ctx.args.live and online:
        st = ctx.backend.status()
        for t in st.get("tunnels", []):
            live[t["id"]] = t
    for t in tunnels:
        if t["id"] in live:
            t["state"] = live[t["id"]]["state"]
            t["bound_port"] = live[t["id"]].get("bound_port")
            t["last_error"] = live[t["id"]].get("last_error")
    ctx.out.emit({"tunnels": tunnels, "daemon_online": online}, render_tunnels_text(tunnels, with_state=ctx.args.live and online))
    return EXIT_OK


def cmd_status(ctx: Ctx) -> int:
    try:
        st = ctx.backend.status()
    except DaemonNotRunningError:
        # Friendly non-JSON message; JSON callers still get a structured error via exit code.
        if ctx.as_json:
            print(json.dumps({"ok": False, "error": {"code": "daemon_not_running", "message": "守护进程未运行"}}, ensure_ascii=False))
            return EXIT_NOT_RUNNING
        print("守护进程未运行（使用 `sshtm start` 后台启动，或 `sshtm run` 前台运行）")
        return EXIT_NOT_RUNNING
    ctx.out.emit(st, render_status_text(st))
    return EXIT_OK


def cmd_logs(ctx: Ctx) -> int:
    logs = ctx.backend.logs(ctx.args.lines, ctx.args.level)
    online = ctx.backend.online
    ctx.out.emit({"logs": logs, "daemon_online": online}, render_logs_text(logs))
    return EXIT_OK


def cmd_reconnect(ctx: Ctx) -> int:
    if ctx.args.all and ctx.args.server:
        raise ValidationError("--all 与 server 不能同时指定")
    res = ctx.backend.reconnect(None if (ctx.args.all or not ctx.args.server) else ctx.args.server)
    affected = res.get("reconnect_requested", [])
    ctx.out.emit(res, f"已触发重连：{', '.join(affected) if affected else '（没有启用中的服务端）'}")
    return EXIT_OK


def cmd_trust(ctx: Ctx) -> int:
    res = ctx.backend.trust(ctx.args.server)
    ctx.out.emit(
        res,
        f"已固定服务端 {res['server']} 主机密钥指纹：{res['algorithm']} {res['fingerprint']}（{res['host']}:{res['port']}）",
    )
    return EXIT_OK


def cmd_untrust(ctx: Ctx) -> int:
    res = ctx.backend.untrust(ctx.args.server)
    ctx.out.emit(res, f"已移除服务端 {res['server']} 的指纹记录" if res.get("removed") else f"服务端 {res['server']} 没有已记录的指纹")
    return EXIT_OK


def cmd_start(ctx: Ctx) -> int:
    a = ctx.args
    # Validate the config up front so we fail fast with a clear message.
    load_config(ctx.config_path)
    info = client.ping(ctx.state_dir)
    if info is not None:
        same = False
        try:
            same = Path(str(info.get("config_path", ""))).resolve() == ctx.config_path.resolve()
        except OSError:
            pass
        if same:
            ctx.out.emit({"started": False, "already_running": True, **info}, f"守护进程已在运行（PID {info.get('pid')}，控制端口 {info.get('port')}）")
            return EXIT_OK
        raise SshtmError(f"状态目录 {ctx.state_dir} 已有其他守护进程在运行（配置 {info.get('config_path')}）；请使用不同的 --state-dir", code="conflict")
    extra: list[str] = []
    argv = [sys.executable, "-m", "sshtm", "run", "--config", str(ctx.config_path.resolve()), "--state-dir", str(ctx.state_dir.resolve())]
    if a.host:
        argv += ["--host", a.host]
    if a.port or ctx.port_override:
        argv += ["--port", str(a.port or ctx.port_override)]
    if a.log_level:
        argv += ["--log-level", a.log_level]
    err_path = client.daemon_stderr_path(ctx.state_dir)
    proc = client._spawn_detached(argv, err_path)
    import time as _time

    deadline = _time.monotonic() + max(1.0, a.wait)
    while _time.monotonic() < deadline:
        info = client.ping(ctx.state_dir, timeout=0.8)
        if info is not None:
            info = dict(info)
            info["pid"] = info.get("pid") or proc.pid
            ctx.out.emit({"started": True, "already_running": False, **info}, f"守护进程已启动（PID {info.get('pid')}，控制接口 {info.get('host')}:{info.get('port')}）")
            return EXIT_OK
        rc = proc.poll()
        if rc is not None:
            tail = client._tail_text(err_path, 15)
            raise SshtmError(f"守护进程启动失败（退出码 {rc}）。{('错误输出：' + tail) if tail else '请查看日志 ' + str(client.daemon_log_path(ctx.state_dir))}", code="start_failed")
        _time.sleep(0.15)
    raise SshtmError("等待守护进程就绪超时；请查看日志 " + str(client.daemon_log_path(ctx.state_dir)), code="timeout")


def cmd_stop(ctx: Ctx) -> int:
    res = client.stop_daemon(ctx.state_dir)
    ctx.out.emit({"stopped": True, **res}, f"守护进程已停止（PID {res.get('pid')}）")
    return EXIT_OK


def cmd_restart(ctx: Ctx) -> int:
    info = client.ping(ctx.state_dir)
    if info is not None:
        client.stop_daemon(ctx.state_dir)
    return cmd_start(ctx)


def cmd_run(ctx: Ctx) -> int:
    from .daemon import Daemon
    from .logutil import configure_logging

    cfg = load_config(ctx.config_path)
    if ctx.args.log_level:
        cfg.daemon.log_level = ctx.args.log_level
    host = ctx.args.host or cfg.daemon.host
    port = ctx.port_override if ctx.port_override is not None else cfg.daemon.port
    if port == 0:
        raise ConfigError("daemon.port 必须是 1-65535 的端口（0 仅供测试进程内使用）")
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ConfigError("控制接口只允许监听回环地址")
    log_file = client.daemon_log_path(ctx.state_dir)
    ring = configure_logging(cfg.daemon.log_level, log_file=log_file, console=True)
    daemon = Daemon(cfg, config_path=ctx.config_path, state_dir=ctx.state_dir, ring=ring, port_override=port, host_override=host)

    async def main() -> None:
        await daemon.start()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, daemon._request_shutdown)
            except (NotImplementedError, RuntimeError, ValueError):
                pass
        try:
            await daemon._shutdown_event.wait()
        finally:
            await daemon.shutdown()

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    return EXIT_OK


def cmd_batch(ctx: Ctx) -> int:
    a = ctx.args
    if a.file == "-":
        raw = sys.stdin.read()
    else:
        try:
            raw = Path(a.file).read_text(encoding="utf-8")
        except OSError as exc:
            raise ConfigError(f"无法读取操作清单 {a.file}：{exc}") from exc
    try:
        doc = json.loads(raw)
    except ValueError as exc:
        raise ValidationError(f"操作清单不是合法 JSON：{exc}") from exc
    if isinstance(doc, list):
        ops = doc
    elif isinstance(doc, dict) and isinstance(doc.get("operations"), list):
        ops = doc["operations"]
    else:
        raise ValidationError("操作清单必须是 JSON 数组，或 {\"operations\": [...]} 对象")
    results: list[dict[str, Any]] = []
    failed: dict[str, Any] | None = None
    for idx, op in enumerate(ops):
        try:
            if not isinstance(op, dict):
                raise ValidationError("每个操作必须是对象")
            kind = op.get("op")
            if kind == "add_server":
                res = ctx.backend.add_server(op.get("id"), op.get("server") or {})
            elif kind == "update_server":
                res = ctx.backend.update_server(op.get("id"), op.get("changes") or {})
            elif kind == "remove_server":
                res = ctx.backend.remove_server(op.get("id"), force=bool(op.get("force", False)))
            elif kind == "add_tunnel":
                item = dict(op.get("tunnel") or {})
                if "id" not in item and op.get("id") is not None:
                    item["id"] = op.get("id")
                res = ctx.backend.add_tunnels([item])
            elif kind == "add_tunnels":
                items = op.get("tunnels")
                if not isinstance(items, list):
                    raise ValidationError("add_tunnels 需要 tunnels 列表")
                res = ctx.backend.add_tunnels(items)
            elif kind == "update_tunnel":
                res = ctx.backend.update_tunnel(op.get("id"), op.get("changes") or {})
            elif kind == "remove_tunnel":
                ids = op.get("ids") if isinstance(op.get("ids"), list) else [op.get("id")]
                res = ctx.backend.remove_tunnels(ids, all_=False)
            elif kind == "remove_tunnels":
                res = ctx.backend.remove_tunnels(op.get("ids"), server=op.get("server"), all_=bool(op.get("all", False)))
            elif kind in ("enable_tunnel", "disable_tunnel"):
                ids = op.get("ids") if isinstance(op.get("ids"), list) else [op.get("id")]
                res = ctx.backend.set_enabled(ids, kind == "enable_tunnel")
            elif kind == "reconnect":
                res = ctx.backend.reconnect(op.get("server"))
            else:
                raise ValidationError(f"未知操作 {kind!r}")
            results.append({"index": idx, "op": kind, "ok": True, "result": res})
        except SshtmError as exc:
            failed = {"index": idx, "op": op.get("op") if isinstance(op, dict) else None, "ok": False, "error": exc.to_dict()}
            break
    payload: dict[str, Any] = {"total": len(ops), "succeeded": sum(1 for r in results if r["ok"]), "results": results}
    if failed is not None:
        payload["failed"] = failed
    if ctx.as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for r in results:
            ctx.out.line(f"[{r['index']}] {r['op']}: ok")
        if failed is not None:
            ctx.out.line(f"[{failed['index']}] {failed['op']}: 失败 — [{failed['error']['code']}] {failed['error']['message']}")
        ctx.out.line(f"完成 {payload['succeeded']}/{payload['total']} 个操作")
    return EXIT_OK if failed is None else EXIT_BAD_REQUEST


COMMANDS = {
    "version": cmd_version,
    "gui": cmd_gui,
    "init": cmd_init,
    "check": cmd_check,
    "server": cmd_server,
    "add": cmd_add,
    "remove": cmd_remove,
    "enable": cmd_enable,
    "disable": cmd_disable,
    "update": cmd_update,
    "restart-tunnel": cmd_restart_tunnel,
    "list": cmd_list,
    "status": cmd_status,
    "logs": cmd_logs,
    "reconnect": cmd_reconnect,
    "trust": cmd_trust,
    "untrust": cmd_untrust,
    "start": cmd_start,
    "stop": cmd_stop,
    "restart": cmd_restart,
    "run": cmd_run,
    "batch": cmd_batch,
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else EXIT_BAD_REQUEST
    if not args.command:
        parser.print_help()
        return EXIT_BAD_REQUEST
    handler = COMMANDS.get(args.command)
    if handler is None:  # pragma: no cover
        parser.print_help()
        return EXIT_BAD_REQUEST
    try:
        ctx = Ctx(args)
    except SshtmError as exc:
        _print_error(exc, bool(getattr(args, "json", False)))
        return exc.exit_code
    try:
        return handler(ctx)
    except SshtmError as exc:
        _print_error(exc, ctx.as_json)
        return exc.exit_code
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        return EXIT_OK
    except Exception as exc:  # pragma: no cover - last resort
        if ctx.as_json:
            print(json.dumps({"ok": False, "error": {"code": "internal_error", "message": f"{type(exc).__name__}: {exc}"}}, ensure_ascii=False))
        else:
            print(f"错误：{type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_ERROR


def _print_error(exc: SshtmError, as_json: bool) -> None:
    if as_json:
        print(json.dumps({"ok": False, "error": exc.to_dict()}, ensure_ascii=False))
    else:
        print(f"错误[{exc.code}]：{exc.message}", file=sys.stderr)
        if exc.code == "daemon_not_running":
            print("提示：使用 `sshtm start` 后台启动守护进程，或 `sshtm run` 前台运行。", file=sys.stderr)
