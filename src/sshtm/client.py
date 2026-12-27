"""Synchronous client for the daemon control API and background process helpers."""

from __future__ import annotations

import http.client
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .errors import (
    DaemonNotRunningError,
    DaemonTimeoutError,
    EXIT_BAD_REQUEST,
    EXIT_CONFIG,
    SshtmError,
)
from .storage import read_json

DAEMON_INFO_FILE = "daemon.json"
CONTROL_TOKEN_FILE = "control.token"


class RpcError(SshtmError):
    """Error returned by the daemon's control API."""

    def __init__(self, message: str, *, code: str, details: dict[str, Any] | None = None):
        exit_code = EXIT_BAD_REQUEST
        if code == "config_error":
            exit_code = EXIT_CONFIG
        elif code == "daemon_not_running":
            exit_code = 3
        super().__init__(message, code=code, details=details)
        self.exit_code = exit_code


def read_daemon_info(state_dir: Path) -> dict[str, Any] | None:
    data = read_json(Path(state_dir) / DAEMON_INFO_FILE)
    return data if isinstance(data, dict) and data.get("port") else None


def _read_token(state_dir: Path) -> str | None:
    try:
        return (Path(state_dir) / CONTROL_TOKEN_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _http_request(host: str, port: int, method: str, path: str, *, body: bytes | None = None, headers: dict[str, str] | None = None, timeout: float = 15.0) -> tuple[int, dict[str, Any]]:
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        raw = resp.read()
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            data = {}
        return resp.status, data if isinstance(data, dict) else {}
    finally:
        try:
            conn.close()
        except Exception:
            pass


def ping(state_dir: Path, timeout: float = 1.5) -> dict[str, Any] | None:
    info = read_daemon_info(state_dir)
    if info is None:
        return None
    host = str(info.get("host", "127.0.0.1"))
    if host == "localhost":
        host = "127.0.0.1"
    try:
        status, data = _http_request(host, int(info["port"]), "GET", "/health", timeout=timeout)
    except (OSError, http.client.HTTPException, socket.timeout):
        return None
    if status == 200 and data.get("ok"):
        result = dict(data.get("result") or {})
        result.setdefault("pid", info.get("pid"))
        result.setdefault("port", info.get("port"))
        result.setdefault("host", info.get("host"))
        if info.get("config_path") is not None:
            result.setdefault("config_path", info.get("config_path"))
        return result
    return None


def rpc(state_dir: Path, op: str, params: dict[str, Any] | None = None, *, timeout: float = 30.0) -> Any:
    info = read_daemon_info(state_dir)
    if info is None:
        raise DaemonNotRunningError("守护进程未运行")
    token = _read_token(state_dir)
    if token is None:
        raise DaemonNotRunningError("找不到控制令牌（守护进程可能尚未就绪或已退出）")
    host = str(info.get("host", "127.0.0.1"))
    if host == "localhost":
        host = "127.0.0.1"
    payload = json.dumps({"op": op, "params": params or {}}, ensure_ascii=False).encode("utf-8")
    try:
        status, data = _http_request(
            host,
            int(info["port"]),
            "POST",
            "/rpc",
            body=payload,
            headers={"Content-Type": "application/json", "X-Sshtm-Token": token, "Content-Length": str(len(payload))},
            timeout=timeout,
        )
    except (ConnectionRefusedError, ConnectionResetError, ConnectionAbortedError, BrokenPipeError, socket.timeout, TimeoutError):
        raise DaemonNotRunningError("无法连接守护进程（可能已退出）") from None
    except (OSError, http.client.HTTPException) as exc:
        raise DaemonNotRunningError(f"无法连接守护进程：{exc}") from None
    if status == 200 and data.get("ok"):
        return data.get("result")
    err = data.get("error") if isinstance(data.get("error"), dict) else {}
    code = str(err.get("code") or "error")
    message = str(err.get("message") or f"守护进程返回错误（HTTP {status}）")
    raise RpcError(message, code=code, details=err.get("details") if isinstance(err.get("details"), dict) else {})


def daemon_log_path(state_dir: Path) -> Path:
    return Path(state_dir) / "logs" / "sshtm.log"


def daemon_stderr_path(state_dir: Path) -> Path:
    return Path(state_dir) / "logs" / "daemon.stderr.log"


def _spawn_detached(argv: list[str], stderr_path: Path) -> subprocess.Popen[bytes]:
    stderr_path.parent.mkdir(parents=True, exist_ok=True)
    err = open(stderr_path, "ab")
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": err,
        "close_fds": True,
    }
    if os.name == "nt":
        DETACHED_PROCESS = 0x00000008
        CREATE_NEW_PROCESS_GROUP = 0x00000200
        CREATE_NO_WINDOW = 0x08000000
        kwargs["creationflags"] = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    try:
        return subprocess.Popen(argv, **kwargs)
    finally:
        err.close()


def start_daemon(config_path: Path, state_dir: Path, *, host: str | None = None, port: int | None = None, wait_seconds: float = 15.0) -> dict[str, Any]:
    """Start `sshtm run` as a detached background process and wait until it answers ping."""
    existing = ping(state_dir)
    if existing is not None:
        return existing
    argv = [sys.executable, "-m", "sshtm", "run", "--config", str(Path(config_path).resolve()), "--state-dir", str(Path(state_dir).resolve())]
    if host:
        argv += ["--host", host]
    if port:
        argv += ["--port", str(port)]
    stderr_path = daemon_stderr_path(state_dir)
    proc = _spawn_detached(argv, stderr_path)
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        info = ping(state_dir, timeout=0.8)
        if info is not None:
            if info.get("pid") in (proc.pid, None):
                info["pid"] = proc.pid
            return info
        rc = proc.poll()
        if rc is not None:
            tail = _tail_text(stderr_path, 20)
            raise SshtmError(f"守护进程启动失败（退出码 {rc}）。{('错误输出：' + tail) if tail else '请查看日志文件 ' + str(daemon_log_path(state_dir))}", code="start_failed")
        time.sleep(0.15)
    raise DaemonTimeoutError("等待守护进程就绪超时；请查看日志 " + str(daemon_log_path(state_dir)))


def _tail_text(path: Path, lines: int) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    tail = "\n".join(text.splitlines()[-lines:]).strip()
    return tail


def stop_daemon(state_dir: Path, *, wait_seconds: float = 20.0) -> dict[str, Any]:
    info = ping(state_dir)
    if info is None:
        # Clean stale files if the process is gone.
        raise DaemonNotRunningError("守护进程未运行")
    try:
        rpc(state_dir, "shutdown", timeout=10.0)
    except SshtmError:
        pass
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if ping(state_dir, timeout=0.5) is None and read_daemon_info(state_dir) is None:
            return {"stopped": True, "pid": info.get("pid")}
        time.sleep(0.15)
    raise DaemonTimeoutError("等待守护进程停止超时；请检查日志 " + str(daemon_log_path(state_dir)))
