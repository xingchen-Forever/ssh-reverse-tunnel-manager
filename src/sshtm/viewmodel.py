"""Tunnel presentation helpers: labels, routes and status text shared by widgets, logs and tests."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .store import Tunnel

# Display labels for the four forwarding modes.
TYPE_LABELS: dict[str, str] = {
    "remote": "远程转发",
    "local": "本地转发",
    "dynamic": "动态代理",
}
TYPE_SHORT: dict[str, str] = {"remote": "-R", "local": "-L", "dynamic": "-D"}
TYPE_DESCRIPTIONS: dict[str, str] = {
    "remote": "把服务器上的端口转发到本机服务（ssh -R）。适合从公网访问内网/本机服务。",
    "local": "把本机端口转发到服务器可访问的地址（ssh -L）。适合经跳板访问内网数据库等。",
    "dynamic": "在本机开启 SOCKS5 代理（ssh -D），流量经服务器转发到任意目标。",
}

AUTH_LABELS: dict[str, str] = {
    "auto": "自动",
    "agent": "Agent",
    "key": "私钥",
    "password": "密码",
}
AUTH_DESCRIPTIONS: dict[str, str] = {
    "auto": "默认 SSH 行为：读取 ssh_config，依次尝试 agent 与默认密钥。",
    "agent": "使用正在运行的 ssh-agent 中的密钥（不读取私钥文件）。",
    "key": "使用指定的私钥文件；加密私钥可填写口令并保存到系统凭据库。",
    "password": "仅使用 SSH 密码登录，密码保存到系统凭据库。",
}
AUTH_SHORT: dict[str, str] = {"auto": "SSH", "agent": "agent", "key": "key", "password": "密码"}

POLICY_LABELS: dict[str, str] = {
    "strict": "严格校验",
    "accept-new": "首次信任",
    "insecure": "不校验（不推荐）",
}
POLICY_DESCRIPTIONS: dict[str, str] = {
    "strict": "只信任 known_hosts 中已记录的服务器密钥（默认，最安全）。",
    "accept-new": "首次连接时记录服务器密钥指纹，之后密钥变化会被拒绝。",
    "insecure": "不校验服务器身份，存在中间人风险，仅用于隔离测试环境。",
}

# GUI state keys -> Chinese labels.
STATE_LABELS: dict[str, str] = {
    "connected": "已连接",
    "connecting": "连接中",
    "reconnecting": "重连中",
    "stopped": "已停用",
}


@dataclass(frozen=True)
class RouteParts:
    """Split route for rich rendering: listen side, arrow, target side."""

    listen: str
    target: str | None  # None for dynamic (no fixed target)
    listen_host: str
    listen_port: int | str
    target_host: str | None = None
    target_port: int | str | None = None


def route_parts(tunnel: Tunnel) -> RouteParts:
    if tunnel.type == "remote":
        listen_host = tunnel.remote_host or "*"
        return RouteParts(f"{listen_host}:{tunnel.remote_port}", f"{tunnel.local_host}:{tunnel.local_port}", listen_host, tunnel.remote_port, tunnel.local_host, tunnel.local_port)
    if tunnel.type == "local":
        return RouteParts(f"127.0.0.1:{tunnel.remote_port}", f"{tunnel.local_host}:{tunnel.local_port}", "127.0.0.1", tunnel.remote_port, tunnel.local_host, tunnel.local_port)
    return RouteParts(f"127.0.0.1:{tunnel.remote_port}", None, "127.0.0.1", tunnel.remote_port)


def route_text(tunnel: Tunnel) -> str:
    parts = route_parts(tunnel)
    if parts.target is None:
        return f"SOCKS5 · {parts.listen}"
    return f"{parts.listen} → {parts.target}"


def auth_text(tunnel: Tunnel) -> str:
    return AUTH_LABELS.get(tunnel.auth_method, tunnel.auth_method)


def type_text(tunnel: Tunnel) -> str:
    return TYPE_LABELS.get(tunnel.type, tunnel.type)


def ssh_endpoint(tunnel: Tunnel) -> str:
    return f"{tunnel.username}@{tunnel.ssh_host}" if tunnel.username else tunnel.ssh_host


def status_view(tunnel: Tunnel, status: dict[str, Any] | None) -> dict[str, Any]:
    """Derive the text shown in the status column from a raw engine status.

    Returns {"key": <state key>, "text": <primary>, "detail": <secondary>, "tooltip": <str>}.
    """
    if not tunnel.enabled:
        return {"key": "stopped", "text": "已停用", "detail": "", "tooltip": "隧道已停用。启用后会立即建立连接。"}
    if status is None:
        return {"key": "connecting", "text": "连接中", "detail": "", "tooltip": "正在准备连接…"}
    state = status.get("state", "connecting")
    attempts = int(status.get("attempts") or 0)
    error = status.get("error")
    category = status.get("error_category")
    if state == "connected":
        port = status.get("bound_port")
        detail = ""
        if tunnel.type == "remote" and port and port != tunnel.remote_port:
            detail = f"实际端口 {port}"
        return {"key": "connected", "text": "已连接", "detail": detail, "tooltip": "转发已建立并保持中。"}
    if state == "reconnecting":
        text = "重连中"
        detail = f"第 {attempts} 次" if attempts else ""
        tip = f"{text}"
        if error:
            tip = f"{_category_label(category)}：{error}"
        return {"key": "reconnecting", "text": text, "detail": detail, "tooltip": tip}
    if state == "stopped":
        return {"key": "stopped", "text": "已停用", "detail": "", "tooltip": "隧道已停用。"}
    return {"key": "connecting", "text": "连接中", "detail": "", "tooltip": "正在建立 SSH 连接并请求转发…"}


_CATEGORY_LABELS = {
    "auth": "认证失败",
    "host_key": "主机密钥校验失败",
    "config_error": "配置或凭据缺失",
    "forward_failed": "服务端拒绝转发",
    "timeout": "连接超时",
    "refused": "连接被拒绝",
    "connection_lost": "连接已断开",
    "kex": "算法协商失败",
    "network": "网络错误",
    "ssh_error": "SSH 协议错误",
    "error": "连接错误",
}


def _category_label(category: str | None) -> str:
    if not category:
        return "连接失败"
    return _CATEGORY_LABELS.get(category, category)


def humanize_error(category: str | None, error: str | None) -> str:
    """A short, friendly one-line explanation for banners and tooltips."""
    if not error:
        return ""
    return f"{_category_label(category)}：{error}"
