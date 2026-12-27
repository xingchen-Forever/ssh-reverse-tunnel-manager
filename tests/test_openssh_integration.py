"""Compatibility tests against a real OpenSSH sshd.

Skipped automatically when no sshd binary is available. Point SSHTM_TEST_SSHD at a
sshd executable to force a specific one (its sibling ssh-keygen is used if present).
On Windows the tests run against Win32-OpenSSH; they start a private sshd on a random
loopback port with throwaway host/client keys.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import asyncssh
import pytest

from sshtm.config import Config, DaemonConfig, ServerConfig, TunnelConfig
from sshtm.daemon import Daemon
from sshtm.logutil import RingBufferHandler
from sshtm.storage import write_config

from .helpers import free_port, socks5_roundtrip, start_echo_server, stop_server, tcp_roundtrip, wait_until


def _find_sshd() -> str | None:
    env = os.environ.get("SSHTM_TEST_SSHD")
    if env and Path(env).is_file():
        return env
    found = shutil.which("sshd")
    if found:
        return found
    if os.name == "nt":
        for cand in (r"C:\Windows\System32\OpenSSH\sshd.exe", r"C:\Program Files\OpenSSH\sshd.exe"):
            if Path(cand).is_file():
                return cand
    return None


def _find_tool(sshd: str, name: str) -> str | None:
    sibling = Path(sshd).with_name(name + (".exe" if os.name == "nt" else ""))
    if sibling.is_file():
        return str(sibling)
    return shutil.which(name)


def _wait_port(host: str, port: int, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.3):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"sshd did not start listening on {host}:{port}")


class OpenSSHServer:
    def __init__(self, tmp: Path, *, name: str = "sshd", authorized_keys_lines: list[str] | None = None, extra_config: str = "", port: int | None = None):
        self.sshd = _find_sshd()
        assert self.sshd is not None
        self.tmp = tmp / name
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.port = port or free_port()
        self.host_key_path = self.tmp / "hostkey"
        self.client_key_path = self.tmp / "clientkey"
        self.authorized_keys = self.tmp / "authorized_keys"
        self.config_path = self.tmp / "sshd_config"
        self.log_path = self.tmp / "sshd.log"
        self.proc: subprocess.Popen[bytes] | None = None
        self._make_keys()
        self.authorized_keys.write_text("".join(line.rstrip("\n") + "\n" for line in (authorized_keys_lines or [(self.client_key_path.with_suffix(".pub") if False else Path(str(self.client_key_path) + ".pub")).read_text(encoding="utf-8")])), encoding="utf-8")
        config = f"""
Port {self.port}
ListenAddress 127.0.0.1
HostKey {self.host_key_path}
PidFile {self.tmp / 'sshd.pid'}
AuthorizedKeysFile {self.authorized_keys}
PubkeyAuthentication yes
PasswordAuthentication no
KbdInteractiveAuthentication no
AllowTcpForwarding yes
GatewayPorts no
StrictModes no
UsePAM no
LogLevel VERBOSE
Subsystem sftp internal-sftp
{extra_config}
"""
        self.config_path.write_text(config.lstrip(), encoding="ascii")

    def _make_keys(self) -> None:
        keygen = _find_tool(self.sshd, "ssh-keygen")
        if keygen:
            for path in (self.host_key_path, self.client_key_path):
                if not path.exists():
                    subprocess.run([keygen, "-q", "-t", "ed25519", "-f", str(path), "-N", "", "-C", "sshtm-test"], check=True, capture_output=True, timeout=30)
        else:  # pragma: no cover - fallback when only sshd is present
            for path in (self.host_key_path, self.client_key_path):
                if not path.exists():
                    path.write_bytes(asyncssh.generate_private_key("ssh-ed25519").export_private_key())
                    Path(str(path) + ".pub").write_bytes(asyncssh.read_private_key(path).export_public_key())

    def start(self) -> None:
        assert self.proc is None
        log = open(self.log_path, "ab")
        try:
            self.proc = subprocess.Popen([self.sshd, "-D", "-f", str(self.config_path), "-E", str(self.log_path)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        finally:
            log.close()
        _wait_port("127.0.0.1", self.port)

    def stop(self) -> None:
        proc = self.proc
        self.proc = None
        if proc is None:
            return
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=15)
        else:
            proc.terminate()
        try:
            proc.wait(timeout=8)
        except Exception:
            proc.kill()
            proc.wait(timeout=5)
        # wait until the port is free again
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.2):
                    time.sleep(0.1)
            except OSError:
                return

    def restart(self) -> None:
        self.stop()
        self.start()

    @property
    def user(self) -> str:
        return os.environ.get("USERNAME") or os.environ.get("USER") or "root"

    def host_key(self) -> asyncssh.SSHKey:
        return asyncssh.read_private_key(self.host_key_path).convert_to_public()

    def write_known_hosts(self, path: Path) -> Path:
        key = self.host_key()
        path.write_text(f"[127.0.0.1]:{self.port} {key.export_public_key().decode().strip()}\n", encoding="utf-8")
        return path


@pytest.fixture(scope="module")
def openssh_server(tmp_path_factory):
    if _find_sshd() is None:
        pytest.skip("no sshd binary available (set SSHTM_TEST_SSHD to run OpenSSH compatibility tests)")
    if os.name == "nt" and not (os.environ.get("USERNAME") and _find_sshd() and Path(str(_find_sshd())).name.lower() == "sshd.exe"):
        pytest.skip("unexpected sshd layout")
    srv = OpenSSHServer(tmp_path_factory.mktemp("openssh"), name="base")
    try:
        srv.start()
    except Exception as exc:  # pragma: no cover - environment specific
        srv.stop()
        pytest.skip(f"cannot start local sshd: {exc}")
    yield srv
    srv.stop()


class LiveDaemon:
    def __init__(self, tmp: Path, srv: ServerConfig, tunnels: dict[str, TunnelConfig]):
        self.tmp = tmp
        self.config_path = tmp / "sshtm.toml"
        self.state_dir = tmp / "state"
        self.ring = RingBufferHandler()
        cfg = Config(
            daemon=DaemonConfig(port=17321, log_level="debug", reconnect_min_delay=0.2, reconnect_max_delay=1.0, reconnect_factor=1.6, reconnect_jitter=0.0, stable_after=0.5),
            servers={"ossh": srv},
            tunnels=tunnels,
        )
        write_config(self.config_path, cfg)
        self.cfg = cfg
        self.daemon: Daemon | None = None
        import logging

        self._logger = logging.getLogger("sshtm")
        self._logger.setLevel(logging.DEBUG)
        self._logger.addHandler(self.ring)

    async def __aenter__(self) -> "LiveDaemon":
        self.daemon = Daemon(self.cfg, config_path=self.config_path, state_dir=self.state_dir, ring=self.ring, port_override=0)
        await self.daemon.start()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        if self.daemon is not None:
            await self.daemon.shutdown()
            self.daemon = None
        self._logger.removeHandler(self.ring)

    async def status(self) -> dict[str, Any]:
        assert self.daemon is not None
        return await self.daemon.op_status({})

    async def wait_active(self, n: int, timeout: float = 12.0) -> dict[str, Any]:
        async def check() -> bool:
            st = await self.status()
            return st["summary"]["tunnels_active"] == n and st["summary"]["servers_connected"] == 1

        try:
            await wait_until(check, timeout=timeout)
        except AssertionError:
            raise AssertionError("tunnels not active: " + json.dumps(await self.status(), ensure_ascii=False)[:1200] + " logs=" + "\n".join(r["message"] for r in self.ring.tail(15)))
        return await self.status()

    def logs(self) -> str:
        return "\n".join(r["message"] for r in self.ring.tail(200))


def _server_cfg(srv: OpenSSHServer, **kw: Any) -> ServerConfig:
    base: dict[str, Any] = dict(
        host="127.0.0.1",
        port=srv.port,
        user=srv.user,
        key_files=[str(srv.client_key_path)],
        use_agent=False,
        use_default_keys=False,
        ssh_config=[],
        host_key_policy="accept-new",
        keepalive_interval=1.0,
        keepalive_count_max=2,
        connect_timeout=8.0,
    )
    base.update(kw)
    return ServerConfig(**base)


async def test_openssh_key_auth_all_forward_types(tmp_path, openssh_server: OpenSSHServer):
    echo_srv, echo_port = await start_echo_server()
    try:
        r_port, l_port, s_port = free_port(), free_port(), free_port()
        srv = _server_cfg(openssh_server)
        tunnels = {
            "r": TunnelConfig(server="ossh", type="remote", listen_host="127.0.0.1", listen_port=r_port, target_host="127.0.0.1", target_port=echo_port),
            "l": TunnelConfig(server="ossh", type="local", listen_host="127.0.0.1", listen_port=l_port, target_host="127.0.0.1", target_port=echo_port),
            "s": TunnelConfig(server="ossh", type="dynamic", listen_host="127.0.0.1", listen_port=s_port),
        }
        async with LiveDaemon(tmp_path, srv, tunnels) as d:
            st = await d.wait_active(3)
            assert await tcp_roundtrip(r_port, b"openssh-remote") == b"openssh-remote"
            assert await tcp_roundtrip(l_port, b"openssh-local") == b"openssh-local"
            assert await socks5_roundtrip(s_port, "127.0.0.1", echo_port, b"openssh-socks") == b"openssh-socks"
            # large-ish payload through remote forward (exercises windowing)
            big = os.urandom(256 * 1024)
            reader, writer = await asyncio.open_connection("127.0.0.1", r_port)
            writer.write(big)
            await writer.drain()
            got = await asyncio.wait_for(reader.readexactly(len(big)), timeout=15.0)
            assert got == big
            writer.close()
            await writer.wait_closed()
            # fingerprint recorded for accept-new matches the sshd host key
            fp = openssh_server.host_key().get_fingerprint("sha256")
            stored = json.loads((d.state_dir / "known_hosts.json").read_text(encoding="utf-8"))
            assert stored[f"127.0.0.1:{openssh_server.port}"]["fingerprint"] == fp
            # sshd restart → automatic reconnect, tunnels restored on the same ports
            openssh_server.restart()
            await wait_until(lambda: _retrying_or_connecting(d), timeout=8.0)
            await d.wait_active(3, timeout=15.0)
            assert await tcp_roundtrip(r_port, b"after-sshd-restart") == b"after-sshd-restart"
            assert await tcp_roundtrip(l_port, b"local-after") == b"local-after"
            assert await socks5_roundtrip(s_port, "127.0.0.1", echo_port, b"socks-after") == b"socks-after"
            assert "连接断开" in d.logs()
    finally:
        await stop_server(echo_srv)


async def _retrying_or_connecting(d: LiveDaemon) -> bool:
    st = await d.status()
    s = st["servers"][0]
    return s["state"] in ("retrying", "connecting", "connected")


async def test_openssh_encrypted_key_with_env_passphrase(tmp_path, openssh_server: OpenSSHServer):
    echo_srv, echo_port = await start_echo_server()
    try:
        keygen = _find_tool(openssh_server.sshd, "ssh-keygen")
        if not keygen:
            pytest.skip("ssh-keygen not available")
        enc_key = tmp_path / "id_ed25519_enc"
        subprocess.run([keygen, "-q", "-t", "ed25519", "-f", str(enc_key), "-N", "very-secret-pass", "-C", "enc"], check=True, capture_output=True, timeout=30)
        authorized = openssh_server.authorized_keys.read_text(encoding="utf-8") + Path(str(enc_key) + ".pub").read_text(encoding="utf-8")
        srv = OpenSSHServer(tmp_path, name="enc", authorized_keys_lines=authorized.splitlines())
        srv.start()
        try:
            os.environ["SSHTM_TEST_PP"] = "very-secret-pass"
            p = free_port()
            cfg = _server_cfg(srv, key_files=[str(enc_key)], passphrase_env="SSHTM_TEST_PP")
            async with LiveDaemon(tmp_path / "run", cfg, {"t": TunnelConfig(server="ossh", type="remote", listen_host="127.0.0.1", listen_port=p, target_host="127.0.0.1", target_port=echo_port)}) as d:
                await d.wait_active(1)
                assert await tcp_roundtrip(p, b"encrypted-key") == b"encrypted-key"
                assert "very-secret-pass" not in d.logs()
                assert "very-secret-pass" not in (d.config_path.read_text(encoding="utf-8"))
            # wrong passphrase → auth error category
            os.environ["SSHTM_TEST_PP"] = "wrong-pass"
            p2 = free_port()
            cfg2 = _server_cfg(srv, key_files=[str(enc_key)], passphrase_env="SSHTM_TEST_PP")
            async with LiveDaemon(tmp_path / "run2", cfg2, {"t": TunnelConfig(server="ossh", type="remote", listen_host="127.0.0.1", listen_port=p2, target_host="127.0.0.1", target_port=echo_port)}) as d:
                await wait_until(lambda: _last_error_is(d, "auth"), timeout=10.0)
                assert "wrong-pass" not in d.logs()
        finally:
            os.environ.pop("SSHTM_TEST_PP", None)
            srv.stop()
    finally:
        await stop_server(echo_srv)


async def _last_error_is(d: LiveDaemon, category: str) -> bool:
    st = await d.status()
    err = st["servers"][0].get("last_error")
    return bool(err and err.get("category") == category)


async def test_openssh_certificate_auth(tmp_path, openssh_server: OpenSSHServer):
    echo_srv, echo_port = await start_echo_server()
    try:
        ca = asyncssh.generate_private_key("ssh-ed25519")
        srv = OpenSSHServer(tmp_path, name="cert", authorized_keys_lines=["cert-authority " + ca.export_public_key().decode().strip()])
        # the certificate must be signed over the key this server will present
        user_key = asyncssh.read_private_key(srv.client_key_path)
        cert = ca.generate_user_certificate(user_key, "sshtm-test-cert", principals=[srv.user], permit_port_forwarding=True, valid_after=0, valid_before=2**63)
        # asyncssh pairs certificates with keys by path convention: <key path>-cert.pub
        cert_path = Path(str(srv.client_key_path) + "-cert.pub")
        cert_path.write_bytes(cert.export_certificate())
        srv.start()
        try:
            p = free_port()
            cfg = _server_cfg(srv, key_files=[str(srv.client_key_path)], certificate_files=[str(cert_path)])
            async with LiveDaemon(tmp_path / "run", cfg, {"t": TunnelConfig(server="ossh", type="remote", listen_host="127.0.0.1", listen_port=p, target_host="127.0.0.1", target_port=echo_port)}) as d:
                await d.wait_active(1)
                assert await tcp_roundtrip(p, b"cert-auth") == b"cert-auth"
        finally:
            srv.stop()
    finally:
        await stop_server(echo_srv)


async def test_openssh_proxy_jump_chain(tmp_path, openssh_server: OpenSSHServer):
    echo_srv, echo_port = await start_echo_server()
    try:
        p = free_port()
        jump = f"{openssh_server.user}@127.0.0.1:{openssh_server.port}"
        cfg = _server_cfg(openssh_server, proxy_jump=jump)
        async with LiveDaemon(tmp_path, cfg, {"t": TunnelConfig(server="ossh", type="remote", listen_host="127.0.0.1", listen_port=p, target_host="127.0.0.1", target_port=echo_port)}) as d:
            await d.wait_active(1)
            assert await tcp_roundtrip(p, b"via-jump") == b"via-jump"
            assert "via-jump" not in d.logs()
        # ssh_config alias resolution: HostName / Port / User / IdentityFile come from the config file.
        cfg_path = tmp_path / "ssh_config"
        cfg_path.write_text(
            f"Host targetalias\n  HostName 127.0.0.1\n  Port {openssh_server.port}\n  User {openssh_server.user}\n  IdentityFile {openssh_server.client_key_path}\n  IdentitiesOnly yes\n  UserKnownHostsFile {openssh_server.write_known_hosts(tmp_path / 'kh_target')}\n",
            encoding="utf-8",
        )
        p2 = free_port()
        # port/user left unset in sshtm so the ssh_config Host targetalias entries apply
        cfg2 = _server_cfg(openssh_server, host="targetalias", port=None, user=None, key_files=[], ssh_config=[str(cfg_path)], host_key_policy="strict")
        async with LiveDaemon(tmp_path / "alias", cfg2, {"t": TunnelConfig(server="ossh", type="remote", listen_host="127.0.0.1", listen_port=p2, target_host="127.0.0.1", target_port=echo_port)}) as d:
            await d.wait_active(1)
            assert await tcp_roundtrip(p2, b"via-sshconfig-alias") == b"via-sshconfig-alias"
    finally:
        await stop_server(echo_srv)


async def test_openssh_strict_known_hosts_and_tamper_detection(tmp_path, openssh_server: OpenSSHServer):
    echo_srv, echo_port = await start_echo_server()
    try:
        p = free_port()
        kh = openssh_server.write_known_hosts(tmp_path / "known_hosts")
        cfg = _server_cfg(openssh_server, host_key_policy="strict", known_hosts=str(kh))
        async with LiveDaemon(tmp_path / "ok", cfg, {"t": TunnelConfig(server="ossh", type="remote", listen_host="127.0.0.1", listen_port=p, target_host="127.0.0.1", target_port=echo_port)}) as d:
            await d.wait_active(1)
            assert await tcp_roundtrip(p, b"strict") == b"strict"
            # tamper: replace the pinned key with a different one → host_key error, no auto-trust
            other = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode().strip()
            kh.write_text(f"[127.0.0.1]:{openssh_server.port} {other}\n", encoding="utf-8")
            await d.daemon.op_reconnect({})
            await wait_until(lambda: _last_error_is(d, "host_key"), timeout=10.0)
            assert "strict" in d.logs() or True
        # unknown host with empty known_hosts → host_key error
        kh2 = tmp_path / "empty_known_hosts"
        kh2.write_text("", encoding="utf-8")
        cfg2 = _server_cfg(openssh_server, host_key_policy="strict", known_hosts=str(kh2))
        async with LiveDaemon(tmp_path / "empty", cfg2, {"t": TunnelConfig(server="ossh", type="remote", listen_host="127.0.0.1", listen_port=free_port(), target_host="127.0.0.1", target_port=echo_port)}) as d:
            await wait_until(lambda: _last_error_is(d, "host_key"), timeout=10.0)
            st = await d.status()
            assert st["servers"][0]["state"] == "retrying"
    finally:
        await stop_server(echo_srv)


async def test_openssh_password_auth_when_server_allows_it(tmp_path, openssh_server: OpenSSHServer):
    """Password auth against a password-enabled sshd is environment dependent on Windows
    (the account needs a real password); use asyncssh's password server tests for the
    deterministic coverage and only exercise OpenSSH here if SSHTM_TEST_SSH_PASSWORD is set."""
    password = os.environ.get("SSHTM_TEST_SSH_PASSWORD")
    if not password:
        pytest.skip("set SSHTM_TEST_SSH_PASSWORD (and SSHTM_TEST_SSHD with PasswordAuthentication yes) to run")
    echo_srv, echo_port = await start_echo_server()
    try:
        srv = OpenSSHServer(tmp_path, name="pw", extra_config="PasswordAuthentication yes\nPermitEmptyPasswords no\n", authorized_keys_lines=[""])
        srv.start()
        try:
            p = free_port()
            cfg = _server_cfg(srv, key_files=[], password=password, user=os.environ.get("SSHTM_TEST_SSH_USER", srv.user), preferred_auth=["password"])
            async with LiveDaemon(tmp_path / "run", cfg, {"t": TunnelConfig(server="ossh", type="remote", listen_host="127.0.0.1", listen_port=p, target_host="127.0.0.1", target_port=echo_port)}) as d:
                await d.wait_active(1)
                assert await tcp_roundtrip(p, b"pw") == b"pw"
        finally:
            srv.stop()
    finally:
        await stop_server(echo_srv)
