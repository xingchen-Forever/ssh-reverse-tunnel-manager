"""CLI end-to-end tests: real subprocesses (`python -m sshtm ...`) against a running daemon."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from .helpers import FakeSSHServer, free_port, start_echo_server, stop_server, tcp_roundtrip, wait_until


class Cli:
    def __init__(self, tmp_path: Path, env_extra: dict[str, str] | None = None):
        self.tmp_path = tmp_path
        self.config = tmp_path / "sshtm.toml"
        self.state = tmp_path / "state"
        self.env = dict(os.environ)
        self.env["SSHTM_CONFIG"] = str(self.config)
        self.env["SSHTM_STATE_DIR"] = str(self.state)
        self.env["PYTHONIOENCODING"] = "utf-8"
        self.env["PYTHONUTF8"] = "1"
        if env_extra:
            self.env.update(env_extra)

    async def run(self, *args: str, input_text: str | None = None, timeout: float = 40.0, env: dict[str, str] | None = None) -> tuple[int, str, str]:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "sshtm",
            *args,
            stdin=asyncio.subprocess.PIPE if input_text is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env or self.env,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(input_text.encode("utf-8") if input_text is not None else None), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise AssertionError(f"CLI command timed out: {args}")
        return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")

    async def ok(self, *args: str, **kw: Any) -> str:
        rc, out, err = await self.run(*args, **kw)
        assert rc == 0, f"command failed rc={rc}: {args}\nstdout={out}\nstderr={err}"
        return out

    async def json(self, *args: str, **kw: Any) -> Any:
        out = await self.ok(*args, "--json", **kw)
        return json.loads(out)

    async def stop_quietly(self) -> None:
        try:
            await self.run("stop", timeout=25.0)
        except Exception:
            pass


@pytest.fixture
async def cli(tmp_path):
    c = Cli(tmp_path)
    await c.ok("init")
    yield c
    await c.stop_quietly()


@pytest.fixture
async def ssh_server():
    srv = FakeSSHServer(users={"tester": "secret"})
    await srv.start()
    yield srv
    await srv.stop()


async def _add_local_server(c: Cli, srv: FakeSSHServer, sid: str = "local", password: str = "secret", extra: list[str] | None = None) -> None:
    args = ["server", "add", sid, "--host", "127.0.0.1", "--port", str(srv.port), "--user", "tester", "--password", password, "--host-key-policy", "accept-new", "--no-agent", "--no-default-keys", "--ssh-config", "", "--keepalive-interval", "5"]
    if extra:
        args += extra
    await c.ok(*args)


async def test_cli_offline_config_workflow(cli: Cli):
    # init creates sample; second init without --force fails
    rc, out, err = await cli.run("init")
    assert rc == 1 and "已存在" in err
    await cli.ok("init", "--force")
    assert "[daemon]" in cli.config.read_text(encoding="utf-8")
    # offline add server + tunnels
    out = await cli.ok("server", "add", "vps", "--host", "203.0.113.10", "--port", "2222", "--user", "tunnel", "--key", "~/.ssh/id_ed25519", "--password-env", "VPS_PASSWORD", "--host-key-policy", "accept-new")
    assert "已添加服务端 vps" in out and "守护进程未运行" in out
    servers = await cli.json("server", "list")
    assert servers["servers"][0]["id"] == "vps" and servers["servers"][0]["port"] == 2222
    assert servers["servers"][0]["key_files"] == ["~/.ssh/id_ed25519"]
    # secrets are redacted in JSON output
    assert servers["servers"][0]["password"] is None
    await cli.ok("server", "add", "pw", "--host", "203.0.113.11", "--password", "plain-secret-value")
    listed = await cli.ok("server", "list", "--json")
    assert "plain-secret-value" not in listed and '"***"' in listed
    # single tunnel add
    out = await cli.ok("add", "web", "--server", "vps", "--type", "remote", "--listen", "0.0.0.0:8080", "--target", "127.0.0.1:8000")
    assert "web" in out and "0.0.0.0:8080 -> 127.0.0.1:8000" in out
    # batch add with ranges and mapped target ports
    res = await cli.json("add", "--server", "vps", "--ports", "8001-8003,9000", "--listen-host", "0.0.0.0", "--target-host", "10.0.0.2", "--target-ports", "80,81,82,83")
    assert [a["id"] for a in res["added"]] == ["vps-8001", "vps-8002", "vps-8003", "vps-9000"]
    assert [a["tunnel"]["target_port"] for a in res["added"]] == [80, 81, 82, 83]
    # dynamic batch with prefix
    res = await cli.json("add", "--server", "vps", "--type", "dynamic", "--ports", "1080-1081", "--name-prefix", "socks")
    assert [a["id"] for a in res["added"]] == ["socks-1080", "socks-1081"]
    assert res["added"][0]["tunnel"]["listen_host"] == "127.0.0.1" and res["added"][0]["tunnel"].get("target_port") is None and res["added"][0]["tunnel"].get("target_host") is None
    # local add default listen host
    res = await cli.json("add", "db", "--server", "vps", "--type", "local", "--listen-port", "15432", "--target", "10.0.0.9:5432")
    assert res["added"][0]["tunnel"]["listen_host"] == "127.0.0.1"
    # invalid adds rejected without touching config
    before = cli.config.read_text(encoding="utf-8")
    rc, out, err = await cli.run("add", "web", "--server", "vps", "--listen-port", "1", "--target-port", "1")
    assert rc == 5 and "已存在" in err
    rc, out, err = await cli.run("add", "bad", "--server", "nope", "--listen-port", "1", "--target-port", "1")
    assert rc == 5 and "不存在" in err
    rc, out, err = await cli.run("add", "--server", "vps", "--ports", "70000")
    assert rc == 5 and "超出端口范围" in err
    assert cli.config.read_text(encoding="utf-8") == before
    # list + filter
    lst = await cli.json("list")
    ids = [t["id"] for t in lst["tunnels"]]
    assert ids == ["web", "vps-8001", "vps-8002", "vps-8003", "vps-9000", "socks-1080", "socks-1081", "db"]
    lst = await cli.json("list", "--server", "nope")
    assert lst["tunnels"] == []
    # check valid; broken config → exit code 2
    await cli.ok("check")
    good = cli.config.read_text(encoding="utf-8")
    cli.config.write_text(good.replace("port = 8080", "port = 99999"), encoding="utf-8")
    rc, out, err = await cli.run("check")
    assert rc == 2 and "listen_port" in err
    cli.config.write_text(good, encoding="utf-8")
    # update tunnel offline
    res = await cli.json("update", "web", "--listen-port", "8081", "--enabled", "false")
    assert res["tunnel"]["listen_port"] == 8081 and res["tunnel"]["enabled"] is False
    # disable/enable offline
    await cli.ok("disable", "db", "socks-1080")
    lst = {t["id"]: t for t in (await cli.json("list"))["tunnels"]}
    assert lst["db"]["enabled"] is False and lst["socks-1080"]["enabled"] is False and lst["web"]["enabled"] is False
    await cli.ok("enable", "web", "db")
    lst = {t["id"]: t for t in (await cli.json("list"))["tunnels"]}
    assert lst["web"]["enabled"] is True and lst["db"]["enabled"] is True and lst["socks-1080"]["enabled"] is False
    # remove specific, by server --all
    res = await cli.json("remove", "socks-1080", "socks-1081", "vps-9000")
    assert res["removed"] == ["socks-1080", "socks-1081", "vps-9000"]
    res = await cli.json("remove", "--server", "vps", "--all")
    assert sorted(res["removed"]) == sorted(["web", "vps-8001", "vps-8002", "vps-8003", "db"])
    assert (await cli.json("list"))["tunnels"] == []
    # remove missing tunnel → exit 5
    rc, out, err = await cli.run("remove", "ghost")
    assert rc == 5 and "不存在" in err
    # server remove with/without force
    await cli.ok("add", "tmp1", "--server", "pw", "--type", "dynamic", "--listen-port", "1088")
    rc, out, err = await cli.run("server", "remove", "pw")
    assert rc == 5 and "tmp1" in err
    res = await cli.json("server", "remove", "pw", "--force")
    assert res["removed_tunnels"] == ["tmp1"]
    # update server offline
    res = await cli.json("server", "update", "vps", "--port", "2200", "--host-key-policy", "strict", "--clear-password")
    # defaults (strict host key policy, no password) are omitted from the serialised form
    assert res["server"]["port"] == 2200 and res["server"].get("host_key_policy", "strict") == "strict" and res["server"].get("password") is None
    stored = cli.config.read_text(encoding="utf-8")
    assert 'password_env = "VPS_PASSWORD"' not in stored.split("[servers.vps]")[1].split("[servers.")[0]
    # status when not running → exit 3
    rc, out, err = await cli.run("status")
    assert rc == 3 and "未运行" in out
    rc, out, err = await cli.run("status", "--json")
    assert rc == 3 and json.loads(out)["error"]["code"] == "daemon_not_running"
    rc, out, err = await cli.run("reconnect")
    assert rc == 3
    # logs fallback offline is empty list, rc 0
    res = await cli.json("logs")
    assert res["logs"] == [] and res["daemon_online"] is False
    # batch offline
    ops = {
        "operations": [
            {"op": "add_tunnel", "tunnel": {"id": "b1", "server": "vps", "type": "dynamic", "listen_port": 2080}},
            {"op": "add_tunnels", "tunnels": [{"id": "b2", "server": "vps", "type": "dynamic", "listen_port": 2081}, {"id": "b3", "server": "vps", "type": "dynamic", "listen_port": 2082}]},
            {"op": "disable_tunnel", "id": "b2"},
            {"op": "remove_tunnel", "id": "b1"},
        ]
    }
    res = await cli.json("batch", "--file", "-", input_text=json.dumps(ops))
    assert res["succeeded"] == 4 and "failed" not in res
    assert [t["id"] for t in (await cli.json("list"))["tunnels"]] == ["b2", "b3"]
    # failing batch stops at the error and reports partial progress
    ops2 = {
        "operations": [
            {"op": "add_tunnel", "tunnel": {"id": "b4", "server": "vps", "type": "dynamic", "listen_port": 2083}},
            {"op": "enable_tunnel", "id": "b2"},
            {"op": "add_tunnel", "tunnel": {"id": "b5", "server": "ghost", "type": "dynamic", "listen_port": 2084}},
            {"op": "add_tunnel", "tunnel": {"id": "b6", "server": "vps", "type": "dynamic", "listen_port": 2085}},
        ]
    }
    rc, out, err = await cli.run("batch", "--file", "-", "--json", input_text=json.dumps(ops2))
    assert rc == 5
    data = json.loads(out)
    assert data["succeeded"] == 2 and data["failed"]["index"] == 2 and data["failed"]["error"]["code"] == "validation_error"
    # ops before the failure were applied; ops after it were not
    after = {t["id"]: t for t in (await cli.json("list"))["tunnels"]}
    assert "b4" in after and after["b2"]["enabled"] is True and "b5" not in after and "b6" not in after
    # malformed input → validation error exit 5
    rc, out, err = await cli.run("batch", "--file", "-", input_text="not json")
    assert rc == 5 and "JSON" in err


async def test_cli_online_lifecycle(cli: Cli, ssh_server: FakeSSHServer):
    echo_srv, echo_port = await start_echo_server()
    try:
        await _add_local_server(cli, ssh_server)
        r1, r2, s1 = free_port(), free_port(), free_port()
        await cli.ok("add", "web", "--server", "local", "--type", "remote", "--listen", f"127.0.0.1:{r1}", "--target", f"127.0.0.1:{echo_port}")
        await cli.ok("add", "socks", "--server", "local", "--type", "dynamic", "--listen", f"127.0.0.1:{s1}")
        # start detached daemon
        out = await cli.ok("start", "--port", str(free_port()))
        assert "守护进程已启动" in out
        st = await cli.json("status")
        assert st["summary"]["tunnels_active"] == 2 and st["summary"]["servers_connected"] == 1
        assert await tcp_roundtrip(r1, b"cli-remote") == b"cli-remote"
        # start again → idempotent
        out = await cli.ok("start")
        assert "已在运行" in out
        # online batch add is live without restart
        res = await cli.json("add", "--server", "local", "--type", "remote", "--ports", f"{r2},{free_port()}", "--listen-host", "127.0.0.1", "--target-host", "127.0.0.1", "--target-ports", f"{echo_port},{echo_port}")
        assert [a["id"] for a in res["added"]] == [f"local-{r2}", res["added"][1]["id"]]
        await wait_until(lambda: _active(cli, 4), timeout=8.0)
        assert await tcp_roundtrip(r2, b"batch-live") == b"batch-live"
        # live list shows states
        live = await cli.json("list", "--live")
        assert all(t["state"] == "active" for t in live["tunnels"]) and live["daemon_online"] is True
        # disable → listener closed, enable → back
        await cli.ok("disable", f"local-{r2}")
        await wait_until(lambda: _state(cli, f"local-{r2}", "disabled"), timeout=5.0)
        with pytest.raises(OSError):
            await tcp_roundtrip(r2, b"x", timeout=0.5)
        await cli.ok("enable", f"local-{r2}")
        await wait_until(lambda: _state(cli, f"local-{r2}", "active"), timeout=8.0)
        assert await tcp_roundtrip(r2, b"enabled") == b"enabled"
        # online remove
        await cli.ok("remove", "web")
        async def web_gone_socks_active() -> bool:
            return await _state(cli, "socks", "active") and await _missing(cli, "web")

        await wait_until(web_gone_socks_active, timeout=5.0)
        with pytest.raises(OSError):
            await tcp_roundtrip(r1, b"x", timeout=0.5)
        # logs show events, never contain the password
        logs = await cli.json("logs", "-n", "100")
        text = "\n".join(l["message"] for l in logs["logs"])
        assert "已建立" in text and "已删除" not in text  # removal is a control op; no log for it
        assert "secret" not in text
        # reconnect
        res = await cli.json("reconnect", "local")
        assert res["reconnect_requested"] == ["local"]
        await wait_until(lambda: _active(cli, 3), timeout=8.0)
        # trust writes fingerprint store
        res = await cli.json("trust", "local")
        assert res["fingerprint"] == ssh_server.host_key.get_fingerprint("sha256")
        assert (cli.state / "known_hosts.json").exists()
        # restart tunnel
        res = await cli.json("restart-tunnel", "socks")
        assert res["restarted"] is True
        await wait_until(lambda: _state(cli, "socks", "active"), timeout=8.0)
        # batch online
        p_new = free_port()
        ops = {"operations": [{"op": "add_tunnel", "tunnel": {"id": "b", "server": "local", "type": "remote", "listen_host": "127.0.0.1", "listen_port": p_new, "target_host": "127.0.0.1", "target_port": echo_port}}, {"op": "disable_tunnel", "id": "b"}]}
        res = await cli.json("batch", "--file", "-", input_text=json.dumps(ops))
        assert res["succeeded"] == 2
        await wait_until(lambda: _state(cli, "b", "disabled"), timeout=5.0)
        # persisted config reflects online changes
        text = cli.config.read_text(encoding="utf-8")
        assert "[tunnels.b]" in text and "[tunnels.web]" not in text
        # stop
        out = await cli.ok("stop")
        assert "已停止" in out
        rc, out, err = await cli.run("status")
        assert rc == 3
        # logs fallback reads file
        res = await cli.json("logs", "-n", "5")
        assert res["daemon_online"] is False and len(res["logs"]) > 0
        # tunnel ports are released after stop
        with pytest.raises(OSError):
            await tcp_roundtrip(r2, b"x", timeout=0.5)
    finally:
        await stop_server(echo_srv)


async def _active(cli: Cli, n: int) -> bool:
    st = await cli.json("status")
    return st["summary"]["tunnels_active"] == n


async def _state(cli: Cli, tid: str, state: str) -> bool:
    st = await cli.json("status")
    t = next((x for x in st["tunnels"] if x["id"] == tid), None)
    return t is not None and t["state"] == state


async def _missing(cli: Cli, tid: str) -> bool:
    st = await cli.json("status")
    return all(x["id"] != tid for x in st["tunnels"])


async def test_cli_restart_and_env_password(cli: Cli, ssh_server: FakeSSHServer, tmp_path):
    echo_srv, echo_port = await start_echo_server()
    try:
        # password via environment variable: must be present in the environment of `sshtm start`
        env = dict(cli.env)
        env["TEST_SSH_PASSWORD"] = "secret"
        await cli.ok("server", "add", "local", "--host", "127.0.0.1", "--port", str(ssh_server.port), "--user", "tester", "--password-env", "TEST_SSH_PASSWORD", "--host-key-policy", "accept-new", "--no-agent", "--no-default-keys", "--ssh-config", "", env=env)
        text = cli.config.read_text(encoding="utf-8")
        assert "secret" not in text and 'password_env = "TEST_SSH_PASSWORD"' in text
        p = free_port()
        await cli.ok("add", "t", "--server", "local", "--type", "remote", "--listen", f"127.0.0.1:{p}", "--target", f"127.0.0.1:{echo_port}", env=env)
        ctl = free_port()
        await cli.ok("start", "--port", str(ctl), env=env)
        await wait_until(lambda: _active(cli, 1), timeout=8.0)
        assert await tcp_roundtrip(p, b"env-pw") == b"env-pw"
        old_pid = (await cli.json("status"))["pid"]
        # restart picks up env again; new pid
        await cli.ok("restart", "--port", str(ctl), env=env)
        st = await cli.json("status")
        assert st["pid"] != old_pid
        await wait_until(lambda: _active(cli, 1), timeout=8.0)
        assert await tcp_roundtrip(p, b"after-restart") == b"after-restart"
        # daemon without the env var cannot resolve the password → auth/config error surfaced in status
        await cli.ok("stop")
        env2 = dict(cli.env)
        env2.pop("TEST_SSH_PASSWORD", None)
        await cli.ok("start", "--port", str(ctl), env=env2)
        await wait_until(lambda: _failed_with(cli, "config_error"), timeout=8.0)
        st = await cli.json("status")
        assert "TEST_SSH_PASSWORD" in st["servers"][0]["last_error"]["message"]
        assert st["tunnels"][0]["state"] == "retrying"
    finally:
        await stop_server(echo_srv)


async def _failed_with(cli: Cli, category: str) -> bool:
    st = await cli.json("status")
    err = st["servers"][0].get("last_error")
    return bool(err and err.get("category") == category)


async def test_cli_run_foreground_and_control_api_auth(cli: Cli, ssh_server: FakeSSHServer):
    echo_srv, echo_port = await start_echo_server()
    try:
        await _add_local_server(cli, ssh_server)
        p = free_port()
        await cli.ok("add", "t", "--server", "local", "--type", "remote", "--listen", f"127.0.0.1:{p}", "--target", f"127.0.0.1:{echo_port}")
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "sshtm", "run", "--port", str(free_port()),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=cli.env,
        )
        try:
            async def foreground_ready() -> bool:
                rc, out, err = await cli.run("status", "--json")
                if rc == 3:  # daemon still starting up
                    return False
                assert rc == 0, err
                return json.loads(out)["summary"]["tunnels_active"] == 1

            await wait_until(foreground_ready, timeout=15.0)
            assert await tcp_roundtrip(p, b"foreground") == b"foreground"
            info = json.loads((cli.state / "daemon.json").read_text(encoding="utf-8"))
            token = (cli.state / "control.token").read_text(encoding="utf-8").strip()
            import urllib.request
            import urllib.error

            def post(token_value: str | None) -> tuple[int, dict[str, Any]]:
                req = urllib.request.Request(f"http://{info['host']}:{info['port']}/rpc", data=json.dumps({"op": "status"}).encode(), headers={"Content-Type": "application/json", **({"X-Sshtm-Token": token_value} if token_value is not None else {})}, method="POST")
                try:
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        return resp.status, json.loads(resp.read().decode())
                except urllib.error.HTTPError as e:
                    return e.code, json.loads(e.read().decode())

            code, body = post(token)
            assert code == 200 and body["ok"] and body["result"]["summary"]["tunnels_active"] == 1
            code, body = post(None)
            assert code == 401 and body["ok"] is False and body["error"]["code"] == "unauthorized"
            code, body = post("wrong-token")
            assert code == 401
            # non-loopback binding is refused by the daemon
            await cli.ok("stop")
            proc2 = await asyncio.create_subprocess_exec(sys.executable, "-m", "sshtm", "run", "--host", "0.0.0.0", "--port", str(free_port()), stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=cli.env)
            out, err = await asyncio.wait_for(proc2.communicate(), timeout=15.0)
            assert proc2.returncode == 2 and "回环" in err.decode("utf-8", "replace")
        finally:
            if proc.returncode is None:
                await cli.stop_quietly()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=10.0)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()
    finally:
        await stop_server(echo_srv)
