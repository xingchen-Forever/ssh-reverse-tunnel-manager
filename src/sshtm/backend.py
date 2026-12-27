"""Unified command backend: talks to the running daemon when available, otherwise edits the config file directly."""

from __future__ import annotations

import asyncio
import copy
from pathlib import Path
from typing import Any

from . import client
from .config import Config, load_config
from .errors import ConfigError, DaemonNotRunningError, NotFoundError, SshtmError, ValidationError
from .mutations import (
    add_server,
    add_tunnels,
    remove_server,
    remove_tunnels,
    resolve_removal_ids,
    update_server,
    update_tunnel,
)
from .ssh import TrustStore, classify_error, fetch_host_key, resolve_effective_endpoint
from .storage import write_config


class Backend:
    """Executes control operations.

    Online:  forwards to the daemon over its loopback HTTP API (live effect).
    Offline: applies the same mutation to a copy of the config, validates it, writes the
    config atomically and returns a result shaped like the daemon's.
    """

    def __init__(self, config_path: Path, state_dir: Path, *, port_override: int | None = None):
        self.config_path = Path(config_path)
        self.state_dir = Path(state_dir)
        self.port_override = port_override
        self._info: dict[str, Any] | None = None
        self._online: bool | None = None

    # ------------------------------------------------------------------ daemon discovery

    def daemon_info(self) -> dict[str, Any] | None:
        """Return merged daemon info if the daemon for *this config file* is reachable."""
        if self._online is not None:
            return self._info if self._online else None
        info = client.read_daemon_info(self.state_dir)
        alive = client.ping(self.state_dir) if info is not None else None
        if info is None or alive is None:
            self._online = False
            self._info = None
            return None
        # Only use the daemon when it serves the same config file; otherwise edit offline.
        try:
            same = Path(str(info.get("config_path", ""))).resolve() == self.config_path.resolve()
        except OSError:
            same = False
        if not same:
            self._online = False
            self._info = None
            return None
        self._online = True
        self._info = dict(info)
        return self._info

    @property
    def online(self) -> bool:
        return self.daemon_info() is not None

    def reset_cache(self) -> None:
        self._online = None
        self._info = None

    def _rpc(self, op: str, params: dict[str, Any] | None = None, *, timeout: float = 30.0) -> Any:
        return client.rpc(self.state_dir, op, params, timeout=timeout)

    # ------------------------------------------------------------------ offline helpers

    def _load(self) -> Config:
        return load_config(self.config_path)

    def _save(self, cfg: Config) -> None:
        cfg.validate()
        write_config(self.config_path, cfg)

    # ------------------------------------------------------------------ read operations

    def get_config_public(self) -> dict[str, Any]:
        if self.online:
            return self._rpc("get_config")
        cfg = self._load()
        return {"config": cfg.to_public_dict(), "config_path": str(self.config_path)}

    def list_servers(self) -> list[dict[str, Any]]:
        data = self.get_config_public()["config"]
        out = []
        for sid, s in data.get("servers", {}).items():
            out.append({"id": sid, **s})
        return out

    def list_tunnels(self) -> list[dict[str, Any]]:
        if self.online:
            res = self._rpc("list")
            return list(res.get("tunnels", []))
        cfg = self._load()
        return [
            {
                "id": tid,
                "server": t.server,
                "type": t.type,
                "enabled": t.enabled,
                "listen_host": t.listen_host,
                "listen_port": t.listen_port,
                "target_host": t.target_host,
                "target_port": t.target_port,
                "description": t.description,
            }
            for tid, t in cfg.tunnels.items()
        ]

    def status(self) -> dict[str, Any]:
        if not self.online:
            raise DaemonNotRunningError("守护进程未运行；使用 `sshtm start` 后台启动或 `sshtm run` 前台运行")
        return self._rpc("status")

    def logs(self, lines: int = 50, level: str | None = None) -> list[dict[str, Any]]:
        if self.online:
            return list(self._rpc("logs", {"lines": lines, "level": level}).get("logs", []))
        from .logutil import read_log_file_tail

        items = read_log_file_tail(client.daemon_log_path(self.state_dir), lines)
        if level:
            order = ["debug", "info", "warning", "error", "critical"]
            want = order.index(level.lower()) if level.lower() in order else 0
            items = [r for r in items if order.index(r["level"]) >= want]
        return items

    # ------------------------------------------------------------------ mutations

    def _mutate_offline(self, fn) -> Any:
        cfg = self._load()
        candidate = copy.deepcopy(cfg)
        result = fn(candidate)
        self._save(candidate)
        return result

    def add_server(self, sid: str, server: dict[str, Any]) -> dict[str, Any]:
        if self.online:
            return self._rpc("add_server", {"id": sid, "server": server})
        from .config import server_to_dict

        def fn(c: Config):
            srv = add_server(c, sid, server)
            return {"id": sid, "server": server_to_dict(srv)}

        return self._mutate_offline(fn)

    def update_server(self, sid: str, changes: dict[str, Any]) -> dict[str, Any]:
        if self.online:
            return self._rpc("update_server", {"id": sid, "changes": changes})
        from .config import server_to_dict

        def fn(c: Config):
            _old, new = update_server(c, sid, changes)
            return {"id": sid, "server": server_to_dict(new)}

        return self._mutate_offline(fn)

    def remove_server(self, sid: str, *, force: bool = False) -> dict[str, Any]:
        if self.online:
            return self._rpc("remove_server", {"id": sid, "force": force})

        def fn(c: Config):
            removed = remove_server(c, sid, force=force)
            return {"id": sid, "removed_tunnels": removed}

        return self._mutate_offline(fn)

    def add_tunnels(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        if self.online:
            return self._rpc("add_tunnels", {"tunnels": items})
        from .config import tunnel_to_dict

        def fn(c: Config):
            parsed: list[tuple[str | None, dict[str, Any]]] = []
            for it in items:
                d = dict(it)
                tid = d.pop("id", None)
                parsed.append((tid, d))
            added = add_tunnels(c, parsed)
            return {"added": [{"id": tid, "tunnel": tunnel_to_dict(t)} for tid, t in added]}

        return self._mutate_offline(fn)

    def update_tunnel(self, tid: str, changes: dict[str, Any]) -> dict[str, Any]:
        if self.online:
            return self._rpc("update_tunnel", {"id": tid, "changes": changes})
        from .config import tunnel_to_dict

        def fn(c: Config):
            _old, new = update_tunnel(c, tid, changes)
            return {"id": tid, "tunnel": tunnel_to_dict(new)}

        return self._mutate_offline(fn)

    def set_enabled(self, ids: list[str], enabled: bool) -> dict[str, Any]:
        if self.online:
            return self._rpc("set_enabled", {"ids": ids, "enabled": enabled})

        def fn(c: Config):
            missing = [tid for tid in ids if tid not in c.tunnels]
            if missing:
                raise NotFoundError(f"隧道不存在：{', '.join(missing)}", details={"ids": missing})
            for tid in ids:
                update_tunnel(c, tid, {"enabled": enabled})
            return {"ids": ids, "enabled": enabled}

        return self._mutate_offline(fn)

    def remove_tunnels(self, ids: list[str] | None = None, *, server: str | None = None, all_: bool = False) -> dict[str, Any]:
        if self.online:
            params: dict[str, Any] = {"all": all_}
            if ids is not None:
                params["ids"] = ids
            if server is not None:
                params["server"] = server
            return self._rpc("remove_tunnels", params)

        def fn(c: Config):
            targets = resolve_removal_ids(c, ids, server=server, all_=all_)
            removed = remove_tunnels(c, targets)
            return {"removed": removed}

        return self._mutate_offline(fn)

    def restart_tunnel(self, tid: str) -> dict[str, Any]:
        if self.online:
            return self._rpc("restart_tunnel", {"id": tid})
        cfg = self._load()
        if tid not in cfg.tunnels:
            raise NotFoundError(f"隧道 {tid!r} 不存在", details={"id": tid})
        raise DaemonNotRunningError("守护进程未运行；隧道将在守护进程启动后自动建立")

    def reconnect(self, server: str | None = None) -> dict[str, Any]:
        if not self.online:
            raise DaemonNotRunningError("守护进程未运行")
        params: dict[str, Any] = {}
        if server is not None:
            params["server"] = server
        return self._rpc("reconnect", params)

    def trust(self, server: str) -> dict[str, Any]:
        if self.online:
            return self._rpc("trust", {"server": server})
        cfg = self._load()
        if server not in cfg.servers:
            raise NotFoundError(f"服务端 {server!r} 不存在", details={"id": server})
        srv = cfg.servers[server]
        try:
            info = asyncio.run(fetch_host_key(srv))
        except SshtmError:
            raise
        except Exception as exc:
            category, message = classify_error(exc)
            raise SshtmError(f"获取主机密钥失败：{message}", code="host_key_fetch_failed", details={"category": category}) from None
        store = TrustStore(self.state_dir / "known_hosts.json")
        store.record(info.host, info.port, info.algorithm, info.fingerprint)
        return {"server": server, **info.to_dict()}

    def untrust(self, server: str) -> dict[str, Any]:
        if self.online:
            return self._rpc("untrust", {"server": server})
        cfg = self._load()
        if server not in cfg.servers:
            raise NotFoundError(f"服务端 {server!r} 不存在", details={"id": server})
        host, port = resolve_effective_endpoint(cfg.servers[server])
        store = TrustStore(self.state_dir / "known_hosts.json")
        removed = store.remove(host, port)
        return {"server": server, "host": host, "port": port, "removed": removed}
