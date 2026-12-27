"""Runtime supervision: one ServerSupervisor per SSH server, one TunnelRuntime per tunnel.

Design summary
--------------
* A ServerSupervisor owns exactly one live SSH connection at a time (plus its jump
  chain) and the tunnel workers that run on top of it.
* Tunnel workers (`_tunnel_worker`) establish one forwarding listener. If the listener
  cannot be established (e.g. remote port already in use) the worker retries with its
  own exponential backoff while the SSH connection stays up, so other tunnels on the
  same server are unaffected.
* When the SSH connection drops, all workers end; the supervisor closes the bundle and
  reconnects with exponential backoff. A connection that stayed up for at least
  `stable_after` seconds resets the backoff.
* An explicit reconnect request or a server configuration change resets the backoff and
  reconnects immediately. With no enabled tunnels the supervisor stays `idle` without
  holding a connection.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

from .backoff import Backoff
from .config import ServerConfig, TunnelConfig
from .ssh import ConnectionBundle, classify_error, open_connection, resolve_effective_endpoint

if TYPE_CHECKING:  # pragma: no cover
    from .daemon import Daemon

logger = logging.getLogger("sshtm.runtime")

# Tunnel states
PENDING = "pending"
CONNECTING = "connecting"
ACTIVE = "active"
RETRYING = "retrying"
DISABLED = "disabled"
STOPPED = "stopped"

# Server states
S_IDLE = "idle"
S_CONNECTING = "connecting"
S_CONNECTED = "connected"
S_RETRYING = "retrying"
S_STOPPED = "stopped"


def fmt_time(ts: float | None) -> str | None:
    if ts is None:
        return None
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def make_error(exc: BaseException) -> dict[str, Any]:
    category, message = classify_error(exc)
    return {"category": category, "message": message, "at": fmt_time(time.time()), "at_ts": time.time()}


class TunnelRuntime:
    def __init__(self, config: TunnelConfig, supervisor: "ServerSupervisor"):
        self.config = config
        self.supervisor = supervisor
        self.state = PENDING if config.enabled else DISABLED
        self.last_error: dict[str, Any] | None = None
        self.retry_count = 0
        self.next_retry_at: float | None = None
        self.active_since: float | None = None
        self.bound_port: int | None = None
        self.listener: Any | None = None
        self.task: asyncio.Task[None] | None = None
        self.stop_event: asyncio.Event | None = None

    @property
    def id(self) -> str:
        return self.supervisor._tunnel_ids[self]  # type: ignore[index]

    def set_state(self, state: str) -> None:
        self.state = state
        if state != ACTIVE:
            self.bound_port = None
            if state in (DISABLED, RETRYING, CONNECTING):
                self.active_since = None

    def to_dict(self) -> dict[str, Any]:
        cfg = self.config
        return {
            "id": self.id,
            "server": cfg.server,
            "type": cfg.type,
            "enabled": cfg.enabled,
            "state": self.state,
            "listen_host": cfg.listen_host,
            "listen_port": cfg.listen_port,
            "bound_port": self.bound_port,
            "target_host": cfg.target_host,
            "target_port": cfg.target_port,
            "description": cfg.description,
            "active_since": fmt_time(self.active_since),
            "retry_count": self.retry_count,
            "next_retry": fmt_time(self.next_retry_at),
            "last_error": self.last_error,
        }


class ServerSupervisor:
    def __init__(self, daemon: "Daemon", server_id: str, cfg: ServerConfig):
        self.daemon = daemon
        self.server_id = server_id
        self.cfg = cfg
        self.state = S_STOPPED
        self.bundle: ConnectionBundle | None = None
        self.conn: Any | None = None
        self.task: asyncio.Task[None] | None = None
        self.tunnels: list[TunnelRuntime] = []
        self._tunnel_ids: dict[TunnelRuntime, str] = {}
        self._tunnel_by_id: dict[str, TunnelRuntime] = {}
        self.last_error: dict[str, Any] | None = None
        self.retry_count = 0
        self.connected_at: float | None = None
        self.connected_since: float | None = None
        self.next_retry_at: float | None = None
        self._stopping = False
        self._stop_event = asyncio.Event()
        self._changed = asyncio.Event()
        self._restart_requested = False
        self._conn_closed: asyncio.Event | None = None

    # ------------------------------------------------------------------ helpers

    def _enabled(self) -> list[TunnelRuntime]:
        return [t for t in self.tunnels if t.config.enabled]

    def _set_state(self, state: str, *, connected_at: float | None = None) -> None:
        self.state = state
        if state == S_CONNECTED:
            self.connected_since = connected_at
        elif state in (S_IDLE, S_STOPPED, S_RETRYING, S_CONNECTING):
            self.connected_since = None
            if state != S_RETRYING:
                self.next_retry_at = None

    def _wake(self) -> None:
        self._changed.set()

    def request_reconnect(self) -> None:
        self._restart_requested = True
        self._changed.set()

    def attach_initial(self, tid: str, cfg: TunnelConfig) -> TunnelRuntime:
        tun = TunnelRuntime(cfg, self)
        self.tunnels.append(tun)
        self._tunnel_ids[tun] = tid
        self._tunnel_by_id[tid] = tun
        return tun

    def start(self) -> None:
        if self.task is None or self.task.done():
            self._stopping = False
            self._stop_event = asyncio.Event()
            self.task = asyncio.create_task(self._run(), name=f"server-{self.server_id}")

    # ------------------------------------------------------------------ tunnel lifecycle

    def _spawn_worker(self, tun: TunnelRuntime) -> None:
        if self.conn is None or self._conn_closed is None:
            return
        if tun.task is not None and not tun.task.done():
            return
        tun.stop_event = asyncio.Event()
        tun.task = asyncio.create_task(
            self._tunnel_worker(tun, self.conn, self._conn_closed, tun.stop_event),
            name=f"tunnel-{self.server_id}-{self._tunnel_ids[tun]}",
        )

    async def _stop_worker(self, tun: TunnelRuntime) -> None:
        if tun.stop_event is not None:
            tun.stop_event.set()
        task = tun.task
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=3.0)
            except asyncio.TimeoutError:
                task.cancel()
                try:
                    await asyncio.wait_for(asyncio.shield(task), timeout=2.0)
                except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                    pass
            except (asyncio.CancelledError, Exception):
                pass
        tun.task = None
        tun.stop_event = None
        tun.listener = None

    async def _establish(self, tun: TunnelRuntime, conn: Any) -> Any:
        cfg = tun.config
        if cfg.type == "remote":
            host = "" if cfg.listen_host in ("*", "") else cfg.listen_host
            return await conn.forward_remote_port(host, cfg.listen_port, cfg.target_host, cfg.target_port)
        if cfg.type == "local":
            host = cfg.listen_host or "0.0.0.0"
            return await conn.forward_local_port(host, cfg.listen_port, cfg.target_host, cfg.target_port)
        if cfg.type == "dynamic":
            return await conn.forward_socks(cfg.listen_host, cfg.listen_port)
        raise ValueError(f"unknown tunnel type {cfg.type!r}")

    async def _close_listener(self, listener: Any, conn: Any) -> None:
        try:
            listener.close()
        except Exception:
            pass
        try:
            if conn is None or not conn.is_closed():
                await asyncio.wait_for(listener.wait_closed(), timeout=1.5)
        except Exception:
            pass

    async def _tunnel_worker(self, tun: TunnelRuntime, conn: Any, conn_closed: asyncio.Event, stop_event: asyncio.Event) -> None:
        dcfg = self.daemon.cfg.daemon
        tid = self._tunnel_ids[tun]
        backoff = Backoff(base=min(dcfg.reconnect_min_delay, 2.0), maximum=dcfg.reconnect_max_delay, factor=dcfg.reconnect_factor, jitter=dcfg.reconnect_jitter)
        listener: Any | None = None
        try:
            while not stop_event.is_set() and not conn_closed.is_set() and not conn.is_closed():
                tun.set_state(CONNECTING)
                try:
                    listener = await self._establish(tun, conn)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if stop_event.is_set() or conn_closed.is_set() or conn.is_closed():
                        return
                    err = make_error(exc)
                    delay = backoff.next_delay()
                    tun.retry_count = backoff.failures
                    tun.last_error = err
                    tun.next_retry_at = time.time() + delay
                    tun.set_state(RETRYING)
                    logger.warning(
                        "隧道 %s（%s）建立失败[%s]：%s；%.1f 秒后重试（第 %d 次）",
                        tid, tun.config.describe(), err["category"], err["message"], delay, backoff.failures,
                    )
                    try:
                        await asyncio.wait_for(stop_event.wait(), timeout=delay)
                        return  # stop requested during backoff
                    except asyncio.TimeoutError:
                        pass
                    continue
                # established
                tun.listener = listener
                try:
                    port = listener.get_port()
                    if port:
                        tun.bound_port = int(port)
                except Exception:
                    tun.bound_port = None
                tun.retry_count = 0
                tun.next_retry_at = None
                tun.last_error = None
                tun.active_since = time.time()
                tun.set_state(ACTIVE)
                logger.info("隧道 %s 已建立：%s（绑定端口 %s）", tid, tun.config.describe(), tun.bound_port)
                wait_stop = asyncio.create_task(stop_event.wait())
                wait_closed = asyncio.create_task(conn_closed.wait())
                try:
                    await asyncio.wait({wait_stop, wait_closed}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for w in (wait_stop, wait_closed):
                        if not w.done():
                            w.cancel()
                    await asyncio.gather(wait_stop, wait_closed, return_exceptions=True)
                tun.listener = None
                await self._close_listener(listener, conn)
                listener = None
                if stop_event.is_set():
                    logger.info("隧道 %s 已停止", tid)
                return
        finally:
            if listener is not None:
                tun.listener = None
                await self._close_listener(listener, conn)

    def _start_tunnels_on_conn(self) -> None:
        for tun in self.tunnels:
            if tun.config.enabled:
                if tun.task is None or tun.task.done():
                    self._spawn_worker(tun)
            else:
                tun.set_state(DISABLED)

    async def _stop_all_workers(self) -> None:
        workers = [t for t in self.tunnels if t.task is not None]
        for t in self.tunnels:
            if t.stop_event is not None:
                t.stop_event.set()
        tasks = [t.task for t in workers if t.task is not None]
        if tasks:
            done, pending = await asyncio.wait(tasks, timeout=3.0)
            for p in pending:
                p.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        for t in self.tunnels:
            t.task = None
            t.stop_event = None
            t.listener = None
            t.bound_port = None
            t.active_since = None

    # ------------------------------------------------------------------ live mutations

    def add_tunnel(self, tid: str, cfg: TunnelConfig) -> None:
        tun = self.attach_initial(tid, cfg)
        if not cfg.enabled:
            tun.set_state(DISABLED)
        elif self.state == S_CONNECTED and self.conn is not None:
            tun.set_state(CONNECTING)
            self._spawn_worker(tun)
        self._wake()

    async def remove_tunnel(self, tid: str) -> bool:
        tun = self._tunnel_by_id.pop(tid, None)
        if tun is None:
            return False
        await self._stop_worker(tun)
        if tun in self.tunnels:
            self.tunnels.remove(tun)
        self._tunnel_ids.pop(tun, None)
        self._wake()
        return True

    async def update_tunnel(self, tid: str, cfg: TunnelConfig) -> None:
        tun = self._tunnel_by_id.get(tid)
        if tun is None:
            self.add_tunnel(tid, cfg)
            return
        old = tun.config
        restart = (
            old.type != cfg.type
            or old.listen_host != cfg.listen_host
            or old.listen_port != cfg.listen_port
            or old.target_host != cfg.target_host
            or old.target_port != cfg.target_port
        )
        was_enabled = old.enabled
        tun.config = cfg
        if not cfg.enabled:
            await self._stop_worker(tun)
            tun.set_state(DISABLED)
            tun.last_error = None
            tun.retry_count = 0
            tun.next_retry_at = None
            tun.active_since = None
        elif restart or not was_enabled:
            await self._stop_worker(tun)
            tun.last_error = None
            tun.retry_count = 0
            tun.next_retry_at = None
            tun.active_since = None
            if self.state == S_CONNECTED and self.conn is not None:
                tun.set_state(CONNECTING)
                self._spawn_worker(tun)
            else:
                tun.set_state(CONNECTING if cfg.enabled else DISABLED)
        self._wake()

    async def restart_tunnel(self, tid: str) -> None:
        tun = self._tunnel_by_id.get(tid)
        if tun is None or not tun.config.enabled:
            return
        await self._stop_worker(tun)
        tun.last_error = None
        tun.retry_count = 0
        tun.next_retry_at = None
        if self.state == S_CONNECTED and self.conn is not None:
            tun.set_state(CONNECTING)
            self._spawn_worker(tun)

    # ------------------------------------------------------------------ main loop

    async def _watch_closed(self, conn: Any, ev: asyncio.Event) -> None:
        try:
            await conn.wait_closed()
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        finally:
            ev.set()
            self._changed.set()

    async def _sleep_or_wake(self, delay: float) -> None:
        """Sleep up to `delay` seconds; return early when woken by config change / stop."""
        self._changed.clear()
        if self._stopping or self._restart_requested or self._changed.is_set():
            return
        try:
            await asyncio.wait_for(self._changed.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass

    async def _run(self) -> None:
        dcfg = self.daemon.cfg.daemon
        backoff = Backoff(base=dcfg.reconnect_min_delay, maximum=dcfg.reconnect_max_delay, factor=dcfg.reconnect_factor, jitter=dcfg.reconnect_jitter)
        try:
            while not self._stopping:
                wanted = self._enabled()
                if not wanted:
                    self._set_state(S_IDLE)
                    self._changed.clear()
                    await self._changed.wait()
                    continue
                # ---- connect phase ----
                self._set_state(S_CONNECTING)
                self.next_retry_at = None
                for t in wanted:
                    if t.state != ACTIVE:
                        t.set_state(CONNECTING)
                self._changed.clear()
                self._restart_requested = False
                logger.info("正在连接服务端 %s（%s:%s）", self.server_id, self.cfg.host, self.cfg.port)
                try:
                    bundle = await open_connection(self.cfg, trust_store=self.daemon.trust_store)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if self._stopping:
                        break
                    err = make_error(exc)
                    delay = backoff.next_delay()
                    self.retry_count = backoff.failures
                    self.last_error = err
                    self.next_retry_at = time.time() + delay
                    self._set_state(S_RETRYING)
                    for t in self._enabled():
                        t.set_state(RETRYING)
                        t.last_error = err
                        t.next_retry_at = self.next_retry_at
                    logger.warning(
                        "服务端 %s 连接失败[%s]：%s；%.1f 秒后重连（第 %d 次）",
                        self.server_id, err["category"], err["message"], delay, backoff.failures,
                    )
                    await self._sleep_or_wake(delay)
                    if self._restart_requested:
                        self._restart_requested = False
                        backoff.reset()
                        self.retry_count = 0
                    continue
                # ---- connected ----
                self.bundle = bundle
                self.conn = bundle.conn
                conn_closed = asyncio.Event()
                self._conn_closed = conn_closed
                self.connected_at = time.time()
                self.retry_count = 0
                self.last_error = None
                self.next_retry_at = None
                self._set_state(S_CONNECTED, connected_at=self.connected_at)
                logger.info("服务端 %s 已连接（%s:%s）", self.server_id, self.cfg.host, self.cfg.port)
                watcher = asyncio.create_task(self._watch_closed(self.conn, conn_closed), name=f"watch-{self.server_id}")
                self._start_tunnels_on_conn()
                self._changed.clear()
                # wait until the connection dies, a restart is requested, no tunnels remain, or stop
                while not self._stopping and not conn_closed.is_set() and not self._restart_requested and self._enabled():
                    self._changed.clear()
                    await self._changed.wait()
                if not watcher.done():
                    watcher.cancel()
                    await asyncio.gather(watcher, return_exceptions=True)
                await self._stop_all_workers()
                self._conn_closed = None
                self.conn = None
                self.bundle = None
                await bundle.close()
                if self._stopping:
                    break
                if self._restart_requested:
                    self._restart_requested = False
                    backoff.reset()
                    self.retry_count = 0
                    logger.info("服务端 %s 正在按要求重新连接", self.server_id)
                    continue
                if not self._enabled():
                    continue  # back to idle
                # unexpected connection loss
                if self.connected_at is not None and time.time() - self.connected_at >= dcfg.stable_after:
                    backoff.reset()
                err = {"category": "connection_lost", "message": "连接已断开（服务端关闭或网络中断）", "at": fmt_time(time.time()), "at_ts": time.time()}
                delay = backoff.next_delay()
                self.retry_count = backoff.failures
                self.last_error = err
                self.next_retry_at = time.time() + delay
                self._set_state(S_RETRYING)
                for t in self._enabled():
                    t.set_state(RETRYING)
                    t.last_error = err
                    t.next_retry_at = self.next_retry_at
                logger.warning("服务端 %s 连接断开；%.1f 秒后重连（第 %d 次）", self.server_id, delay, backoff.failures)
                await self._sleep_or_wake(delay)
                if self._restart_requested:
                    self._restart_requested = False
                    backoff.reset()
                    self.retry_count = 0
        except asyncio.CancelledError:
            pass
        finally:
            # defensive cleanup: release listeners, then the connection (and its jump chain)
            for t in self.tunnels:
                if t.stop_event is not None:
                    t.stop_event.set()
            workers = [t.task for t in self.tunnels if t.task is not None and not t.task.done()]
            if workers:
                _, pending = await asyncio.wait(workers, timeout=2.0)
                for p in pending:
                    p.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
            if self.bundle is not None:
                bundle = self.bundle
                self.bundle = None
                self.conn = None
                try:
                    await bundle.close()
                except Exception:
                    pass
            for t in self.tunnels:
                if t.state == ACTIVE:
                    t.set_state(STOPPED)
                t.task = None
                t.stop_event = None
            self.state = S_STOPPED
            self.connected_since = None

    async def stop(self) -> None:
        self._stopping = True
        self._stop_event.set()
        self._changed.set()
        task = self.task
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=3.0)
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                # Still connecting (bounded by connect_timeout): cancel the attempt;
                # the finally block closes any partially opened connection.
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.task = None
        self.state = S_STOPPED
        self.connected_since = None
        self.next_retry_at = None

    # ------------------------------------------------------------------ snapshot

    def to_dict(self) -> dict[str, Any]:
        tunnels = [t.to_dict() for t in self.tunnels]
        host, port = resolve_effective_endpoint(self.cfg)
        return {
            "id": self.server_id,
            "host": self.cfg.host,
            "port": port,
            "user": self.cfg.user,
            "state": self.state,
            "connected": self.state == S_CONNECTED,
            "connected_since": fmt_time(self.connected_since),
            "retry_count": self.retry_count,
            "next_retry": fmt_time(self.next_retry_at),
            "last_error": self.last_error,
            "tunnels": tunnels,
            "tunnel_count": len(tunnels),
            "active_tunnels": sum(1 for t in self.tunnels if t.state == ACTIVE),
        }
