"""Desktop engine: runs the existing asyncio SSH supervisors on a background thread.

The GUI never blocks on network work. The engine owns one asyncio event loop on a
dedicated thread; saved and enabled tunnels are reconciled (on a short timer and
immediately after mutations) against one `ServerSupervisor` per tunnel. Each
supervisor = one SSH connection carrying exactly one tunnel (remote, local or dynamic),
matching the desktop app's "one tunnel, one connection" model, while reusing the
forwarding, keepalive, backoff and host-key logic in runtime.py / ssh.py.

Reconnect policy for the GUI: a manual edit / enable / "重连全部" always starts a fresh
attempt; automatic retries use the supervisor's exponential backoff (capped at
`reconnect_max_delay`). When a supervisor gives up waiting we start a fresh one.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import __version__
from .config import DaemonConfig, ServerConfig, TunnelConfig
from .credentials import KeyringUnavailableError, get_credentials
from .errors import ConfigError
from .logutil import RingBufferHandler
from .runtime import S_CONNECTED, S_RETRYING, ServerSupervisor
from .ssh import TrustStore, classify_error
from .store import Tunnel, TunnelStore

LOGGER = logging.getLogger("sshtm.engine")
POLL_SECONDS = 0.5

# GUI-level tunnel states.
STOPPED = "stopped"            # saved but disabled by the user
CONNECTING = "connecting"      # establishing the SSH connection or opening the listener
CONNECTED = "connected"        # forwarding listener is active
RECONNECTING = "reconnecting"  # failed or disconnected; waiting for / performing a retry


@dataclass
class EngineSettings:
    """User-adjustable engine behaviour (persisted by the GUI settings page)."""

    reconnect_min_delay: float = 1.0
    reconnect_max_delay: float = 30.0
    reconnect_factor: float = 2.0
    reconnect_jitter: float = 0.2
    stable_after: float = 8.0
    theme: str = "light"
    accent: str = "#5E6AD2"
    close_to_tray: bool = False
    autostart: bool = False

    def daemon_config(self, log_level: str = "info") -> DaemonConfig:
        return DaemonConfig(
            log_level=log_level,
            reconnect_min_delay=float(self.reconnect_min_delay),
            reconnect_max_delay=float(self.reconnect_max_delay),
            reconnect_factor=float(self.reconnect_factor),
            reconnect_jitter=float(self.reconnect_jitter),
            stable_after=float(self.stable_after),
        )


@dataclass
class TunnelStatus:
    state: str
    attempts: int = 0
    error: str | None = None
    error_category: str | None = None
    since: float | None = None
    next_retry: float | None = None
    bound_port: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "attempts": self.attempts,
            "error": self.error,
            "error_category": self.error_category,
            "since": self.since,
            "next_retry": self.next_retry,
            "bound_port": self.bound_port,
        }


@dataclass
class _Record:
    tunnel: Tunnel
    supervisor: ServerSupervisor
    ever_connected: bool = False
    active_since: float | None = None
    logged_state: str | None = None
    logged_attempts: int = 0
    logged_error: str | None = None
    last_reported_error: str | None = None
    last_bound_port: int | None = None


class Engine:
    """Thread-safe facade used by the GUI. Public methods are safe to call from the GUI thread."""

    def __init__(self, store: TunnelStore, data_dir: Path, ring: RingBufferHandler, *, settings: EngineSettings | None = None, log_level: str = "info"):
        self.store = store
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.ring = ring
        self.log_level = log_level
        self.settings = settings or EngineSettings()
        self.daemon_config = self.settings.daemon_config(log_level)
        self.trust_store = TrustStore(self.data_dir / "known_hosts.json")
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._stop_event: asyncio.Event | None = None
        self._wake: asyncio.Event | None = None
        self._records: dict[str, _Record] = {}
        self._statuses: dict[str, TunnelStatus] = {}
        self._status_lock = threading.Lock()
        self._started_at: float | None = None
        self._error: BaseException | None = None
        self._reconnect_requests: set[str] = set()
        self._paused = False

    # ------------------------------------------------------------------ lifecycle

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._ready.clear()
        self._thread = threading.Thread(target=self._thread_main, name="sshtm-engine", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=10):
            raise RuntimeError("隧道引擎未能启动。")

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._stop_event = asyncio.Event()
        self._wake = asyncio.Event()
        self._ready.set()
        try:
            loop.run_until_complete(self._manage())
        except BaseException as exc:  # pragma: no cover - defensive
            self._error = exc
            LOGGER.exception("隧道引擎异常退出。")
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            loop.close()

    def stop(self, timeout: float = 12.0) -> None:
        loop = self._loop
        thread = self._thread
        if loop is None or thread is None:
            return
        try:
            if self._stop_event is not None:
                loop.call_soon_threadsafe(self._stop_event.set)
            if self._wake is not None:
                loop.call_soon_threadsafe(self._wake.set)
        except RuntimeError:
            pass
        thread.join(timeout=timeout)
        if thread.is_alive():
            LOGGER.warning("隧道引擎未在 %.1f 秒内停止。", timeout)
        self._thread = None
        self._loop = None

    def wake(self) -> None:
        """Ask the engine to reconcile immediately (called after store/credential changes)."""
        loop = self._loop
        wake = self._wake
        if loop is not None and wake is not None:
            try:
                loop.call_soon_threadsafe(wake.set)
            except RuntimeError:
                pass

    def statuses(self) -> dict[str, dict[str, Any]]:
        with self._status_lock:
            return {k: v.to_dict() for k, v in self._statuses.items()}

    def started_at(self) -> float | None:
        return self._started_at

    def active_record_count(self) -> int:
        return len(self._records)

    # ------------------------------------------------------------------ live control (thread-safe)

    def reconnect(self, tunnel_ids: list[str]) -> None:
        """Restart the given tunnels now with a fresh connection attempt and reset backoff."""
        loop = self._loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._request_reconnect, list(tunnel_ids))
        except RuntimeError:
            pass

    def _request_reconnect(self, tunnel_ids: list[str]) -> None:
        for tid in tunnel_ids:
            rec = self._records.get(tid)
            if rec is None:
                continue
            rec.supervisor.request_reconnect()
            rec.logged_state = None
            rec.logged_attempts = 0
            rec.logged_error = None
            rec.last_reported_error = None
            with self._status_lock:
                self._statuses[tid] = TunnelStatus(state=CONNECTING, since=rec.active_since)
            LOGGER.info("正在按要求重连隧道“%s”…", rec.tunnel.name)
        if self._wake is not None:
            self._wake.set()

    def pause_all(self) -> None:
        """Stop every supervisor but keep records (used when the app is suspended)."""
        loop = self._loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._pause_all)
        except RuntimeError:
            pass

    def _pause_all(self) -> None:
        self._paused = True
        if self._wake is not None:
            self._wake.set()

    def resume_all(self) -> None:
        loop = self._loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._resume_all)
        except RuntimeError:
            pass

    def _resume_all(self) -> None:
        self._paused = False
        if self._wake is not None:
            self._wake.set()

    def apply_settings(self, settings: EngineSettings) -> None:
        """Apply new backoff settings; existing supervisors are restarted with the new policy."""
        loop = self._loop
        if loop is None:
            # Not started yet: the settings will be picked up when the loop starts.
            self.settings = settings
            self.daemon_config = settings.daemon_config(self.log_level)
            return
        try:
            loop.call_soon_threadsafe(self._apply_settings, settings)
        except RuntimeError:
            pass

    def _apply_settings(self, settings: EngineSettings) -> None:
        self.settings = settings
        self.daemon_config = settings.daemon_config(self.log_level)
        self._update_facades()
        for rec in self._records.values():
            # Existing supervisors captured the previous delays; restart them so the
            # new backoff policy takes effect immediately.
            rec.supervisor.daemon.cfg.daemon = self.daemon_config
            rec.supervisor.request_reconnect()
            rec.logged_state = None
            rec.logged_attempts = 0
            rec.logged_error = None
            with self._status_lock:
                self._statuses[rec.tunnel.id] = TunnelStatus(state=CONNECTING, since=rec.active_since)
        if self._wake is not None:
            self._wake.set()

    # ------------------------------------------------------------------ Tunnel -> supervisor config

    def _server_config(self, tunnel: Tunnel) -> ServerConfig:
        try:
            creds = get_credentials(tunnel.id)
        except KeyringUnavailableError as exc:
            raise ConfigError(str(exc)) from None
        srv = ServerConfig(
            host=tunnel.ssh_host,
            port=tunnel.ssh_port,
            user=tunnel.username,
            use_agent=False,
            use_default_keys=False,
            ssh_config=[tunnel.ssh_config_file] if tunnel.ssh_config_file else [],
            host_key_policy=tunnel.host_key_policy,
            known_hosts=tunnel.known_hosts_file or None,
            proxy_jump=tunnel.proxy_jump,
            keepalive_interval=tunnel.keepalive_interval,
            keepalive_count_max=3,
            connect_timeout=15.0,
        )
        if tunnel.auth_method == "auto":
            # Default SSH behaviour: ssh_config identities, default keys and ssh-agent.
            srv.use_agent = True
            srv.use_default_keys = True
        elif tunnel.auth_method == "agent":
            srv.use_agent = True
            if not srv.agent_path:
                srv.agent_path = os.environ.get("SSH_AUTH_SOCK") or None
            if srv.agent_path is None:
                raise ConfigError("未检测到 SSH agent（SSH_AUTH_SOCK 未设置），请改用其他认证方式或先启动 ssh-agent。")
        elif tunnel.auth_method == "key":
            srv.key_files = [tunnel.key_file] if tunnel.key_file else []
            srv.use_agent = False
            if creds.get("passphrase"):
                srv.passphrase = creds["passphrase"]
        elif tunnel.auth_method == "password":
            if not creds.get("password"):
                raise ConfigError("系统凭据库中没有保存该隧道的 SSH 密码，请编辑隧道重新填写。")
            srv.password = creds["password"]
            srv.password_only = True
        srv.validate()
        return srv

    def _tunnel_config(self, tunnel: Tunnel) -> TunnelConfig:
        if tunnel.type == "remote":
            return TunnelConfig(server=tunnel.id, type="remote", listen_host=tunnel.remote_host, listen_port=tunnel.remote_port, target_host=tunnel.local_host or "127.0.0.1", target_port=tunnel.local_port or 0, enabled=True).validate()
        if tunnel.type == "local":
            return TunnelConfig(server=tunnel.id, type="local", listen_host="127.0.0.1", listen_port=tunnel.remote_port, target_host=tunnel.local_host or "127.0.0.1", target_port=tunnel.local_port or 0, enabled=True).validate()
        return TunnelConfig(server=tunnel.id, type="dynamic", listen_host=tunnel.remote_host or "127.0.0.1", listen_port=tunnel.remote_port, enabled=True).validate()

    def _create_record(self, tunnel: Tunnel) -> _Record:
        srv = self._server_config(tunnel)
        tcfg = self._tunnel_config(tunnel)
        sup = ServerSupervisor(_DaemonFacade(self), tunnel.id, srv)
        sup.attach_initial(tunnel.id, tcfg)
        return _Record(tunnel=tunnel, supervisor=sup)

    # ------------------------------------------------------------------ reconcile loop (engine thread)

    async def _manage(self) -> None:
        self._started_at = time.time()
        LOGGER.info("隧道引擎已启动（sshtm %s）。", __version__)
        try:
            while not self._stop_event.is_set():
                try:
                    tunnels = await asyncio.to_thread(self.store.list_tunnels)
                    await self._reconcile(tunnels)
                except Exception:
                    LOGGER.exception("无法同步隧道列表。")
                wake = self._wake
                assert wake is not None
                wake.clear()
                try:
                    await asyncio.wait_for(wake.wait(), timeout=POLL_SECONDS)
                except asyncio.TimeoutError:
                    pass
        finally:
            await self._shutdown_all()

    async def _reconcile(self, tunnels: list[Tunnel]) -> None:
        by_id = {t.id: t for t in tunnels}
        # 1) retire records for deleted or disabled tunnels (or while paused)
        for tid, rec in list(self._records.items()):
            if self._paused or tid not in by_id or not by_id[tid].enabled:
                del self._records[tid]
                await self._retire(rec, "已删除" if tid not in by_id else "已停用")
        if self._paused:
            for tid, tunnel in by_id.items():
                old = self._statuses.get(tid)
                if old is None or old.state != STOPPED:
                    self._set_status(tid, TunnelStatus(state=STOPPED, error=old.error if old else None, error_category=old.error_category if old else None))
            return
        # 2) create records for new or changed enabled tunnels
        for tid, tunnel in by_id.items():
            if not tunnel.enabled:
                continue
            rec = self._records.get(tid)
            if rec is not None and rec.tunnel == tunnel:
                continue
            if rec is not None:
                await self._retire(rec, "配置已更新", quiet=True)
                await self._start_record(tunnel)
            else:
                await self._start_record(tunnel)
        # 3) publish statuses
        for tid, rec in self._records.items():
            self._sync_status(tid, rec)
        # statuses for tunnels that are saved but disabled
        for tid, tunnel in by_id.items():
            if not tunnel.enabled and tid not in self._records:
                old = self._statuses.get(tid)
                if old is None or old.state != STOPPED or old.error is not None:
                    self._set_status(tid, TunnelStatus(state=STOPPED))
        for tid in list(self._statuses):
            if tid not in by_id:
                self._statuses.pop(tid, None)

    async def _start_record(self, tunnel: Tunnel) -> None:
        try:
            rec = self._create_record(tunnel)
        except Exception as exc:
            self._report_start_failure(tunnel, exc)
            return
        self._records[tunnel.id] = rec
        self._set_status(tunnel.id, TunnelStatus(state=CONNECTING))
        rec.supervisor.start()
        LOGGER.info("隧道“%s”开始连接：%s", tunnel.name, describe_route(tunnel))

    async def _retire(self, rec: _Record, reason: str, *, quiet: bool = False) -> None:
        was_active = rec.logged_state == CONNECTED
        await rec.supervisor.stop()
        self._set_status(rec.tunnel.id, TunnelStatus(state=STOPPED))
        if quiet:
            if rec.logged_state in (CONNECTED, RECONNECTING, CONNECTING):
                LOGGER.info("隧道“%s”配置已更新，正在按新设置重新连接。", rec.tunnel.name)
        elif was_active or rec.logged_state in (CONNECTED, RECONNECTING, CONNECTING):
            LOGGER.info("隧道“%s”%s，转发已关闭。", rec.tunnel.name, reason)

    async def _shutdown_all(self) -> None:
        records = list(self._records.values())
        self._records.clear()
        if records:
            await asyncio.gather(*(rec.supervisor.stop() for rec in records), return_exceptions=True)
        for rec in records:
            self._set_status(rec.tunnel.id, TunnelStatus(state=STOPPED))
        LOGGER.info("隧道引擎已停止，全部转发已关闭。")

    def _report_start_failure(self, tunnel: Tunnel, exc: BaseException) -> None:
        if isinstance(exc, ConfigError):
            category, message = "config_error", exc.message
        else:
            category, message = classify_error(exc)
        old = self._statuses.get(tunnel.id)
        if old is None or old.error != message or old.state != RECONNECTING:
            LOGGER.warning("隧道“%s”无法启动[%s]：%s", tunnel.name, category, message)
        self._set_status(tunnel.id, TunnelStatus(state=RECONNECTING, attempts=0, error=message, error_category=category))

    def _sync_status(self, tid: str, rec: _Record) -> None:
        sup = rec.supervisor
        tun = rec.tunnel
        t = sup.tunnels[0] if sup.tunnels else None
        status: TunnelStatus
        if sup.state == S_CONNECTED and t is not None:
            if t.state == "active":
                if rec.logged_state != CONNECTED:
                    rec.active_since = t.active_since or time.time()
                    LOGGER.info("隧道“%s”已连接：%s", tun.name, describe_route(tun))
                    rec.ever_connected = True
                rec.last_reported_error = None
                status = TunnelStatus(state=CONNECTED, since=rec.active_since, bound_port=t.bound_port or tun.remote_port)
            elif t.state == "retrying" and t.last_error is not None:
                status = TunnelStatus(state=RECONNECTING, attempts=t.retry_count, error=t.last_error.get("message"), error_category=t.last_error.get("category"), since=rec.active_since, next_retry=t.next_retry_at)
            else:
                status = TunnelStatus(state=CONNECTING, since=rec.active_since)
        elif sup.state == S_RETRYING:
            err = sup.last_error or {}
            status = TunnelStatus(state=RECONNECTING, attempts=sup.retry_count, error=err.get("message"), error_category=err.get("category"), since=rec.active_since, next_retry=sup.next_retry_at)
        else:
            # "connecting"/"idle", or a freshly started supervisor whose task has not run yet
            # (its state is still the initial "stopped"). Records only exist in `_records`
            # while the tunnel is enabled, so anything here is on its way up.
            status = TunnelStatus(state=CONNECTING, since=rec.active_since)
        self._log_transition(rec, status)
        self._set_status(tid, status)

    def _log_transition(self, rec: _Record, status: TunnelStatus) -> None:
        name = rec.tunnel.name
        if status.state == RECONNECTING:
            changed = rec.logged_state != RECONNECTING or status.attempts != rec.logged_attempts or status.error != rec.logged_error
            if changed:
                if rec.logged_state == CONNECTED:
                    LOGGER.warning("隧道“%s”连接已断开[%s]：%s；正在自动重连（第 %d 次）。", name, status.error_category, status.error, max(status.attempts, 1))
                elif status.attempts <= 1 and rec.logged_state != RECONNECTING:
                    LOGGER.warning("隧道“%s”连接失败[%s]：%s；将自动重试。", name, status.error_category, status.error)
                else:
                    LOGGER.warning("隧道“%s”重连失败[%s]：%s（第 %d 次尝试），将继续重试。", name, status.error_category, status.error, status.attempts)
                rec.logged_attempts = status.attempts
                rec.logged_error = status.error
        elif status.state == CONNECTED:
            rec.logged_attempts = 0
            rec.logged_error = None
        rec.logged_state = status.state

    def _set_status(self, tid: str, status: TunnelStatus) -> None:
        with self._status_lock:
            self._statuses[tid] = status

    def _update_facades(self) -> None:
        for rec in self._records.values():
            facade = getattr(rec.supervisor.daemon, "cfg", None)
            if facade is not None:
                facade.daemon = self.daemon_config


class _DaemonFacade:
    """Minimal object satisfying what ServerSupervisor/TunnelRuntime read from their daemon."""

    def __init__(self, engine: Engine):
        self.engine = engine
        self.cfg = _Cfg(engine.daemon_config)
        self.trust_store = engine.trust_store


@dataclass
class _Cfg:
    daemon: DaemonConfig


def describe_route(tunnel: Tunnel) -> str:
    """Human readable route summary for a tunnel (used in logs and tooltips)."""
    if tunnel.type == "remote":
        return f"远程 {tunnel.remote_host or '*'}:{tunnel.remote_port} → 本地 {tunnel.local_host}:{tunnel.local_port}"
    if tunnel.type == "local":
        return f"本地 127.0.0.1:{tunnel.remote_port} → 经服务器访问 {tunnel.local_host}:{tunnel.local_port}"
    return f"本地 SOCKS5 代理 127.0.0.1:{tunnel.remote_port}"


def format_time(ts: float | None) -> str:
    if ts is None:
        return ""
    return time.strftime("%H:%M:%S", time.localtime(ts))
