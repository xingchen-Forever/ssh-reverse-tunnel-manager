"""Operating-system credential storage for tunnel secrets.

Passwords and private-key passphrases are stored per tunnel in the OS keyring
(Windows Credential Manager via keyring's WinVaultKeyring) as a JSON object under one
generic credential named after the tunnel id. They are never written to SQLite, logs,
config files or error messages.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import keyring

LOGGER = logging.getLogger("sshtm.credentials")
KEYRING_SERVICE = "sshtm.gui"
_ALLOWED_BY_METHOD = {
    "password": {"password"},
    "key": {"passphrase"},
}


class KeyringUnavailableError(RuntimeError):
    """The operating system keyring could not store or read credentials."""


def _keyring_usable() -> bool:
    try:
        kr = keyring.get_keyring()
    except Exception:  # pragma: no cover - defensive
        return False
    # The fail backend means no secure storage is configured; plaintext file backends are refused.
    module = type(kr).__module__
    return "fail" not in module.lower() and "keyrings.alt" not in module


def store_credentials(tunnel_id: str, credentials: dict[str, str]) -> None:
    """Persist a non-empty credentials dict. Raises KeyringUnavailableError on failure."""
    if not credentials:
        return
    if not _keyring_usable():
        raise KeyringUnavailableError("当前系统没有可用的安全凭据库（keyring），无法保存密码或私钥口令。")
    serialized = json.dumps(credentials, ensure_ascii=False)
    try:
        keyring.set_password(KEYRING_SERVICE, tunnel_id, serialized)
        if keyring.get_password(KEYRING_SERVICE, tunnel_id) != serialized:
            raise RuntimeError("credential read-back mismatch")
    except Exception as error:
        LOGGER.error("无法将凭据保存到系统凭据库（%s）。", type(error).__name__)
        raise KeyringUnavailableError("无法保存凭据到系统凭据库。请确认当前用户可访问 Windows 凭据管理器后重试。") from error


def get_credentials(tunnel_id: str) -> dict[str, str]:
    """Return stored credentials for a tunnel ({} when none). Never raises for missing entries."""
    try:
        stored = keyring.get_password(KEYRING_SERVICE, tunnel_id)
    except Exception as error:
        LOGGER.error("无法从系统凭据库读取凭据（%s）。", type(error).__name__)
        raise KeyringUnavailableError("无法读取系统凭据库中的凭据。") from error
    if not stored:
        return {}
    try:
        value = json.loads(stored)
    except ValueError:
        return {}
    if not isinstance(value, dict):
        return {}
    return {k: v for k, v in value.items() if isinstance(k, str) and isinstance(v, str)}


def replace_credentials(tunnel_id: str, credentials: dict[str, str]) -> None:
    if credentials:
        store_credentials(tunnel_id, credentials)
    else:
        delete_credentials(tunnel_id)


def delete_credentials(tunnel_id: str) -> None:
    try:
        keyring.delete_password(KEYRING_SERVICE, tunnel_id)
    except Exception as error:
        if type(error).__name__ != "PasswordDeleteError":
            LOGGER.error("无法从系统凭据库删除凭据（%s）。", type(error).__name__)


def allowed_keys_for(auth_method: str) -> set[str]:
    return set(_ALLOWED_BY_METHOD.get(auth_method, set()))


def sanitize_credentials(auth_method: str, credentials: dict[str, Any]) -> dict[str, str]:
    allowed = allowed_keys_for(auth_method)
    return {k: v for k, v in credentials.items() if k in allowed and isinstance(v, str) and v}


def merge_credentials(tunnel_id: str, auth_method: str, supplied: dict[str, str], *, existing_method: str | None) -> dict[str, str]:
    """Compute the credentials to store after a save.

    - supplied values override stored ones;
    - stored values are kept only when the authentication method is unchanged;
    - only secrets relevant to the chosen method are kept.
    """
    old = get_credentials(tunnel_id) if existing_method is not None else {}
    merged: dict[str, str] = {}
    if existing_method == auth_method:
        merged.update(sanitize_credentials(auth_method, old))
    merged.update(sanitize_credentials(auth_method, supplied))
    return merged
