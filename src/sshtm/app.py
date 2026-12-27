"""Application service: tunnel CRUD, credential handling and engine coordination for the GUI.

The GUI talks only to `AppService`. Keeping persistence, keyring access and engine
reconciliation here makes the behaviour testable without Qt widgets.
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import replace
from typing import Any

from .credentials import (
    KeyringUnavailableError,
    delete_credentials,
    get_credentials,
    merge_credentials,
    replace_credentials,
    sanitize_credentials,
)
from .engine import Engine
from .store import DuplicateNameError, Tunnel, TunnelStore, parse_tunnel

LOGGER = logging.getLogger("sshtm.app")


class AppService:
    def __init__(self, store: TunnelStore, engine: Engine, settings_store=None):
        self.store = store
        self.engine = engine
        self.settings_store = settings_store
        if settings_store is not None:
            self.settings = settings_store.load()
            from .engine import EngineSettings

            self.engine.apply_settings(EngineSettings(
                reconnect_min_delay=self.settings.reconnect_min_delay,
                reconnect_max_delay=self.settings.reconnect_max_delay,
                reconnect_factor=self.settings.reconnect_factor,
                reconnect_jitter=self.settings.reconnect_jitter,
                stable_after=self.settings.stable_after,
                theme=self.settings.theme,
                accent=self.settings.accent,
                close_to_tray=self.settings.close_to_tray,
                autostart=self.settings.autostart,
            ))
        else:
            self.settings = None

    def save_settings(self, settings) -> None:
        """Validate, persist and apply GUI settings (backoff policy, theme, accent, tray)."""
        settings.validate()
        if self.settings_store is not None:
            self.settings_store.save(settings)
        self.settings = settings
        from .engine import EngineSettings

        self.engine.apply_settings(EngineSettings(
            reconnect_min_delay=settings.reconnect_min_delay,
            reconnect_max_delay=settings.reconnect_max_delay,
            reconnect_factor=settings.reconnect_factor,
            reconnect_jitter=settings.reconnect_jitter,
            stable_after=settings.stable_after,
            theme=settings.theme,
            accent=settings.accent,
            close_to_tray=settings.close_to_tray,
            autostart=settings.autostart,
        ))
        LOGGER.info("设置已保存。")

    def trusted_hosts(self) -> list[dict[str, Any]]:
        """Host keys recorded by the engine's accept-new trust store."""
        data = self.engine.trust_store._load()
        items = []
        for key, value in data.items():
            if isinstance(value, dict):
                items.append({"host": key, "algorithm": value.get("algorithm", ""), "fingerprint": value.get("fingerprint", ""), "recorded_at": value.get("recorded_at", 0.0)})
        return sorted(items, key=lambda x: x["host"])

    def forget_host(self, host_key: str) -> bool:
        data = self.engine.trust_store._load()
        if host_key not in data:
            return False
        host, _, port = host_key.rpartition(":")
        try:
            ok = self.engine.trust_store.remove(host, int(port))
        except ValueError:
            return False
        if ok:
            LOGGER.info("已移除信任的主机密钥记录：%s", host_key)
        return ok

    def data_location(self) -> dict[str, str]:
        from .credentials import KEYRING_SERVICE

        return {"data_dir": str(self.engine.data_dir), "database": str(self.store.path), "logs": str(self.engine.data_dir / "logs"), "keyring_service": KEYRING_SERVICE}

    # ------------------------------------------------------------------ queries

    def list_tunnels(self) -> list[Tunnel]:
        return self.store.list_tunnels()

    def get_tunnel(self, tunnel_id: str) -> Tunnel | None:
        return self.store.get_tunnel(tunnel_id)

    def statuses(self) -> dict[str, dict[str, Any]]:
        return self.engine.statuses()

    def has_stored_secret(self, tunnel_id: str, auth_method: str) -> bool:
        """Whether a usable secret is already in the keyring for this tunnel/method (for dialog hints)."""
        try:
            creds = get_credentials(tunnel_id)
        except KeyringUnavailableError:
            return False
        if auth_method == "password":
            return bool(creds.get("password"))
        if auth_method == "key":
            return bool(creds.get("passphrase"))
        return False

    # ------------------------------------------------------------------ mutations

    def save_tunnel(self, payload: dict[str, Any], existing: Tunnel | None = None) -> Tunnel:
        """Validate and persist a tunnel plus its secrets.

        Raises ValueError with a user-facing message for invalid input (nothing saved).
        Raises KeyringUnavailableError when secrets cannot be stored (nothing saved).
        """
        supplied = {"password": payload.get("password") or "", "passphrase": payload.get("passphrase") or ""}
        for key in ("password", "passphrase"):
            if not isinstance(supplied[key], str):
                raise ValueError("密码或口令必须是文本。")
        tunnel_id = existing.id if existing is not None else str(uuid.uuid4())
        now = time.time()
        tunnel = parse_tunnel(payload, tunnel_id, now=now, allow_zero_remote_port=existing is not None and existing.type == "remote")
        if existing is not None:
            tunnel = replace(tunnel, enabled=existing.enabled, created_at=existing.created_at, updated_at=now)
        auth = tunnel.auth_method
        if auth == "password":
            if not supplied["password"] and not (existing is not None and existing.auth_method == "password" and self.has_stored_secret(tunnel_id, "password")):
                raise ValueError("使用密码认证时请填写 SSH 密码。")
        if auth == "key" and supplied["passphrase"]:
            pass
        old_credentials = get_credentials(tunnel_id) if existing is not None else {}
        try:
            new_credentials = merge_credentials(tunnel_id, auth, supplied, existing_method=existing.auth_method if existing is not None else None)
        except KeyringUnavailableError:
            raise
        # Persist secrets first, then the row; roll back secrets if the row write fails.
        try:
            replace_credentials(tunnel_id, new_credentials)
            if existing is not None:
                if not self.store.update_tunnel(tunnel):
                    raise ValueError("该隧道已不存在，可能已被删除，请刷新后重试。")
            else:
                self.store.add_tunnel(tunnel)
        except Exception:
            try:
                replace_credentials(tunnel_id, old_credentials)
            except Exception:
                LOGGER.exception("回滚凭据失败。")
            raise
        self.engine.wake()
        LOGGER.info("已%s隧道“%s”。", "更新" if existing is not None else "添加", tunnel.name)
        return tunnel

    def reconnect(self, tunnel_ids: list[str]) -> None:
        """Restart the given tunnels now (manual retry from the GUI)."""
        self.engine.reconnect(tunnel_ids)
        LOGGER.info("已请求立即重连 %d 条隧道。", len(tunnel_ids))

    def set_enabled(self, tunnel_ids: list[str], enabled: bool) -> int:
        changed = 0
        for tid in tunnel_ids:
            if self.store.set_enabled(tid, enabled):
                changed += 1
        if changed:
            self.engine.wake()
            names = [t.name for t in (self.store.get_tunnel(i) for i in tunnel_ids) if t is not None]
            if names:
                LOGGER.info("已%s %d 条隧道：%s", "启用" if enabled else "停用", len(names), "、".join(names))
        return changed

    def delete_tunnels(self, tunnel_ids: list[str]) -> int:
        tunnels = [t for t in (self.store.get_tunnel(i) for i in tunnel_ids) if t is not None]
        count = self.store.delete_tunnels([t.id for t in tunnels])
        for t in tunnels:
            delete_credentials(t.id)
        if count:
            self.engine.wake()
            LOGGER.info("已删除 %d 条隧道：%s", count, "、".join(t.name for t in tunnels))
        return count
