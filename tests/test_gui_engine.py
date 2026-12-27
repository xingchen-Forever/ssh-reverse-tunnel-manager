"""Desktop engine + service integration tests: real asyncssh forwarding, live reconcile, backoff and keyring."""

from __future__ import annotations

import asyncio
import socket
import time
from pathlib import Path

import pytest

from sshtm import credentials
from sshtm.app import AppService
from sshtm.engine import Engine, EngineSettings
from sshtm.logutil import RingBufferHandler
from sshtm.store import GuiSettings, SettingsStore, TunnelStore, parse_tunnel
from tests.helpers import FakeSSHServer, free_port, socks5_roundtrip, start_echo_server, stop_server, tcp_roundtrip, wait_until


class FakeVault:
    """In-memory stand-in for the OS keyring so tests never touch the real Windows Credential Manager."""

    def __init__(self) -> None:
        self.data: dict[tuple[str, str], str] = {}

    def install(self, monkeypatch) -> None:
        vault = self.data

        class _Backend:
            pass

        _Backend.__module__ = "keyring.backends.Windows"
        monkeypatch.setattr(credentials.keyring, "get_keyring", lambda: _Backend())
        monkeypatch.setattr(credentials.keyring, "set_password", lambda service, user, value: vault.__setitem__((service, user), value))
        monkeypatch.setattr(credentials.keyring, "get_password", lambda service, user: vault.get((service, user)))
        monkeypatch.setattr(credentials.keyring, "delete_password", lambda service, user: vault.pop((service, user), None))


@pytest.fixture()
def vault(monkeypatch) -> FakeVault:
    v = FakeVault()
    v.install(monkeypatch)
    return v


async def _status(service: AppService, tunnel_id: str, state: str, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        last = service.statuses().get(tunnel_id, {})
        if last.get("state") == state:
            return last
        await asyncio.sleep(0.05)
    raise AssertionError(f"tunnel {tunnel_id} did not reach {state}: {last}")


def _payload(name: str, ssh_port: int, echo_port: int, **over: object) -> dict:
    base: dict = {
        "name": name,
        "type": "remote",
        "ssh_host": "127.0.0.1",
        "ssh_port": str(ssh_port),
        "username": "tester",
        "remote_host": "127.0.0.1",
        "remote_port": str(free_port()),
        "local_host": "127.0.0.1",
        "local_port": str(echo_port),
        "auth_method": "password",
        "password": "secret",
        "host_key_policy": "accept-new",
        "enabled": True,
    }
    base.update(over)
    return base


@pytest.fixture()
async def env(tmp_path: Path, vault: FakeVault):
    echo_srv, echo_port = await start_echo_server()
    ssh = FakeSSHServer(users={"tester": "secret"})
    await ssh.start()
    import logging

    ring = RingBufferHandler(500)
    ring.setLevel(logging.INFO)
    sshtm_logger = logging.getLogger("sshtm")
    old_level = sshtm_logger.level
    sshtm_logger.setLevel(logging.INFO)
    sshtm_logger.addHandler(ring)
    store = TunnelStore(tmp_path / "tunnels.sqlite3")
    settings_store = SettingsStore(tmp_path / "settings.json")
    settings_store.save(GuiSettings(reconnect_min_delay=0.15, reconnect_max_delay=0.6, reconnect_factor=1.5, reconnect_jitter=0.0, stable_after=0.5))
    engine = Engine(store, tmp_path, ring, log_level="info")
    service = AppService(store, engine, settings_store)
    engine.start()
    try:
        yield {"service": service, "engine": engine, "store": store, "ssh": ssh, "echo_port": echo_port, "tmp": tmp_path, "ring": ring, "vault": vault, "settings_store": settings_store}
    finally:
        engine.stop()
        sshtm_logger.removeHandler(ring)
        sshtm_logger.setLevel(old_level)
        await stop_server(echo_srv)
        await ssh.stop()


async def test_remote_tunnel_connects_and_forwards(env) -> None:
    service: AppService = env["service"]
    ssh: FakeSSHServer = env["ssh"]
    t = service.save_tunnel(_payload("家庭 NAS", ssh.port, env["echo_port"]))
    st = await _status(service, t.id, "connected")
    assert st["bound_port"] == t.remote_port
    data = await tcp_roundtrip(t.remote_port, b"hello-remote")
    assert data == b"hello-remote"
    # Secret never lands in SQLite or logs
    assert b"secret" not in (env["tmp"] / "tunnels.sqlite3").read_bytes()
    assert all("secret" not in r["message"] for r in env["ring"].records)
    assert ("sshtm.gui", t.id) in env["vault"].data


async def test_local_tunnel_connects_and_forwards(env) -> None:
    service: AppService = env["service"]
    ssh: FakeSSHServer = env["ssh"]
    listen = free_port()
    t = service.save_tunnel(_payload("内网数据库", ssh.port, env["echo_port"], type="local", remote_host="127.0.0.1", remote_port=str(listen)))
    await _status(service, t.id, "connected")
    assert await tcp_roundtrip(listen, b"hello-local") == b"hello-local"


async def test_dynamic_socks5_tunnel(env) -> None:
    service: AppService = env["service"]
    ssh: FakeSSHServer = env["ssh"]
    port = free_port()
    t = service.save_tunnel(_payload("浏览器代理", ssh.port, env["echo_port"], type="dynamic", remote_port=str(port), local_host="", local_port=""))
    await _status(service, t.id, "connected")
    assert await socks5_roundtrip(port, "127.0.0.1", env["echo_port"], b"hello-socks") == b"hello-socks"


async def test_disable_stops_listener_and_enable_restores(env) -> None:
    service: AppService = env["service"]
    ssh: FakeSSHServer = env["ssh"]
    t = service.save_tunnel(_payload("家庭 NAS", ssh.port, env["echo_port"]))
    await _status(service, t.id, "connected")
    assert await tcp_roundtrip(t.remote_port, b"a") == b"a"
    assert service.set_enabled([t.id], False) == 1
    await _status(service, t.id, "stopped")
    await wait_until(lambda: not ssh.connections, timeout=5.0)
    with pytest.raises(OSError):
        await tcp_roundtrip(t.remote_port, b"b", timeout=0.5)
    assert service.set_enabled([t.id], True) == 1
    await _status(service, t.id, "connected")
    assert await tcp_roundtrip(t.remote_port, b"c") == b"c"


async def test_edit_tunnel_reconnects_with_new_settings(env) -> None:
    service: AppService = env["service"]
    ssh: FakeSSHServer = env["ssh"]
    t = service.save_tunnel(_payload("家庭 NAS", ssh.port, env["echo_port"]))
    await _status(service, t.id, "connected")
    first = t.remote_port
    second = free_port()
    updated = service.save_tunnel({"name": "家庭 NAS（新）", "type": "remote", "ssh_host": "127.0.0.1", "ssh_port": str(ssh.port), "username": "tester", "remote_host": "127.0.0.1", "remote_port": str(second), "local_host": "127.0.0.1", "local_port": str(env["echo_port"]), "auth_method": "password", "host_key_policy": "accept-new", "enabled": True}, existing=t)
    assert updated.id == t.id and updated.name == "家庭 NAS（新）" and updated.remote_port == second
    await wait_until(lambda: service.statuses()[t.id]["state"] == "connected" and service.statuses()[t.id].get("bound_port") == second, timeout=15)
    assert await tcp_roundtrip(second, b"new") == b"new"
    with pytest.raises(OSError):
        await tcp_roundtrip(first, b"old", timeout=0.5)
    # password was kept in the vault because the method did not change
    assert ("sshtm.gui", t.id) in env["vault"].data


async def test_delete_tunnel_closes_listener_and_removes_credentials(env) -> None:
    service: AppService = env["service"]
    ssh: FakeSSHServer = env["ssh"]
    t = service.save_tunnel(_payload("临时", ssh.port, env["echo_port"]))
    await _status(service, t.id, "connected")
    port = t.remote_port
    assert service.delete_tunnels([t.id]) == 1
    await wait_until(lambda: t.id not in service.statuses(), timeout=5.0)
    with pytest.raises(OSError):
        await tcp_roundtrip(port, b"x", timeout=0.5)
    assert ("sshtm.gui", t.id) not in env["vault"].data
    assert service.get_tunnel(t.id) is None


async def test_failed_auth_reports_error_and_retries(env) -> None:
    service: AppService = env["service"]
    ssh: FakeSSHServer = env["ssh"]
    t = service.save_tunnel(_payload("错误密码", ssh.port, env["echo_port"], password="wrong"))
    st = await _status(service, t.id, "reconnecting")
    assert st["error_category"] == "auth" and st["error"]
    await wait_until(lambda: (service.statuses().get(t.id, {}).get("attempts") or 0) >= 2, timeout=8.0)
    assert any("连接失败" in r["message"] or "重连失败" in r["message"] for r in env["ring"].records)


async def test_wrong_key_policy_strict_rejects_unknown_host(env) -> None:
    service: AppService = env["service"]
    ssh: FakeSSHServer = env["ssh"]
    t = service.save_tunnel(_payload("严格校验", ssh.port, env["echo_port"], host_key_policy="strict"))
    st = await _status(service, t.id, "reconnecting")
    assert st["error_category"] == "host_key"


async def test_accept_new_records_host_key_and_reconnect_after_drop(env) -> None:
    service: AppService = env["service"]
    ssh: FakeSSHServer = env["ssh"]
    t = service.save_tunnel(_payload("自动重连", ssh.port, env["echo_port"]))
    await _status(service, t.id, "connected")
    assert len(service.trusted_hosts()) == 1
    # Abruptly drop every SSH connection: the engine must reconnect automatically.
    await ssh.drop_connections()
    await wait_until(lambda: service.statuses()[t.id]["state"] in ("connecting", "reconnecting", "connected"), timeout=5)
    await wait_until(lambda: service.statuses()[t.id]["state"] == "connected" and len(ssh.connections) == 1, timeout=15)
    assert await tcp_roundtrip(t.remote_port, b"back") == b"back"
    # forgetting the trust record is reflected
    host = service.trusted_hosts()[0]["host"]
    assert service.forget_host(host) is True
    assert service.trusted_hosts() == []


async def test_manual_reconnect_resets_backoff(env) -> None:
    service: AppService = env["service"]
    ssh: FakeSSHServer = env["ssh"]
    t = service.save_tunnel(_payload("手动重连", ssh.port, env["echo_port"], password="wrong"))
    await wait_until(lambda: (service.statuses().get(t.id, {}).get("attempts") or 0) >= 2, timeout=8.0)
    before = len(env["ring"].records)
    service.reconnect([t.id])
    await wait_until(lambda: any("按要求重连" in r["message"] for r in list(env["ring"].records)[before:]), timeout=5.0)
    await wait_until(lambda: service.statuses()[t.id]["state"] == "reconnecting", timeout=5.0)


async def test_save_validation_errors_leave_store_untouched(env) -> None:
    service: AppService = env["service"]
    ssh: FakeSSHServer = env["ssh"]
    with pytest.raises(ValueError, match="SSH 密码"):
        service.save_tunnel(_payload("no-pass", ssh.port, env["echo_port"], password=""))
    assert service.list_tunnels() == []
    a = service.save_tunnel(_payload("dup", ssh.port, env["echo_port"]))
    with pytest.raises(Exception, match="已存在"):
        service.save_tunnel(_payload("DUP", ssh.port, env["echo_port"]))
    assert [t.id for t in service.list_tunnels()] == [a.id]


async def test_switching_auth_method_clears_old_secret(env) -> None:
    service: AppService = env["service"]
    ssh: FakeSSHServer = env["ssh"]
    t = service.save_tunnel(_payload("切换认证", ssh.port, env["echo_port"]))
    assert "password" in env["vault"].data[("sshtm.gui", t.id)]
    updated = service.save_tunnel({"name": "切换认证", "type": "remote", "ssh_host": "127.0.0.1", "ssh_port": str(ssh.port), "username": "tester", "remote_host": "127.0.0.1", "remote_port": str(t.remote_port), "local_host": "127.0.0.1", "local_port": str(env["echo_port"]), "auth_method": "agent", "host_key_policy": "accept-new", "enabled": True}, existing=t)
    assert updated.auth_method == "agent"
    assert "password" not in env["vault"].data.get(("sshtm.gui", t.id), {})


async def test_engine_settings_apply_to_new_supervisors(env) -> None:
    service: AppService = env["service"]
    ssh: FakeSSHServer = env["ssh"]
    t = service.save_tunnel(_payload("策略", ssh.port, env["echo_port"]))
    await _status(service, t.id, "connected")
    new = GuiSettings(reconnect_min_delay=0.2, reconnect_max_delay=1.0, reconnect_factor=1.2, reconnect_jitter=0.0, stable_after=1.0)
    service.save_settings(new)
    assert env["settings_store"].load().reconnect_max_delay == 1.0
    # existing tunnel is restarted with the new policy, then comes back online
    await _status(service, t.id, "connecting", timeout=5)
    await _status(service, t.id, "connected", timeout=15)
    assert await tcp_roundtrip(t.remote_port, b"policy") == b"policy"
    assert env["engine"].daemon_config.reconnect_max_delay == 1.0
    assert env["engine"]._records[t.id].supervisor.daemon.cfg.daemon.reconnect_max_delay == 1.0
    with pytest.raises(ValueError):
        service.save_settings(GuiSettings(reconnect_min_delay=5, reconnect_max_delay=1))


async def test_pause_and_resume(env) -> None:
    service: AppService = env["service"]
    ssh: FakeSSHServer = env["ssh"]
    t = service.save_tunnel(_payload("暂停", ssh.port, env["echo_port"]))
    await _status(service, t.id, "connected")
    env["engine"].pause_all()
    await _status(service, t.id, "stopped", timeout=8.0)
    env["engine"].resume_all()
    await _status(service, t.id, "connected", timeout=15.0)


async def test_empty_store_has_no_statuses(env) -> None:
    assert env["service"].list_tunnels() == []
    assert env["service"].statuses() == {}
