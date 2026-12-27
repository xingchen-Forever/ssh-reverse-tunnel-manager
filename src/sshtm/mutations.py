"""Pure configuration mutations shared by the daemon (live) and the CLI (offline).

Every function mutates the given Config in place and raises SshtmError subclasses on
invalid input. Callers that need atomicity operate on a deep copy first.
"""

from __future__ import annotations

import copy
from typing import Any, Iterable

from .config import Config, ServerConfig, TunnelConfig, server_from_dict, tunnel_from_dict, validate_id, validate_port
from .errors import ConfigError, ConflictError, NotFoundError, ValidationError


def _check_server_id(config: Config, sid: str) -> str:
    validate_id(sid, "server")
    if sid in config.servers:
        raise ConflictError(f"服务端 {sid!r} 已存在", details={"id": sid})
    return sid


def add_server(config: Config, sid: str, data: dict[str, Any]) -> ServerConfig:
    _check_server_id(config, sid)
    payload = dict(data)
    payload.pop("id", None)
    srv = server_from_dict(sid, payload)
    srv.validate()
    config.servers[sid] = srv
    return srv


def update_server(config: Config, sid: str, changes: dict[str, Any]) -> tuple[ServerConfig, ServerConfig]:
    if sid not in config.servers:
        raise NotFoundError(f"服务端 {sid!r} 不存在", details={"id": sid})
    old = config.servers[sid]
    data = server_to_full_dict(old)
    for k, v in changes.items():
        if k in ("id",):
            continue
        if k not in data:
            raise ValidationError(f"服务端没有字段 {k!r}", details={"field": k})
        data[k] = v
    new = server_from_dict(sid, data)
    new.validate()
    config.servers[sid] = new
    return old, new


def server_to_full_dict(srv: ServerConfig) -> dict[str, Any]:
    from dataclasses import fields

    return {f.name: copy.deepcopy(getattr(srv, f.name)) for f in fields(ServerConfig)}


def remove_server(config: Config, sid: str, *, force: bool = False) -> list[str]:
    """Remove a server. Returns the IDs of tunnels removed along with it."""
    if sid not in config.servers:
        raise NotFoundError(f"服务端 {sid!r} 不存在", details={"id": sid})
    dependents = [tid for tid, t in config.tunnels.items() if t.server == sid]
    if dependents and not force:
        raise ConflictError(
            f"服务端 {sid!r} 仍被 {len(dependents)} 条隧道引用：{', '.join(dependents)}；使用 force 一并删除",
            details={"id": sid, "tunnels": dependents},
        )
    for tid in dependents:
        del config.tunnels[tid]
    del config.servers[sid]
    return dependents


def default_tunnel_id(server: str, listen_port: int, config: Config) -> str:
    base = f"{server}-{listen_port}"
    if base not in config.tunnels:
        return base
    raise ConflictError(f"隧道 ID {base!r} 已存在；请显式指定 ID", details={"id": base})


def add_tunnel(config: Config, tid: str | None, data: dict[str, Any]) -> tuple[str, TunnelConfig]:
    payload = dict(data)
    payload.pop("id", None)
    if tid is None:
        tid = payload.pop("name", None)
    else:
        payload.pop("name", None)
    if tid is None:
        # Peek at listen_port for the default name.
        port = payload.get("listen_port", 0)
        tid = default_tunnel_id(str(payload.get("server", "")), int(port) if isinstance(port, int) and not isinstance(port, bool) else 0, config)
    validate_id(tid, "tunnel")
    if tid in config.tunnels:
        raise ConflictError(f"隧道 ID {tid!r} 已存在", details={"id": tid})
    tun = tunnel_from_dict(tid, payload)
    tun.validate()
    if tun.server not in config.servers:
        raise ValidationError(f"服务端 {tun.server!r} 不存在；请先添加服务端", details={"server": tun.server})
    config.tunnels[tid] = tun
    return tid, tun


def add_tunnels(config: Config, items: Iterable[tuple[str | None, dict[str, Any]]]) -> list[tuple[str, TunnelConfig]]:
    """Add several tunnels; on any error the caller should discard this Config instance."""
    added: list[tuple[str, TunnelConfig]] = []
    seen: set[str] = set()
    for tid, data in items:
        tid2, tun = add_tunnel(config, tid, data)
        if tid2 in seen:  # pragma: no cover - add_tunnel already rejects duplicates
            raise ConflictError(f"隧道 ID {tid2!r} 重复")
        seen.add(tid2)
        added.append((tid2, tun))
    return added


def update_tunnel(config: Config, tid: str, changes: dict[str, Any]) -> tuple[TunnelConfig, TunnelConfig]:
    if tid not in config.tunnels:
        raise NotFoundError(f"隧道 {tid!r} 不存在", details={"id": tid})
    old = config.tunnels[tid]
    data: dict[str, Any] = {
        "server": old.server,
        "type": old.type,
        "listen_host": old.listen_host,
        "listen_port": old.listen_port,
        "target_host": old.target_host,
        "target_port": old.target_port,
        "enabled": old.enabled,
        "description": old.description,
    }
    for k, v in changes.items():
        if k in ("id",):
            continue
        if k not in data:
            raise ValidationError(f"隧道没有字段 {k!r}", details={"field": k})
        data[k] = v
    new = tunnel_from_dict(tid, data)
    # Changing type from remote/local to dynamic must drop target fields supplied by the old config.
    if "type" in changes and changes["type"] == "dynamic" and "target_host" not in changes and "target_port" not in changes:
        new.target_host = None
        new.target_port = None
    new.validate()
    if new.server not in config.servers:
        raise ValidationError(f"服务端 {new.server!r} 不存在", details={"server": new.server})
    config.tunnels[tid] = new
    return old, new


def resolve_removal_ids(config: Config, ids: Iterable[str] | None = None, *, server: str | None = None, all_: bool = False) -> list[str]:
    """Compute which tunnel IDs a removal request refers to; validates references."""
    if all_:
        if server is not None:
            if server not in config.servers:
                raise NotFoundError(f"服务端 {server!r} 不存在", details={"id": server})
            return [tid for tid, t in config.tunnels.items() if t.server == server]
        return list(config.tunnels.keys())
    id_list = list(dict.fromkeys(ids or []))
    if not id_list:
        raise ValidationError("没有指定要删除的隧道 ID；使用 ID、--server 或 --all")
    missing = [tid for tid in id_list if tid not in config.tunnels]
    if missing:
        raise NotFoundError(f"隧道不存在：{', '.join(missing)}", details={"ids": missing})
    return id_list


def remove_tunnels(config: Config, ids: Iterable[str] | None = None, *, server: str | None = None, all_: bool = False) -> list[str]:
    targets = resolve_removal_ids(config, ids, server=server, all_=all_)
    for tid in targets:
        del config.tunnels[tid]
    return targets


# --------------------------------------------------------------------------- port specs (batch add)


def parse_port_spec(spec: str, *, dedupe: bool = True) -> list[int]:
    """Parse '8000,8002,8010-8012' into an order-preserving list of ports.

    With dedupe=True (listen ports) duplicates are dropped. With dedupe=False (target
    ports, which map positionally onto the listen ports) duplicates are kept so that
    several listen ports may forward to the same target port.
    """
    if not isinstance(spec, str) or not spec.strip():
        raise ValidationError("端口列表不能为空")
    ports: list[int] = []
    seen: set[int] = set()
    for part in spec.replace(" ", "").split(","):
        if not part:
            raise ValidationError(f"端口列表格式错误：{spec!r}")
        if "-" in part:
            pieces = part.split("-")
            if len(pieces) != 2 or not pieces[0].isdigit() or not pieces[1].isdigit():
                raise ValidationError(f"端口范围格式错误：{part!r}")
            lo, hi = int(pieces[0]), int(pieces[1])
            if lo > hi:
                raise ValidationError(f"端口范围起点大于终点：{part!r}")
            values = range(lo, hi + 1)
        else:
            if not part.isdigit():
                raise ValidationError(f"端口不是数字：{part!r}")
            values = (int(part),)
        for p in values:
            try:
                validate_port(p, f"端口 {part!r}")
            except ConfigError as exc:
                raise ValidationError(exc.message) from None
            if not dedupe or p not in seen:
                seen.add(p)
                ports.append(p)
    if len(ports) > 1000:
        raise ValidationError("单次批量最多 1000 个端口")
    return ports


def build_port_tunnels(
    *,
    server: str,
    type_: str,
    listen_host: str | None,
    target_host: str | None,
    ports: list[int],
    target_ports: list[int] | None,
    name_prefix: str | None,
    enabled: bool = True,
    description: str | None = None,
) -> list[tuple[str, dict[str, Any]]]:
    """Build (id, tunnel dict) pairs for batch port additions."""
    if not ports:
        raise ValidationError("没有端口")
    if target_ports is not None and len(target_ports) != len(ports):
        raise ValidationError(f"--target-ports 数量（{len(target_ports)}）必须与 --ports 数量（{len(ports)}）一致")
    if type_ == "dynamic":
        if target_host or target_ports is not None:
            raise ValidationError("dynamic（SOCKS5）隧道不需要 target")
        default_listen = "127.0.0.1"
    elif type_ == "local":
        default_listen = "127.0.0.1"
    else:
        default_listen = ""
    lh = default_listen if listen_host is None else listen_host
    prefix = name_prefix or server
    out: list[tuple[str, dict[str, Any]]] = []
    for i, port in enumerate(ports):
        tid = f"{prefix}-{port}"
        data: dict[str, Any] = {
            "server": server,
            "type": type_,
            "listen_host": lh,
            "listen_port": port,
            "enabled": enabled,
        }
        if type_ != "dynamic":
            data["target_host"] = target_host if target_host is not None else "127.0.0.1"
            data["target_port"] = target_ports[i] if target_ports is not None else port
        if description:
            data["description"] = description
        out.append((tid, data))
    return out
