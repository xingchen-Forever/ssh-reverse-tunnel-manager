"""Daemon core: owns configuration, supervisors, persistence and the control API."""

from __future__ import annotations

import asyncio
import copy
import hmac
import json
import logging
import os
import secrets
import time
from pathlib import Path
from typing import Any

from . import __version__
from .config import Config, ServerConfig, TunnelConfig, config_from_dict, server_from_dict
from .errors import (
    ConfigError,
    ConflictError,
    DaemonAlreadyRunningError,
    NotFoundError,
    SshtmError,
    ValidationError,
)
from .logutil import RingBufferHandler
from .mutations import (
    add_server,
    add_tunnels,
    remove_server,
    remove_tunnels,
    resolve_removal_ids,
    update_server,
    update_tunnel,
)
from .runtime import ServerSupervisor
from .ssh import TrustStore, classify_error, fetch_host_key
from .storage import write_config, write_json_atomic

logger = logging.getLogger("sshtm.daemon")

CONTROL_TOKEN_FILE = "control.token"
DAEMON_INFO_FILE = "daemon.json"
LOCK_FILE = "daemon.lock"


class Daemon:
    def __init__(self, cfg: Config, *, config_path: Path, state_dir: Path, ring: RingBufferHandler | None = None, port_override: int | None = None, host_override: str | None = None):
        cfg.validate()
        self.cfg = cfg
        self.config_path = Path(config_path)
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.ring = ring or RingBufferHandler()
        self.trust_store = TrustStore(self.state_dir / "known_hosts.json")
        self.supervisors: dict[str, ServerSupervisor] = {}
        self._lock = asyncio.Lock()
        self._shutdown_event = asyncio.Event()
        self._server: asyncio.AbstractServer | None = None
        self.token: str = ""
        self.started_at = time.time()
        self.host = host_override or cfg.daemon.host
        # port_override=0 explicitly requests an OS-assigned ephemeral control port.
        self.port = cfg.daemon.port if port_override is None else int(port_override)
        self._stopping = False
        self._lock_file: Path | None = None
        self._control_handler = None

    # ------------------------------------------------------------------ setup

    def _init_supervisors(self) -> None:
        for sid, srv in self.cfg.servers.items():
            sup = ServerSupervisor(self, sid, srv)
            self.supervisors[sid] = sup
        for tid, tun in self.cfg.tunnels.items():
            sup = self.supervisors.get(tun.server)
            if sup is not None:
                sup.attach_initial(tid, tun)

    async def start(self) -> None:
        """Acquire the state-dir lock, start the control listener and supervisors."""
        self.state_dir.mkdir(parents=True, exist_ok=True)
        lock_path = self.state_dir / LOCK_FILE
        # Refuse to run twice against the same state directory.
        existing = self._read_daemon_info()
        if existing is not None and existing.get("pid") != os.getpid():
            if _port_open(str(existing.get("host", "127.0.0.1")), int(existing.get("port", 0))):
                raise DaemonAlreadyRunningError(f"已有守护进程在运行（PID {existing.get('pid')}，端口 {existing.get('port')}）")
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            self._lock_file = lock_path
        except FileExistsError:
            # Stale lock from a dead process: verify pid then replace.
            try:
                old_pid = int(lock_path.read_text(encoding="utf-8").strip() or "0")
            except (OSError, ValueError):
                old_pid = 0
            if old_pid and old_pid != os.getpid() and _pid_alive(old_pid):
                raise DaemonAlreadyRunningError(f"已有守护进程在运行（PID {old_pid}）") from None
            try:
                lock_path.unlink()
            except OSError:
                pass
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            self._lock_file = lock_path

        self._init_supervisors()
        # Token is regenerated on every start; only the owner of the state dir can read it.
        self.token = secrets.token_urlsafe(32)
        token_path = self.state_dir / CONTROL_TOKEN_FILE
        token_path.write_text(self.token, encoding="utf-8")
        try:
            os.chmod(token_path, 0o600)
        except OSError:
            pass
        try:
            self._server = await asyncio.start_server(self._handle_conn, self.host, self.port)
        except OSError as exc:
            self._release_lock()
            raise DaemonAlreadyRunningError(f"无法监听控制端口 {self.host}:{self.port}：{exc}") from exc
        self.port = self._server.sockets[0].getsockname()[1]
        info = {
            "host": self.host,
            "port": self.port,
            "pid": os.getpid(),
            "started_at": self.started_at,
            "version": __version__,
            "config_path": str(self.config_path),
        }
        write_json_atomic(self.state_dir / DAEMON_INFO_FILE, info)
        for sup in self.supervisors.values():
            sup.start()
        logger.info("sshtm 守护进程已启动（PID %s，控制接口 %s:%s，配置 %s）", os.getpid(), self.host, self.port, self.config_path)

    def _release_lock(self) -> None:
        if self._lock_file is not None:
            try:
                if self._lock_file.exists() and self._lock_file.read_text(encoding="utf-8").strip() == str(os.getpid()):
                    self._lock_file.unlink()
            except OSError:
                pass
            self._lock_file = None
        try:
            info = self._read_daemon_info()
            if info and info.get("pid") == os.getpid():
                (self.state_dir / DAEMON_INFO_FILE).unlink()
        except OSError:
            pass
        try:
            (self.state_dir / CONTROL_TOKEN_FILE).unlink()
        except OSError:
            pass

    def _read_daemon_info(self) -> dict[str, Any] | None:
        try:
            data = json.loads((self.state_dir / DAEMON_INFO_FILE).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    async def run_forever(self) -> None:
        await self.start()
        try:
            await self._shutdown_event.wait()
        finally:
            await self.shutdown()

    async def shutdown(self) -> None:
        if self._stopping:
            return
        self._stopping = True
        logger.info("正在停止守护进程…")
        if self._server is not None:
            self._server.close()
        sups = list(self.supervisors.values())
        await asyncio.gather(*(s.stop() for s in sups), return_exceptions=True)
        if self._server is not None:
            try:
                await asyncio.wait_for(self._server.wait_closed(), timeout=2.0)
            except Exception:
                pass
        self._release_lock()
        self._shutdown_event.set()
        logger.info("守护进程已停止")

    # ------------------------------------------------------------------ control transport

    async def _handle_conn(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            status, payload = await self._read_and_dispatch(reader)
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("控制连接处理异常：%s", exc)
            status, payload = 500, {"ok": False, "error": {"code": "internal_error", "message": "内部错误", "details": {}}}
        try:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            reason = {200: "OK", 400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed", 409: "Conflict", 500: "Internal Server Error"}.get(status, "OK")
            head = f"HTTP/1.1 {status} {reason}\r\nContent-Type: application/json; charset=utf-8\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
            writer.write(head + body)
            await writer.drain()
        except Exception:
            pass
        finally:
            try:
                writer.close()
                # Flush and shut down gracefully; an immediate close can reset the
                # connection on Windows before the peer has read the response.
                await asyncio.wait_for(writer.wait_closed(), timeout=2.0)
            except Exception:
                pass

    async def _read_and_dispatch(self, reader: asyncio.StreamReader) -> tuple[int, dict[str, Any]]:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10.0)
        except Exception:
            return 400, {"ok": False, "error": {"code": "bad_request", "message": "请求格式错误", "details": {}}}
        lines = head.decode("latin-1").split("\r\n")
        parts = lines[0].split(" ")
        if len(parts) < 2:
            return 400, {"ok": False, "error": {"code": "bad_request", "message": "请求行错误", "details": {}}}
        method, path = parts[0].upper(), parts[1].split("?")[0]
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        if method == "GET" and path == "/health":
            return 200, {"ok": True, "result": {"status": "ok", "pid": os.getpid(), "version": __version__}}
        if path != "/rpc" or method != "POST":
            return 404, {"ok": False, "error": {"code": "not_found", "message": "未知接口", "details": {}}}
        token = headers.get("x-sshtm-token", "")
        if not self.token or not hmac.compare_digest(token.encode(), self.token.encode()):
            return 401, {"ok": False, "error": {"code": "unauthorized", "message": "控制令牌无效（守护进程可能已重启，请重新读取控制令牌）", "details": {}}}
        try:
            length = int(headers.get("content-length", "0"))
        except ValueError:
            return 400, {"ok": False, "error": {"code": "bad_request", "message": "Content-Length 非法", "details": {}}}
        if length < 0 or length > 8 * 1024 * 1024:
            return 400, {"ok": False, "error": {"code": "bad_request", "message": "请求体过大", "details": {}}}
        try:
            raw = await asyncio.wait_for(reader.readexactly(length), timeout=10.0) if length else b"{}"
            request = json.loads(raw.decode("utf-8"))
        except Exception:
            return 400, {"ok": False, "error": {"code": "bad_request", "message": "请求体不是合法 JSON", "details": {}}}
        if not isinstance(request, dict) or not isinstance(request.get("op"), str):
            return 400, {"ok": False, "error": {"code": "bad_request", "message": "缺少 op 字段", "details": {}}}
        params = request.get("params") or {}
        if not isinstance(params, dict):
            return 400, {"ok": False, "error": {"code": "bad_request", "message": "params 必须是对象", "details": {}}}
        return await self.dispatch(request["op"], params)

    async def dispatch(self, op: str, params: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        params = params or {}
        handler = getattr(self, f"op_{op}", None)
        if handler is None or op.startswith("_"):
            return 400, {"ok": False, "error": {"code": "unknown_op", "message": f"未知操作 {op!r}", "details": {}}}
        try:
            result = await handler(params)
            return 200, {"ok": True, "result": result}
        except SshtmError as exc:
            return _status_for(exc), {"ok": False, "error": exc.to_dict()}
        except Exception as exc:  # pragma: no cover - defensive
            logger.exception("操作 %s 失败", op)
            category, message = classify_error(exc)
            return 500, {"ok": False, "error": {"code": "internal_error", "message": message, "details": {"category": category}}}

    # ------------------------------------------------------------------ read ops

    async def op_ping(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"pong": True, "pid": os.getpid(), "version": __version__}

    async def op_status(self, params: dict[str, Any]) -> dict[str, Any]:
        servers = [self.supervisors[sid].to_dict() for sid in self.cfg.servers if sid in self.supervisors]
        tunnels: list[dict[str, Any]] = []
        for s in servers:
            tunnels.extend(s["tunnels"])
        return {
            "pid": os.getpid(),
            "version": __version__,
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.started_at)),
            "uptime_seconds": round(time.time() - self.started_at, 1),
            "config_path": str(self.config_path),
            "state_dir": str(self.state_dir),
            "control": {"host": self.host, "port": self.port},
            "servers": servers,
            "tunnels": tunnels,
            "summary": {
                "servers": len(servers),
                "servers_connected": sum(1 for s in servers if s["connected"]),
                "tunnels": len(tunnels),
                "tunnels_active": sum(1 for t in tunnels if t["state"] == "active"),
                "tunnels_enabled": sum(1 for t in tunnels if t["enabled"]),
                "tunnels_retrying": sum(1 for t in tunnels if t["state"] in ("retrying", "connecting")),
            },
        }

    async def op_list(self, params: dict[str, Any]) -> dict[str, Any]:
        return {
            "servers": [{"id": sid, "host": s.host, "port": s.port, "user": s.user} for sid, s in self.cfg.servers.items()],
            "tunnels": [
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
                for tid, t in self.cfg.tunnels.items()
            ],
        }

    async def op_get_config(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"config": self.cfg.to_public_dict(), "config_path": str(self.config_path)}

    async def op_logs(self, params: dict[str, Any]) -> dict[str, Any]:
        n = params.get("lines", 50)
        if not isinstance(n, int) or isinstance(n, bool) or n < 0:
            raise ValidationError("lines 必须是非负整数")
        level = params.get("level")
        if level is not None and (not isinstance(level, str) or level.lower() not in ("debug", "info", "warning", "error", "critical")):
            raise ValidationError("level 必须是 debug/info/warning/error/critical")
        return {"logs": self.ring.tail(min(n, 1000), level.lower() if level else None)}

    # ------------------------------------------------------------------ mutation plumbing

    async def _mutate(self, fn) -> Any:
        """Run `fn(candidate_config)` under the mutation lock; persist, then swap in.

        `fn` mutates a deep copy and returns (result, apply_callable) where apply is an
        async callable that updates runtime supervisors to match the new config.
        """
        async with self._lock:
            candidate = copy.deepcopy(self.cfg)
            result, apply = await fn(candidate)
            candidate.validate()
            # Persist first: if the file cannot be written the in-memory/runtime state is unchanged.
            write_config(self.config_path, candidate)
            self.cfg = candidate
            if apply is not None:
                await apply()
            return result

    def _sup(self, sid: str) -> ServerSupervisor:
        sup = self.supervisors.get(sid)
        if sup is None:
            raise NotFoundError(f"服务端 {sid!r} 不存在", details={"id": sid})
        return sup

    # ------------------------------------------------------------------ server ops

    async def op_add_server(self, params: dict[str, Any]) -> dict[str, Any]:
        sid = params.get("id")
        data = params.get("server")
        if not isinstance(sid, str) or not isinstance(data, dict):
            raise ValidationError("add_server 需要 id（字符串）与 server（对象）")

        async def fn(candidate: Config):
            srv = add_server(candidate, sid, data)

            async def apply() -> None:
                sup = ServerSupervisor(self, sid, srv)
                self.supervisors[sid] = sup
                sup.start()

            return {"id": sid, "server": _server_public(srv)}, apply

        return await self._mutate(fn)

    async def op_update_server(self, params: dict[str, Any]) -> dict[str, Any]:
        sid = params.get("id")
        changes = params.get("changes")
        if not isinstance(sid, str) or not isinstance(changes, dict):
            raise ValidationError("update_server 需要 id 与 changes（对象）")

        async def fn(candidate: Config):
            _old, new = update_server(candidate, sid, changes)
            # Tunnels belonging to this server keep their config; rebuild supervisor with new server settings.
            attached = [(tid, candidate.tunnels[tid]) for tid in candidate.tunnels if candidate.tunnels[tid].server == sid]

            async def apply() -> None:
                old_sup = self.supervisors.pop(sid, None)
                if old_sup is not None:
                    await old_sup.stop()
                sup = ServerSupervisor(self, sid, new)
                for tid, tcfg in attached:
                    sup.attach_initial(tid, tcfg)
                self.supervisors[sid] = sup
                sup.start()

            return {"id": sid, "server": _server_public(new)}, apply

        return await self._mutate(fn)

    async def op_remove_server(self, params: dict[str, Any]) -> dict[str, Any]:
        sid = params.get("id")
        force = bool(params.get("force", False))
        if not isinstance(sid, str):
            raise ValidationError("remove_server 需要 id")

        async def fn(candidate: Config):
            removed_tunnels = remove_server(candidate, sid, force=force)

            async def apply() -> None:
                sup = self.supervisors.pop(sid, None)
                if sup is not None:
                    await sup.stop()

            return {"id": sid, "removed_tunnels": removed_tunnels}, apply

        return await self._mutate(fn)

    # ------------------------------------------------------------------ tunnel ops

    async def op_add_tunnels(self, params: dict[str, Any]) -> dict[str, Any]:
        items = params.get("tunnels")
        if not isinstance(items, list) or not items:
            raise ValidationError("add_tunnels 需要非空的 tunnels 列表")
        parsed: list[tuple[str | None, dict[str, Any]]] = []
        for item in items:
            if not isinstance(item, dict):
                raise ValidationError("tunnels 的元素必须是对象")
            data = dict(item)
            tid = data.pop("id", None)
            if tid is not None and not isinstance(tid, str):
                raise ValidationError("隧道 id 必须是字符串")
            parsed.append((tid, data))

        async def fn(candidate: Config):
            added = add_tunnels(candidate, parsed)
            new_tunnels = [(tid, candidate.tunnels[tid]) for tid, _ in added]

            async def apply() -> None:
                for tid, tcfg in new_tunnels:
                    self._sup(tcfg.server).add_tunnel(tid, tcfg)

            return {"added": [{"id": tid, "tunnel": _tunnel_public(t)} for tid, t in new_tunnels]}, apply

        return await self._mutate(fn)

    async def op_update_tunnel(self, params: dict[str, Any]) -> dict[str, Any]:
        tid = params.get("id")
        changes = params.get("changes")
        if not isinstance(tid, str) or not isinstance(changes, dict):
            raise ValidationError("update_tunnel 需要 id 与 changes（对象）")

        async def fn(candidate: Config):
            old, new = update_tunnel(candidate, tid, changes)

            async def apply() -> None:
                if old.server == new.server:
                    await self._sup(new.server).update_tunnel(tid, new)
                else:
                    await self._sup(old.server).remove_tunnel(tid)
                    self._sup(new.server).add_tunnel(tid, new)

            return {"id": tid, "tunnel": _tunnel_public(new)}, apply

        return await self._mutate(fn)

    async def op_set_enabled(self, params: dict[str, Any]) -> dict[str, Any]:
        ids = params.get("ids")
        enabled = params.get("enabled")
        if not isinstance(ids, list) or not ids or not all(isinstance(x, str) for x in ids):
            raise ValidationError("set_enabled 需要非空 ids 列表")
        if not isinstance(enabled, bool):
            raise ValidationError("set_enabled 需要布尔值 enabled")
        ids = list(dict.fromkeys(ids))

        async def fn(candidate: Config):
            missing = [tid for tid in ids if tid not in candidate.tunnels]
            if missing:
                raise NotFoundError(f"隧道不存在：{', '.join(missing)}", details={"ids": missing})
            updated: list[tuple[str, TunnelConfig]] = []
            for tid in ids:
                old, new = update_tunnel(candidate, tid, {"enabled": enabled})
                updated.append((tid, new))

            async def apply() -> None:
                for tid, new in updated:
                    await self._sup(new.server).update_tunnel(tid, new)

            return {"ids": ids, "enabled": enabled}, apply

        return await self._mutate(fn)

    async def op_remove_tunnels(self, params: dict[str, Any]) -> dict[str, Any]:
        ids = params.get("ids")
        server = params.get("server")
        all_ = bool(params.get("all", False))
        if ids is not None and (not isinstance(ids, list) or not all(isinstance(x, str) for x in ids)):
            raise ValidationError("ids 必须是字符串列表")
        if server is not None and not isinstance(server, str):
            raise ValidationError("server 必须是字符串")

        async def fn(candidate: Config):
            targets = resolve_removal_ids(candidate, ids, server=server, all_=all_)
            owner = {tid: candidate.tunnels[tid].server for tid in targets}
            removed = remove_tunnels(candidate, targets)

            async def apply() -> None:
                for tid in removed:
                    sup = self.supervisors.get(owner[tid])
                    if sup is not None:
                        await sup.remove_tunnel(tid)

            return {"removed": removed}, apply

        return await self._mutate(fn)

    async def op_restart_tunnel(self, params: dict[str, Any]) -> dict[str, Any]:
        tid = params.get("id")
        if not isinstance(tid, str):
            raise ValidationError("restart_tunnel 需要 id")
        if tid not in self.cfg.tunnels:
            raise NotFoundError(f"隧道 {tid!r} 不存在", details={"id": tid})
        tun = self.cfg.tunnels[tid]
        sup = self._sup(tun.server)
        if not tun.enabled:
            return {"id": tid, "restarted": False, "reason": "disabled"}
        if sup.state != "connected":
            sup.request_reconnect()
            return {"id": tid, "restarted": True, "reconnected": True}
        await sup.restart_tunnel(tid)
        return {"id": tid, "restarted": True}

    # ------------------------------------------------------------------ server-level actions

    async def op_reconnect(self, params: dict[str, Any]) -> dict[str, Any]:
        server = params.get("server")
        if server is not None:
            if not isinstance(server, str):
                raise ValidationError("server 必须是字符串")
            targets = [self._sup(server)]
        else:
            targets = list(self.supervisors.values())
        affected: list[str] = []
        for sup in targets:
            if any(t.config.enabled for t in sup.tunnels):
                sup.request_reconnect()
                affected.append(sup.server_id)
        return {"reconnect_requested": affected}

    async def op_trust(self, params: dict[str, Any]) -> dict[str, Any]:
        sid = params.get("server")
        if not isinstance(sid, str):
            raise ValidationError("trust 需要 server")
        if sid not in self.cfg.servers:
            raise NotFoundError(f"服务端 {sid!r} 不存在", details={"id": sid})
        srv = self.cfg.servers[sid]
        try:
            info = await fetch_host_key(srv)
        except SshtmError:
            raise
        except Exception as exc:
            category, message = classify_error(exc)
            raise SshtmError(f"获取主机密钥失败：{message}", code="host_key_fetch_failed", details={"category": category}) from None
        async with self._lock:
            self.trust_store.record(info.host, info.port, info.algorithm, info.fingerprint)
        logger.info("已固定服务端 %s（%s:%s）主机密钥指纹 %s", sid, info.host, info.port, info.fingerprint)
        return {"server": sid, **info.to_dict()}

    async def op_untrust(self, params: dict[str, Any]) -> dict[str, Any]:
        sid = params.get("server")
        if not isinstance(sid, str):
            raise ValidationError("untrust 需要 server")
        if sid not in self.cfg.servers:
            raise NotFoundError(f"服务端 {sid!r} 不存在", details={"id": sid})
        from .ssh import resolve_effective_endpoint

        host, port = resolve_effective_endpoint(self.cfg.servers[sid])
        async with self._lock:
            removed = self.trust_store.remove(host, port)
        return {"server": sid, "host": host, "port": port, "removed": removed}

    async def op_shutdown(self, params: dict[str, Any]) -> dict[str, Any]:
        logger.info("收到停止请求")
        # Respond first; shutdown proceeds asynchronously.
        asyncio.get_running_loop().call_later(0.05, self._request_shutdown)
        return {"stopping": True, "pid": os.getpid()}

    def _request_shutdown(self) -> None:
        self._shutdown_event.set()


def _server_public(srv: ServerConfig) -> dict[str, Any]:
    from .config import server_to_dict

    return server_to_dict(srv)


def _tunnel_public(tun: TunnelConfig) -> dict[str, Any]:
    from .config import tunnel_to_dict

    return tunnel_to_dict(tun)


def _status_for(exc: SshtmError) -> int:
    code = exc.code
    if code in ("not_found",):
        return 404
    if code in ("conflict", "validation_error", "config_error"):
        return 409 if code == "conflict" else 400
    return 400


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False
    except Exception:
        return False


def _port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    import socket

    if not port:
        return False
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False
