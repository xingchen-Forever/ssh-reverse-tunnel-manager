"""End-to-end daemon tests against an in-process asyncssh SSH server."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from sshtm.config import Config, DaemonConfig, ServerConfig, TunnelConfig, server_to_dict, tunnel_to_dict
from sshtm.daemon import Daemon
from sshtm.errors import ConflictError, NotFoundError
from sshtm.logutil import RingBufferHandler
from sshtm.storage import write_config

from .helpers import FakeSSHServer, free_port, make_daemon_config, socks5_roundtrip, start_echo_server, stop_server, tcp_roundtrip, wait_until


class DaemonHarness:
    """Runs a Daemon in-process with short timers and a temp state dir."""

    def __init__(self, tmp_path: Path, server_port: int, tunnels: dict[str, TunnelConfig] | None = None, **server_overrides: Any):
        self.tmp_path = tmp_path
        self.config_path = tmp_path / "sshtm.toml"
        self.state_dir = tmp_path / "state"
        self.cfg = make_daemon_config(server_port, tunnels, **server_overrides)
        write_config(self.config_path, self.cfg)
        self.daemon: Daemon | None = None
        self.ring = RingBufferHandler()

    async def start(self) -> Daemon:
        import logging

        self._logger = logging.getLogger("sshtm")
        self._logger.setLevel(logging.DEBUG)
        self._logger.addHandler(self.ring)
        self.daemon = Daemon(self.cfg, config_path=self.config_path, state_dir=self.state_dir, ring=self.ring, port_override=0)
        await self.daemon.start()
        return self.daemon

    async def stop(self) -> None:
        if self.daemon is not None:
            await self.daemon.shutdown()
            self.daemon = None
            self._logger.removeHandler(self.ring)

    async def status(self) -> dict[str, Any]:
        assert self.daemon is not None
        return await self.daemon.op_status({})

    async def wait_summary(self, *, active: int | None = None, connected: int | None = None, timeout: float = 10.0) -> dict[str, Any]:
        last: dict[str, Any] = {}

        async def check() -> bool:
            nonlocal last
            last = (await self.status())["summary"]
            if active is not None and last["tunnels_active"] != active:
                return False
            if connected is not None and last["servers_connected"] != connected:
                return False
            return True

        try:
            await wait_until(check, timeout=timeout)
        except AssertionError:
            st = await self.status()
            raise AssertionError(f"summary not reached; last={last}; state={json.dumps(st, ensure_ascii=False)[:1500]}; logs={[r['message'] for r in self.ring.tail(12)]}")
        return last

    def tunnel(self, tid: str, server: str = "srv", **kw: Any) -> dict[str, Any]:
        d = {"id": tid, "server": server, **kw}
        return d

    async def logs(self) -> list[str]:
        return [r["message"] for r in self.ring.tail(200)]


@pytest.fixture
async def ssh_server():
    srv = FakeSSHServer(users={"tester": "secret"})
    await srv.start()
    yield srv
    await srv.stop()


@pytest.fixture
async def echo():
    srv, port = await start_echo_server()
    yield port
    await stop_server(srv)


@pytest.fixture
async def harness_factory(tmp_path, ssh_server):
    started: list[DaemonHarness] = []

    async def make(tunnels: dict[str, TunnelConfig] | None = None, **server_overrides: Any) -> DaemonHarness:
        h = DaemonHarness(tmp_path / f"h{len(started)}", ssh_server.port, tunnels, **server_overrides)
        started.append(h)
        await h.start()
        return h

    yield make
    for h in started:
        await h.stop()


# --------------------------------------------------------------------------- core lifecycle


async def test_remote_local_socks_tunnels_work(harness_factory, ssh_server, echo):
    r_port, l_port, s_port = free_port(), free_port(), free_port()
    h = await harness_factory(
        {
            "r": TunnelConfig(server="srv", type="remote", listen_host="127.0.0.1", listen_port=r_port, target_host="127.0.0.1", target_port=echo),
            "l": TunnelConfig(server="srv", type="local", listen_host="127.0.0.1", listen_port=l_port, target_host="127.0.0.1", target_port=echo),
            "s": TunnelConfig(server="srv", type="dynamic", listen_host="127.0.0.1", listen_port=s_port),
        }
    )
    await h.wait_summary(active=3, connected=1)
    assert await tcp_roundtrip(r_port, b"ping-remote") == b"ping-remote"
    assert await tcp_roundtrip(l_port, b"ping-local") == b"ping-local"
    assert await socks5_roundtrip(s_port, "127.0.0.1", echo, b"ping-socks") == b"ping-socks"
    st = await h.status()
    assert st["summary"]["tunnels"] == 3 and st["summary"]["tunnels_enabled"] == 3
    t = {x["id"]: x for x in st["tunnels"]}
    assert all(x["state"] == "active" and x["active_since"] for x in t.values())
    assert t["r"]["bound_port"] == r_port
    # one shared SSH connection for all three tunnels
    assert len(ssh_server.connections) == 1


async def test_dynamic_port_zero_reports_bound_port(harness_factory, ssh_server, echo):
    h = await harness_factory({"auto": TunnelConfig(server="srv", type="remote", listen_host="127.0.0.1", listen_port=0, target_host="127.0.0.1", target_port=echo)})
    await h.wait_summary(active=1)
    st = await h.status()
    bound = st["tunnels"][0]["bound_port"]
    assert bound and bound > 0
    assert await tcp_roundtrip(bound, b"auto-port") == b"auto-port"


async def test_no_enabled_tunnels_stays_idle_without_connecting(harness_factory, ssh_server):
    h = await harness_factory({"r": TunnelConfig(server="srv", type="remote", listen_host="127.0.0.1", listen_port=free_port(), target_host="127.0.0.1", target_port=1, enabled=False)})
    await asyncio.sleep(0.3)
    st = await h.status()
    assert st["servers"][0]["state"] == "idle" and st["tunnels"][0]["state"] == "disabled"
    assert ssh_server.connections == []


async def test_online_add_enable_disable_remove(harness_factory, ssh_server, echo):
    h = await harness_factory()
    p1, p2 = free_port(), free_port()
    await asyncio.sleep(0.2)
    assert (await h.status())["servers"][0]["state"] == "idle"
    res = await h.daemon.op_add_tunnels({"tunnels": [{"id": "a", "server": "srv", "type": "remote", "listen_host": "127.0.0.1", "listen_port": p1, "target_host": "127.0.0.1", "target_port": echo}]})
    assert res["added"][0]["id"] == "a"
    await h.wait_summary(active=1, connected=1)
    assert await tcp_roundtrip(p1, b"one") == b"one"
    # add second online without reconnect (same SSH connection)
    conn_before = len(ssh_server.connections)
    await h.daemon.op_add_tunnels({"tunnels": [{"id": "b", "server": "srv", "type": "dynamic", "listen_port": p2}]})
    await h.wait_summary(active=2)
    assert await socks5_roundtrip(p2, "127.0.0.1", echo, b"two") == b"two"
    assert len(ssh_server.connections) == conn_before
    # disable b → listener closed
    await h.daemon.op_set_enabled({"ids": ["b"], "enabled": False})
    await h.wait_summary(active=1)
    with pytest.raises(OSError):
        await tcp_roundtrip(p2, b"x", timeout=0.5)
    # re-enable b
    await h.daemon.op_set_enabled({"ids": ["b"], "enabled": True})
    await h.wait_summary(active=2)
    assert await socks5_roundtrip(p2, "127.0.0.1", echo, b"again") == b"again"
    # remove a → remote listener released and port reusable
    await h.daemon.op_remove_tunnels({"ids": ["a"]})
    await h.wait_summary(active=1)
    with pytest.raises(OSError):
        await tcp_roundtrip(p1, b"x", timeout=0.5)
    # same port can be bound again
    await h.daemon.op_add_tunnels({"tunnels": [{"id": "a2", "server": "srv", "type": "remote", "listen_host": "127.0.0.1", "listen_port": p1, "target_host": "127.0.0.1", "target_port": echo}]})
    await h.wait_summary(active=2)
    assert await tcp_roundtrip(p1, b"reused") == b"reused"
    # disable everything → server returns to idle and closes the SSH connection
    await h.daemon.op_set_enabled({"ids": ["a2", "b"], "enabled": False})
    await wait_until(lambda: len(ssh_server.connections) == 0, timeout=5.0)


async def test_update_tunnel_changes_listener(harness_factory, ssh_server, echo):
    p1, p2 = free_port(), free_port()
    h = await harness_factory({"t": TunnelConfig(server="srv", type="remote", listen_host="127.0.0.1", listen_port=p1, target_host="127.0.0.1", target_port=echo)})
    await h.wait_summary(active=1)
    # description-only change must not restart the tunnel
    st0 = await h.status()
    await h.daemon.op_update_tunnel({"id": "t", "changes": {"description": "renamed"}})
    await asyncio.sleep(0.2)
    st1 = await h.status()
    assert st1["tunnels"][0]["active_since"] == st0["tunnels"][0]["active_since"] and st1["tunnels"][0]["description"] == "renamed"
    # listen_port change rebuilds the listener
    await h.daemon.op_update_tunnel({"id": "t", "changes": {"listen_port": p2}})
    await wait_until(lambda: h.status(), timeout=1)
    await wait_until(lambda: _active_on(h, "t", p2), timeout=5.0)
    with pytest.raises(OSError):
        await tcp_roundtrip(p1, b"x", timeout=0.5)
    assert await tcp_roundtrip(p2, b"moved") == b"moved"
    # switch type to dynamic
    await h.daemon.op_update_tunnel({"id": "t", "changes": {"type": "dynamic", "listen_port": free_port()}})
    await wait_until(lambda: _state_is(h, "t", "dynamic"), timeout=5.0)


async def _active_on(h: DaemonHarness, tid: str, port: int) -> bool:
    st = await h.status()
    t = next(x for x in st["tunnels"] if x["id"] == tid)
    return t["state"] == "active" and t["listen_port"] == port and t["bound_port"] == port


async def _state_is(h: DaemonHarness, tid: str, typ: str) -> bool:
    st = await h.status()
    t = next(x for x in st["tunnels"] if x["id"] == tid)
    return t["type"] == typ and t["state"] == "active" and t["target_host"] is None


async def test_duplicate_remote_port_only_affects_that_tunnel(harness_factory, ssh_server, echo):
    p1, p2 = free_port(), free_port()
    h = await harness_factory(
        {
            "a": TunnelConfig(server="srv", type="remote", listen_host="127.0.0.1", listen_port=p1, target_host="127.0.0.1", target_port=echo),
            "b": TunnelConfig(server="srv", type="remote", listen_host="127.0.0.1", listen_port=p2, target_host="127.0.0.1", target_port=echo),
        }
    )
    await h.wait_summary(active=2)
    # add a third tunnel that collides with a's remote port
    await h.daemon.op_add_tunnels({"tunnels": [{"id": "clash", "server": "srv", "type": "remote", "listen_host": "127.0.0.1", "listen_port": p1, "target_host": "127.0.0.1", "target_port": echo}]})
    await wait_until(lambda: _state_of(h, "clash", "retrying"), timeout=5.0)
    st = await h.status()
    t = {x["id"]: x for x in st["tunnels"]}
    assert t["clash"]["last_error"]["category"] == "forward_failed"
    assert t["a"]["state"] == "active" and t["b"]["state"] == "active"
    assert st["servers"][0]["state"] == "connected"
    assert await tcp_roundtrip(p2, b"still-ok") == b"still-ok"
    # removing the colliding original tunnel lets the retrying tunnel take over the port
    await h.daemon.op_remove_tunnels({"ids": ["a"]})
    await wait_until(lambda: _state_of(h, "clash", "active"), timeout=6.0)
    assert await tcp_roundtrip(p1, b"taken-over") == b"taken-over"


async def _state_of(h: DaemonHarness, tid: str, state: str) -> bool:
    st = await h.status()
    t = next(x for x in st["tunnels"] if x["id"] == tid)
    return t["state"] == state


async def test_tunnel_retry_does_not_need_reconnect(harness_factory, ssh_server, echo):
    p = free_port()
    h = await harness_factory({"t": TunnelConfig(server="srv", type="remote", listen_host="127.0.0.1", listen_port=p, target_host="127.0.0.1", target_port=echo)})
    await h.wait_summary(active=1)
    cid = id(ssh_server.connections[0])
    ssh_server.reject_listen = True
    await h.daemon.op_restart_tunnel({"id": "t"})
    await wait_until(lambda: _state_of(h, "t", "retrying"), timeout=5.0)
    assert id(ssh_server.connections[0]) == cid  # same SSH connection stays up
    ssh_server.reject_listen = False
    await wait_until(lambda: _state_of(h, "t", "active"), timeout=6.0)
    assert id(ssh_server.connections[0]) == cid
    assert await tcp_roundtrip(p, b"recovered") == b"recovered"


async def test_server_connection_drop_reconnects_and_restores_all_tunnels(harness_factory, ssh_server, echo):
    p1, p2 = free_port(), free_port()
    h = await harness_factory(
        {
            "a": TunnelConfig(server="srv", type="remote", listen_host="127.0.0.1", listen_port=p1, target_host="127.0.0.1", target_port=echo),
            "b": TunnelConfig(server="srv", type="remote", listen_host="127.0.0.1", listen_port=p2, target_host="127.0.0.1", target_port=echo),
        }
    )
    await h.wait_summary(active=2)
    assert await tcp_roundtrip(p1, b"before") == b"before"
    # abrupt drop
    await ssh_server.drop_connections()
    await wait_until(lambda: _retrying(h), timeout=5.0)
    st = await h.status()
    assert st["servers"][0]["last_error"]["category"] == "connection_lost"
    # automatic reconnect
    await wait_until(lambda: _active_count(h, 2), timeout=8.0)
    st = await h.status()
    assert st["servers"][0]["connected"] and st["servers"][0]["retry_count"] == 0
    assert st["servers"][0]["last_error"] is None
    assert await tcp_roundtrip(p1, b"after-1") == b"after-1"
    assert await tcp_roundtrip(p2, b"after-2") == b"after-2"
    logs = "\n".join(await h.logs())
    assert "连接断开" in logs and "重连" in logs


async def _retrying(h: DaemonHarness) -> bool:
    st = await h.status()
    return st["servers"][0]["state"] in ("retrying", "connecting", "connected")


async def _active_count(h: DaemonHarness, n: int) -> bool:
    st = await h.status()
    return st["summary"]["tunnels_active"] == n and st["servers"][0]["connected"]


async def test_server_down_initially_then_comes_up(harness_factory, echo):
    # Start a server, note its port, stop it → connection refused; then restart on the same port.
    srv = FakeSSHServer(users={"tester": "secret"})
    await srv.start()
    port = srv.port
    hk = srv.host_key
    await srv.stop()
    p = free_port()
    # accept-new will trust whatever key the server presents on first successful connect.
    h = await harness_factory({"t": TunnelConfig(server="srv", type="remote", listen_host="127.0.0.1", listen_port=p, target_host="127.0.0.1", target_port=echo)}, host_key_policy="accept-new")
    h.cfg.servers["srv"].port = port
    await h.stop()
    h = DaemonHarness(h.tmp_path / "retry", port, {"t": TunnelConfig(server="srv", type="remote", listen_host="127.0.0.1", listen_port=p, target_host="127.0.0.1", target_port=echo)}, host_key_policy="accept-new")
    await h.start()
    try:
        await wait_until(lambda: _srv_state(h, "retrying"), timeout=6.0)
        st = await h.status()
        assert st["servers"][0]["last_error"] is not None
        assert st["servers"][0]["next_retry"] is not None
        assert st["tunnels"][0]["state"] == "retrying"
        assert st["servers"][0]["retry_count"] >= 1
        # bring the server back on the same port with the same host key
        srv2 = FakeSSHServer(users={"tester": "secret"}, host_key=hk, port=port)
        await srv2.start()
        try:
            await wait_until(lambda: _active_count(h, 1), timeout=8.0)
            assert await tcp_roundtrip(p, b"up") == b"up"
            st = await h.status()
            assert st["servers"][0]["retry_count"] == 0 and st["servers"][0]["last_error"] is None
        finally:
            await srv2.stop()
    finally:
        await h.stop()


async def _srv_state(h: DaemonHarness, state: str) -> bool:
    st = await h.status()
    return st["servers"][0]["state"] == state


async def test_wrong_password_is_reported_without_leaking_secret(harness_factory, echo):
    p = free_port()
    h = await harness_factory({"t": TunnelConfig(server="srv", type="remote", listen_host="127.0.0.1", listen_port=p, target_host="127.0.0.1", target_port=echo)}, password="wrong-password-123")
    await wait_until(lambda: _srv_state(h, "retrying"), timeout=6.0)
    st = await h.status()
    assert st["servers"][0]["last_error"]["category"] == "auth"
    assert st["tunnels"][0]["state"] == "retrying"
    # fix the password via update_server → new supervisor connects immediately
    await h.daemon.op_update_server({"id": "srv", "changes": {"password": "secret"}})
    await wait_until(lambda: _active_count(h, 1), timeout=8.0)
    assert await tcp_roundtrip(p, b"fixed") == b"fixed"
    all_text = json.dumps(st, ensure_ascii=False) + "\n".join(await h.logs()) + h.config_path.read_text(encoding="utf-8")
    assert "wrong-password-123" not in json.dumps(st, ensure_ascii=False)
    assert "wrong-password-123" not in "\n".join(await h.logs())


async def test_manual_reconnect_and_stop(harness_factory, ssh_server, echo):
    p = free_port()
    h = await harness_factory({"t": TunnelConfig(server="srv", type="remote", listen_host="127.0.0.1", listen_port=p, target_host="127.0.0.1", target_port=echo)})
    await h.wait_summary(active=1)
    old_conn = ssh_server.connections[0]
    res = await h.daemon.op_reconnect({})
    assert res["reconnect_requested"] == ["srv"]
    await wait_until(lambda: len(ssh_server.connections) == 1 and ssh_server.connections[0] is not old_conn, timeout=5.0)
    await wait_until(lambda: _active_count(h, 1), timeout=5.0)
    assert await tcp_roundtrip(p, b"reconnected") == b"reconnected"
    await h.stop()
    await wait_until(lambda: len(ssh_server.connections) == 0, timeout=5.0)
    with pytest.raises(OSError):
        await tcp_roundtrip(p, b"gone", timeout=0.5)
    # lock/token files are cleaned up on graceful shutdown
    assert not (h.state_dir / "daemon.lock").exists()
    assert not (h.state_dir / "control.token").exists()


async def test_atomic_batch_add_and_conflict_leaves_config_unchanged(harness_factory, ssh_server, echo):
    p1 = free_port()
    h = await harness_factory({"existing": TunnelConfig(server="srv", type="dynamic", listen_port=free_port())})
    await h.wait_summary(active=1)
    before = h.config_path.read_text(encoding="utf-8")
    with pytest.raises(ConflictError):
        await h.daemon.op_add_tunnels({"tunnels": [{"id": "new1", "server": "srv", "type": "dynamic", "listen_port": free_port()}, {"id": "existing", "server": "srv", "type": "dynamic", "listen_port": free_port()}]})
    assert h.config_path.read_text(encoding="utf-8") == before
    st = await h.status()
    assert [t["id"] for t in st["tunnels"]] == ["existing"]
    with pytest.raises(NotFoundError):
        await h.daemon.op_remove_tunnels({"ids": ["existing", "ghost"]})
    assert h.config_path.read_text(encoding="utf-8") == before
    # valid batch add
    await h.daemon.op_add_tunnels({"tunnels": [{"id": f"n{i}", "server": "srv", "type": "dynamic", "listen_port": free_port()} for i in range(5)]})
    await h.wait_summary(active=6)
    # batch remove by server
    res = await h.daemon.op_remove_tunnels({"server": "srv", "all": True})
    assert len(res["removed"]) == 6
    st = await h.status()
    assert st["tunnels"] == [] and st["servers"][0]["state"] in ("idle", "connected")
    await wait_until(lambda: len(ssh_server.connections) == 0, timeout=5.0)
    assert "existing" not in h.config_path.read_text(encoding="utf-8")


async def test_add_remove_server_online(harness_factory, ssh_server, echo):
    h = await harness_factory()
    p = free_port()
    srv_cfg = server_to_dict(h.cfg.servers["srv"], include_defaults=True)
    await h.daemon.op_add_server({"id": "second", "server": srv_cfg})
    await h.daemon.op_add_tunnels({"tunnels": [{"id": "t2", "server": "second", "type": "remote", "listen_host": "127.0.0.1", "listen_port": p, "target_host": "127.0.0.1", "target_port": echo}]})
    await h.wait_summary(active=1, connected=1)
    assert await tcp_roundtrip(p, b"second") == b"second"
    with pytest.raises(ConflictError):
        await h.daemon.op_remove_server({"id": "second"})
    res = await h.daemon.op_remove_server({"id": "second", "force": True})
    assert res["removed_tunnels"] == ["t2"]
    await wait_until(lambda: len(ssh_server.connections) == 0, timeout=5.0)
    st = await h.status()
    assert [s["id"] for s in st["servers"]] == ["srv"] and st["tunnels"] == []
    assert "[servers.second]" not in h.config_path.read_text(encoding="utf-8")


async def test_accept_new_records_fingerprint_and_rejects_change(tmp_path, echo):
    srv = FakeSSHServer(users={"tester": "secret"})
    await srv.start()
    try:
        p = free_port()
        h = DaemonHarness(tmp_path / "tofu", srv.port, {"t": TunnelConfig(server="srv", type="remote", listen_host="127.0.0.1", listen_port=p, target_host="127.0.0.1", target_port=echo)}, host_key_policy="accept-new")
        await h.start()
        try:
            await wait_until(lambda: _active_count(h, 1), timeout=8.0)
            fp = srv.host_key.get_fingerprint("sha256")
            stored = json.loads((h.state_dir / "known_hosts.json").read_text(encoding="utf-8"))
            assert stored[f"127.0.0.1:{srv.port}"]["fingerprint"] == fp
            # server restarts with a different host key on the same port → must be rejected
            await srv.stop()
            srv2 = FakeSSHServer(users={"tester": "secret"}, port=srv.port)  # new random host key
            await srv2.start()
            try:
                await wait_until(lambda: _error_category(h, "host_key"), timeout=8.0)
                st = await h.status()
                assert st["servers"][0]["state"] == "retrying" and st["tunnels"][0]["state"] == "retrying"
                stored2 = json.loads((h.state_dir / "known_hosts.json").read_text(encoding="utf-8"))
                assert stored2[f"127.0.0.1:{srv.port}"]["fingerprint"] == fp  # not overwritten
            finally:
                await srv2.stop()
        finally:
            await h.stop()
    finally:
        await srv.stop()


async def _error_category(h: DaemonHarness, category: str) -> bool:
    st = await h.status()
    return bool(st["servers"][0]["last_error"] and st["servers"][0]["last_error"]["category"] == category)


async def test_strict_rejects_unknown_host_and_accepts_trusted(tmp_path, ssh_server, echo):
    p = free_port()
    h = DaemonHarness(tmp_path / "strict", ssh_server.port, {"t": TunnelConfig(server="srv", type="remote", listen_host="127.0.0.1", listen_port=p, target_host="127.0.0.1", target_port=echo)}, host_key_policy="strict")
    await h.start()
    try:
        await wait_until(lambda: _error_category(h, "host_key"), timeout=8.0)
        st = await h.status()
        assert st["servers"][0]["state"] == "retrying"
        # strict never trusts automatically
        assert not (h.state_dir / "known_hosts.json").exists()
    finally:
        await h.stop()
    # with known_hosts containing the server key it connects
    kh = tmp_path / "known_hosts"
    ssh_server.write_known_hosts(kh)
    h2 = DaemonHarness(tmp_path / "strict2", ssh_server.port, {"t": TunnelConfig(server="srv", type="remote", listen_host="127.0.0.1", listen_port=p, target_host="127.0.0.1", target_port=echo)}, host_key_policy="strict", known_hosts=str(kh))
    await h2.start()
    try:
        await wait_until(lambda: _active_count(h2, 1), timeout=8.0)
        assert await tcp_roundtrip(p, b"strict-ok") == b"strict-ok"
    finally:
        await h2.stop()


async def test_public_key_auth_with_encrypted_key(harness_factory, ssh_server, echo, tmp_path):
    import asyncssh

    key = asyncssh.generate_private_key("ssh-ed25519")
    ssh_server.authorized_keys.append(key.convert_to_public())
    key_path = tmp_path / "id_enc"
    key_path.write_bytes(key.export_private_key(passphrase="pp-secret"))
    pp_file = tmp_path / "pp.txt"
    pp_file.write_text("pp-secret\n", encoding="utf-8")
    p = free_port()
    h = await harness_factory(
        {"t": TunnelConfig(server="srv", type="remote", listen_host="127.0.0.1", listen_port=p, target_host="127.0.0.1", target_port=echo)},
        password=None,
        key_files=[str(key_path)],
        passphrase_file=str(pp_file),
        preferred_auth=["publickey"],
    )
    await wait_until(lambda: _active_count(h, 1), timeout=8.0)
    assert await tcp_roundtrip(p, b"key-auth") == b"key-auth"
    # wrong passphrase → auth/key error category, no secret leakage
    h2 = await harness_factory(
        {"t": TunnelConfig(server="srv", type="remote", listen_host="127.0.0.1", listen_port=free_port(), target_host="127.0.0.1", target_port=echo)},
        password=None,
        key_files=[str(key_path)],
        passphrase="totally-wrong-passphrase",
        preferred_auth=["publickey"],
    )
    await wait_until(lambda: _error_category(h2, "auth"), timeout=8.0)
    assert "totally-wrong-passphrase" not in "\n".join(await h2.logs())


async def test_keepalive_detects_dead_peer(harness_factory, ssh_server, echo):
    # Keepalive failure path: server stops answering (simulated by dropping sockets).
    p = free_port()
    h = await harness_factory({"t": TunnelConfig(server="srv", type="remote", listen_host="127.0.0.1", listen_port=p, target_host="127.0.0.1", target_port=echo)}, keepalive_interval=0.2, keepalive_count_max=2)
    await h.wait_summary(active=1)
    old_conn = ssh_server.connections[0]
    await ssh_server.drop_connections()

    async def reconnected() -> bool:
        st = await h.status()
        conns = ssh_server.connections
        return st["summary"]["tunnels_active"] == 1 and len(conns) == 1 and conns[0] is not old_conn

    await wait_until(reconnected, timeout=10.0)
    assert await tcp_roundtrip(p, b"alive") == b"alive"
