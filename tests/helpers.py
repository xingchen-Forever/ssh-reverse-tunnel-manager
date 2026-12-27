"""Shared test helpers: an in-process asyncssh SSH server with password + public key auth,
remote/local forwarding support, plus local TCP echo servers."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field
from typing import Any

import asyncssh

from sshtm.config import DaemonConfig, ServerConfig, TunnelConfig, Config


async def echo_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


async def start_echo_server(host: str = "127.0.0.1") -> tuple[asyncio.AbstractServer, int]:
    server = await asyncio.start_server(echo_handler, host, 0)
    port = server.sockets[0].getsockname()[1]
    return server, port


async def stop_server(server: asyncio.AbstractServer | None) -> None:
    if server is None:
        return
    server.close()
    try:
        await asyncio.wait_for(server.wait_closed(), timeout=2.0)
    except Exception:
        pass


@dataclass
class FakeSSHServer:
    """A real SSH server (asyncssh) for end-to-end tests.

    password_auth=True accepts (username, password) in `users`.
    public_key auth accepts keys listed in `authorized_keys` (or any key if `accept_any_key`).
    """

    users: dict[str, str] = field(default_factory=dict)
    authorized_keys: list[asyncssh.SSHKey] = field(default_factory=list)
    accept_any_key: bool = False
    host_key: asyncssh.SSHKey | None = None
    acceptor: Any = None
    port: int = 0
    _connections: list[Any] = field(default_factory=list, repr=False)
    reject_listen: bool = False
    reject_all: bool = False
    auth_attempts: list[tuple[str, str]] = field(default_factory=list)
    listen_requests: list[tuple[str, int]] = field(default_factory=list)

    async def start(self, host: str = "127.0.0.1") -> "FakeSSHServer":
        if self.host_key is None:
            self.host_key = asyncssh.generate_private_key("ssh-ed25519")
        outer = self

        class _Server(asyncssh.SSHServer):
            def begin_auth(self, username: str) -> bool:
                return True

            def password_auth_supported(self) -> bool:
                return True

            def public_key_auth_supported(self) -> bool:
                return True

            def validate_password(self, username: str, password: str) -> bool:
                outer.auth_attempts.append((username, password))
                return outer.users.get(username) == password

            def validate_public_key(self, username: str, key: asyncssh.SSHKey) -> bool:
                outer.auth_attempts.append((username, key.get_algorithm()))
                if outer.accept_any_key:
                    return True
                return any(k.public_data == key.public_data for k in outer.authorized_keys)

            def server_requested(self, listen_host: str, listen_port: int):
                outer.listen_requests.append((listen_host, listen_port))
                if outer.reject_listen:
                    return False
                return True

            def connection_requested(self, dest_host: str, dest_port: int, orig_host: str, orig_port: int):
                # asyncssh rejects direct-tcpip by default; allow it so local forwarding (ssh -L) works.
                return True

            def connection_made(self, connection: asyncssh.SSHServerConnection) -> None:
                outer._connections.append(connection)

        self.acceptor = await asyncssh.create_server(
            _Server,
            host,
            self.port,
            server_host_keys=[self.host_key],
            encoding=None,
            reuse_address=True,
        )
        self.port = self.acceptor.sockets[0].getsockname()[1]
        return self

    @property
    def connections(self) -> list[Any]:
        """Currently open client connections (closed ones are pruned)."""
        self._connections = [c for c in self._connections if not c.is_closed()]
        return self._connections

    def known_hosts_line(self, host: str = "127.0.0.1") -> str:
        assert self.host_key is not None
        return f"[{host}]:{self.port} {self.host_key.export_public_key().decode().strip()}\n"

    def write_known_hosts(self, path: str | os.PathLike[str], host: str = "127.0.0.1") -> str:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(self.known_hosts_line(host))
        return str(path)

    async def drop_connections(self) -> None:
        """Abruptly kill every live client session (simulates network drop / server restart)."""
        conns = list(self.connections)
        for c in conns:
            try:
                c.abort()
            except Exception:
                pass
        await asyncio.sleep(0.05)

    async def stop(self) -> None:
        await self.drop_connections()
        if self.acceptor is not None:
            self.acceptor.close()
            try:
                await asyncio.wait_for(self.acceptor.wait_closed(), timeout=1.0)
            except Exception:
                pass
            self.acceptor = None


def free_port() -> int:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def wait_until(predicate, timeout: float = 10.0, interval: float = 0.05, message: str = "condition not met in time") -> None:
    """Poll an async predicate (callable returning bool or awaitable bool)."""
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        result = predicate()
        if asyncio.iscoroutine(result):
            result = await result
        if result:
            return
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(message)
        await asyncio.sleep(interval)


async def tcp_roundtrip(port: int, payload: bytes, host: str = "127.0.0.1", timeout: float = 3.0) -> bytes:
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
    try:
        writer.write(payload)
        await writer.drain()
        data = await asyncio.wait_for(reader.read(len(payload)), timeout=timeout)
        return data
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


async def socks5_roundtrip(proxy_port: int, target_host: str, target_port: int, payload: bytes, timeout: float = 3.0) -> bytes:
    reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", proxy_port), timeout=timeout)
    try:
        writer.write(b"\x05\x01\x00")
        await writer.drain()
        greeting = await asyncio.wait_for(reader.readexactly(2), timeout=timeout)
        assert greeting == b"\x05\x00", greeting
        host_b = target_host.encode("ascii")
        writer.write(b"\x05\x01\x00\x01" + bytes(int(x) for x in target_host.split(".")) + target_port.to_bytes(2, "big"))
        await writer.drain()
        rep = await asyncio.wait_for(reader.readexactly(10), timeout=timeout)
        assert rep[:2] == b"\x05\x00", rep
        writer.write(payload)
        await writer.drain()
        return await asyncio.wait_for(reader.read(len(payload)), timeout=timeout)
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


def make_server_config(port: int, **overrides: Any) -> ServerConfig:
    base: dict[str, Any] = dict(
        host="127.0.0.1",
        port=port,
        user="tester",
        password="secret",
        use_agent=False,
        use_default_keys=False,
        ssh_config=[],
        connect_timeout=5.0,
        keepalive_interval=0.4,
        keepalive_count_max=2,
        # Tests use a throwaway server with a fresh host key each run; strict is exercised explicitly.
        host_key_policy="accept-new",
    )
    base.update(overrides)
    return ServerConfig(**base)


def make_daemon_config(port: int, tunnels: dict[str, TunnelConfig] | None = None, **server_overrides: Any) -> Config:
    d = DaemonConfig(
        host="127.0.0.1",
        port=17321,  # harness passes port_override=0 so the OS assigns an ephemeral control port
        log_level="debug",
        reconnect_min_delay=0.15,
        reconnect_max_delay=0.6,
        reconnect_factor=1.6,
        reconnect_jitter=0.0,
        stable_after=0.5,
    )
    return Config(daemon=d, servers={"srv": make_server_config(port, **server_overrides)}, tunnels=dict(tunnels or {}))
