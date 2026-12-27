"""Shared error types and exit codes."""

from __future__ import annotations

from typing import Any

# Process exit codes (see docs/operations.md).
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_CONFIG = 2
EXIT_NOT_RUNNING = 3
EXIT_ALREADY_RUNNING = 4
EXIT_BAD_REQUEST = 5
EXIT_TIMEOUT = 6


class SshtmError(Exception):
    """Base error with a stable machine-readable code."""

    code = "error"
    exit_code = EXIT_ERROR

    def __init__(self, message: str, *, code: str | None = None, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        self.details: dict[str, Any] = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


class ConfigError(SshtmError):
    """Invalid configuration value or structure."""

    code = "config_error"
    exit_code = EXIT_CONFIG


class NotFoundError(SshtmError):
    code = "not_found"
    exit_code = EXIT_BAD_REQUEST


class ConflictError(SshtmError):
    code = "conflict"
    exit_code = EXIT_BAD_REQUEST


class ValidationError(SshtmError):
    code = "validation_error"
    exit_code = EXIT_BAD_REQUEST


class DaemonNotRunningError(SshtmError):
    code = "daemon_not_running"
    exit_code = EXIT_NOT_RUNNING


class DaemonAlreadyRunningError(SshtmError):
    code = "daemon_already_running"
    exit_code = EXIT_ALREADY_RUNNING


class DaemonTimeoutError(SshtmError):
    code = "timeout"
    exit_code = EXIT_TIMEOUT
