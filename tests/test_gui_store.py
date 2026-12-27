"""Unit tests for the GUI data layer: SQLite store, validation, settings and keyring helpers."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

import pytest

from sshtm import credentials
from sshtm.store import (
    DuplicateNameError,
    GuiSettings,
    SettingsStore,
    Tunnel,
    TunnelStore,
    check_tunnel_input,
    default_data_dir,
    parse_tunnel,
)


def base_payload(**over: object) -> dict:
    p: dict = {
        "name": "家庭 NAS",
        "type": "remote",
        "ssh_host": "203.0.113.10",
        "ssh_port": "2222",
        "username": "deploy",
        "remote_host": "127.0.0.1",
        "remote_port": "8080",
        "local_host": "127.0.0.1",
        "local_port": "8000",
        "auth_method": "auto",
        "key_file": "",
        "ssh_config_file": "",
        "proxy_jump": "",
        "host_key_policy": "strict",
        "known_hosts_file": "",
        "keepalive_interval": "15",
        "enabled": True,
    }
    p.update(over)
    return p


def make(payload: dict, tid: str = "t1") -> Tunnel:
    return parse_tunnel(payload, tid, now=100.0)


# --------------------------------------------------------------------------- validation


def test_parse_remote_tunnel_normalises_fields() -> None:
    t = make(base_payload(ssh_port=" 2222 ", remote_port=8080, local_port="8000", name="  家庭 NAS  "))
    assert t.name == "家庭 NAS"
    assert t.ssh_port == 2222 and t.remote_port == 8080 and t.local_port == 8000
    assert t.type == "remote" and t.enabled is True
    assert t.keepalive_interval == 15.0
    assert t.created_at == 100.0 and t.updated_at == 100.0


def test_parse_optional_fields_become_none() -> None:
    t = make(base_payload(ssh_port="", username="  ", key_file="  ", proxy_jump="", ssh_config_file=""))
    assert t.ssh_port is None and t.username is None and t.key_file is None and t.proxy_jump is None and t.ssh_config_file is None


@pytest.mark.parametrize("field", ["name", "ssh_host", "remote_port", "local_port"])
def test_required_fields(field: str) -> None:
    with pytest.raises(ValueError, match="请填写"):
        make(base_payload(**{field: "   "}))


def test_blank_listen_and_target_hosts_fall_back_to_loopback() -> None:
    t = make(base_payload(remote_host="", local_host=""))
    assert t.remote_host == "127.0.0.1" and t.local_host == "127.0.0.1"
    with pytest.raises(ValueError, match="目标地址"):
        make(base_payload(type="local", local_host=""))


@pytest.mark.parametrize("value", ["0", "65536", "-1", "abc", "80.5", " 80 80", True])
def test_port_validation_rejects_bad_values(value) -> None:
    with pytest.raises(ValueError, match="端口"):
        make(base_payload(remote_port=value))


def test_ssh_port_optional_but_validated() -> None:
    with pytest.raises(ValueError, match="SSH 端口"):
        make(base_payload(ssh_port="0"))
    with pytest.raises(ValueError, match="SSH 端口"):
        make(base_payload(ssh_port="70000"))
    with pytest.raises(ValueError, match="SSH 端口"):
        make(base_payload(ssh_port="x"))


def test_remote_port_zero_only_when_allowed() -> None:
    with pytest.raises(ValueError):
        make(base_payload(remote_port="0"))
    t = parse_tunnel(base_payload(remote_port="0"), "t1", allow_zero_remote_port=True)
    assert t.remote_port == 0


def test_local_type_ignores_remote_host_and_requires_target() -> None:
    t = make(base_payload(type="local", remote_host="8.8.8.8", remote_port="15432", local_host="10.0.0.5", local_port="5432"))
    assert t.type == "local" and t.remote_host == "127.0.0.1" and t.remote_port == 15432 and t.local_host == "10.0.0.5" and t.local_port == 5432
    with pytest.raises(ValueError, match="目标端口"):
        make(base_payload(type="local", local_port=""))


def test_dynamic_type_clears_target() -> None:
    t = make(base_payload(type="dynamic", remote_host="127.0.0.1", remote_port="1080", local_host="ignored", local_port="1234"))
    assert t.type == "dynamic" and t.local_host == "" and t.local_port is None and t.remote_port == 1080


def test_remote_wildcard_host_becomes_empty() -> None:
    assert make(base_payload(remote_host="*")).remote_host == ""


def test_invalid_type_auth_policy() -> None:
    with pytest.raises(ValueError, match="转发类型"):
        make(base_payload(type="socks"))
    with pytest.raises(ValueError, match="认证方式"):
        make(base_payload(auth_method="magic"))
    with pytest.raises(ValueError, match="主机密钥"):
        make(base_payload(host_key_policy="trust-everything"))


def test_key_auth_requires_key_file() -> None:
    with pytest.raises(ValueError, match="私钥文件"):
        make(base_payload(auth_method="key", key_file=""))
    t = make(base_payload(auth_method="key", key_file="C:/keys/id_ed25519"))
    assert t.auth_method == "key" and t.key_file == "C:/keys/id_ed25519"


def test_control_characters_and_length_limits() -> None:
    with pytest.raises(ValueError):
        make(base_payload(name="bad\nname"))
    with pytest.raises(ValueError, match="过长"):
        make(base_payload(name="x" * 300))
    with pytest.raises(ValueError, match="空格"):
        make(base_payload(ssh_host="two words"))
    with pytest.raises(ValueError, match="空格"):
        make(base_payload(username="bad user"))
    with pytest.raises(ValueError, match="空格"):
        make(base_payload(remote_host="bad host"))


def test_keepalive_bounds() -> None:
    assert make(base_payload(keepalive_interval="0")).keepalive_interval == 0.0
    assert make(base_payload(keepalive_interval=0.5)).keepalive_interval == 0.5
    with pytest.raises(ValueError, match="保活"):
        make(base_payload(keepalive_interval="-1"))
    with pytest.raises(ValueError, match="保活"):
        make(base_payload(keepalive_interval="abc"))
    with pytest.raises(ValueError, match="保活"):
        make(base_payload(keepalive_interval=True))


def test_proxy_jump_validation() -> None:
    assert make(base_payload(proxy_jump="jump@bastion:2222")).proxy_jump == "jump@bastion:2222"
    with pytest.raises(ValueError, match="跳板机"):
        make(base_payload(proxy_jump="a@b:22,,c@d:22"))


def test_enabled_flag_parsing() -> None:
    assert make(base_payload(enabled=False)).enabled is False
    assert make(base_payload(enabled="false")).enabled is False
    assert make(base_payload(enabled="1")).enabled is True
    assert make(base_payload(enabled="off")).enabled is False


def test_non_dict_payload_rejected() -> None:
    with pytest.raises(ValueError):
        parse_tunnel(["not", "a", "dict"], "x")  # type: ignore[arg-type]


def test_check_tunnel_input_returns_field_errors() -> None:
    errors, ok = check_tunnel_input(base_payload(name="", ssh_host="", ssh_port="99999", remote_port="", local_port="0"))
    assert ok is False
    assert set(errors) == {"name", "ssh_host", "ssh_port", "remote_port", "local_port"}
    errors, ok = check_tunnel_input(base_payload(type="dynamic", local_host="", local_port=""))
    assert ok is True and errors == {}
    errors, ok = check_tunnel_input(base_payload(auth_method="key", key_file=""))
    assert ok is False and "key_file" in errors
    errors, ok = check_tunnel_input(base_payload(keepalive_interval="abc"))
    assert ok is False and "keepalive_interval" in errors


# --------------------------------------------------------------------------- store


@pytest.fixture()
def store(tmp_path: Path) -> TunnelStore:
    return TunnelStore(tmp_path / "tunnels.sqlite3")


def test_store_add_list_get(store: TunnelStore) -> None:
    store.add_tunnel(make(base_payload(), "a"))
    store.add_tunnel(make(base_payload(name="第二条", enabled=False), "b"))
    items = store.list_tunnels()
    assert [t.id for t in items] == ["a", "b"]
    b = store.get_tunnel("b")
    assert b is not None and b.name == "第二条" and b.enabled is False and b.remote_port == 8080
    assert store.get_tunnel("missing") is None


def test_store_duplicate_name_case_insensitive(store: TunnelStore) -> None:
    store.add_tunnel(make(base_payload(name="Family NAS"), "a"))
    with pytest.raises(DuplicateNameError, match="已存在"):
        store.add_tunnel(make(base_payload(name="family nas"), "b"))


def test_store_update_and_duplicate(store: TunnelStore) -> None:
    store.add_tunnel(make(base_payload(name="one"), "a"))
    store.add_tunnel(make(base_payload(name="two"), "b"))
    updated = make(base_payload(name="one-renamed", remote_port=9999), "a")
    assert store.update_tunnel(updated) is True
    got = store.get_tunnel("a")
    assert got is not None and got.name == "one-renamed" and got.remote_port == 9999
    with pytest.raises(DuplicateNameError):
        store.update_tunnel(make(base_payload(name="two"), "a"))
    assert store.update_tunnel(make(base_payload(), "ghost")) is False


def test_store_enable_disable_delete(store: TunnelStore) -> None:
    store.add_tunnel(make(base_payload(), "a"))
    store.add_tunnel(make(base_payload(name="b"), "b"))
    assert store.set_enabled("a", False) is True and store.get_tunnel("a").enabled is False
    assert store.set_enabled("missing", False) is False
    assert store.delete_tunnels(["a", "b", "missing"]) == 2
    assert store.list_tunnels() == []
    assert store.delete_tunnel("missing") is False


def test_store_persists_across_reopen(tmp_path: Path) -> None:
    path = tmp_path / "persist.sqlite3"
    s1 = TunnelStore(path)
    s1.add_tunnel(make(base_payload(auth_method="password"), "a"))
    s2 = TunnelStore(path)
    t = s2.get_tunnel("a")
    assert t is not None and t.name == "家庭 NAS" and t.auth_method == "password"


def test_store_never_contains_secrets(tmp_path: Path) -> None:
    path = tmp_path / "nosecret.sqlite3"
    s = TunnelStore(path)
    payload = base_payload(auth_method="password", password="SUPER-SECRET-PASSWORD", passphrase="SECRET-PASSPHRASE")
    t = parse_tunnel(payload, "a")
    s.add_tunnel(t)
    raw = path.read_bytes()
    assert b"SUPER-SECRET-PASSWORD" not in raw and b"SECRET-PASSPHRASE" not in raw
    conn = s._connect()
    try:
        columns = [col[1] for col in conn.execute("PRAGMA table_info(tunnels)")]
    finally:
        conn.close()
    assert not any("password" in col or "passphrase" in col for col in columns)
    assert "SUPER-SECRET-PASSWORD" not in json.dumps(t.public_dict()) and "SECRET-PASSPHRASE" not in json.dumps(t.public_dict())


def test_store_migrates_old_schema(tmp_path: Path) -> None:
    path = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE tunnels (id TEXT PRIMARY KEY, name TEXT NOT NULL, ssh_host TEXT NOT NULL, ssh_port INTEGER, username TEXT, remote_host TEXT, remote_port INTEGER, local_host TEXT, local_port INTEGER, auth_method TEXT, key_file TEXT, ssh_config_file TEXT, enabled INTEGER)")
    conn.execute("INSERT INTO tunnels VALUES ('legacy','旧隧道','1.2.3.4',22,'root','127.0.0.1',8000,'127.0.0.1',80,'password',NULL,NULL,1)")
    conn.commit()
    conn.close()
    s = TunnelStore(path)
    t = s.get_tunnel("legacy")
    assert t is not None and t.name == "旧隧道"
    assert t.type == "remote" and t.host_key_policy == "strict" and t.keepalive_interval == 15.0 and t.enabled is True


def test_default_data_dir_uses_env_override(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SSHTM_GUI_DATA_DIR", str(tmp_path / "custom"))
    assert default_data_dir() == tmp_path / "custom"
    monkeypatch.delenv("SSHTM_GUI_DATA_DIR")
    assert default_data_dir().name == "sshtm"


# --------------------------------------------------------------------------- settings


def test_gui_settings_roundtrip(tmp_path: Path) -> None:
    s = SettingsStore(tmp_path / "settings.json")
    default = s.load()
    assert default == GuiSettings()
    custom = GuiSettings(reconnect_min_delay=0.5, reconnect_max_delay=12.0, reconnect_factor=1.5, reconnect_jitter=0.1, stable_after=20.0, theme="dark", accent="#7C5CFF", close_to_tray=True, autostart=True)
    s.save(custom)
    loaded = s.load()
    assert loaded == custom
    assert json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))["theme"] == "dark"


def test_gui_settings_corrupt_file_falls_back(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text("{not json", encoding="utf-8")
    assert SettingsStore(path).load() == GuiSettings()
    path.write_text(json.dumps({"theme": "neon", "reconnect_min_delay": 1}), encoding="utf-8")
    assert SettingsStore(path).load() == GuiSettings()


@pytest.mark.parametrize(
    "over",
    [
        {"reconnect_min_delay": 0.0},
        {"reconnect_max_delay": 0.0},
        {"reconnect_min_delay": 10, "reconnect_max_delay": 5},
        {"reconnect_factor": 0.5},
        {"reconnect_jitter": 0.95},
        {"stable_after": -1},
        {"theme": "blue"},
        {"accent": "red"},
        {"accent": "#12345"},
        {"accent": "#GGGGGG"},
    ],
)
def test_gui_settings_validation(over: dict) -> None:
    s = GuiSettings(**over)
    with pytest.raises(ValueError):
        s.validate()
    with pytest.raises(ValueError):
        SettingsStore(Path("unused.json")).save(s)


def test_gui_settings_defaults_valid() -> None:
    GuiSettings().validate()


# --------------------------------------------------------------------------- credentials helpers (no real keyring needed)


def test_sanitize_and_merge_credentials(monkeypatch) -> None:
    stored = {"password": "old", "passphrase": "should-be-dropped"}
    monkeypatch.setattr(credentials, "get_credentials", lambda tid: dict(stored))
    assert credentials.sanitize_credentials("password", {"password": "p", "passphrase": "x", "other": "y"}) == {"password": "p"}
    assert credentials.allowed_keys_for("password") == {"password"}
    assert credentials.allowed_keys_for("key") == {"passphrase"}
    assert credentials.allowed_keys_for("auto") == set()
    # same method keeps stored secret when input is blank, new input overrides
    assert credentials.merge_credentials("t", "password", {"password": ""}, existing_method="password") == {"password": "old"}
    assert credentials.merge_credentials("t", "password", {"password": "new"}, existing_method="password") == {"password": "new"}
    # switching method discards the old secret
    assert credentials.merge_credentials("t", "password", {"password": ""}, existing_method="auto") == {}
    assert credentials.merge_credentials("t", "key", {"passphrase": "pp"}, existing_method="auto") == {"passphrase": "pp"}
    # new tunnel only stores supplied secret
    assert credentials.merge_credentials("t", "key", {"passphrase": ""}, existing_method=None) == {}


def test_store_credentials_requires_usable_backend(monkeypatch) -> None:
    class FailKeyring:
        pass

    FailKeyring.__module__ = "keyring.backends.fail"
    monkeypatch.setattr(credentials.keyring, "get_keyring", lambda: FailKeyring())
    with pytest.raises(credentials.KeyringUnavailableError):
        credentials.store_credentials("t", {"password": "x"})


def test_store_credentials_roundtrip_via_fake_keyring(monkeypatch) -> None:
    vault: dict[tuple[str, str], str] = {}

    class FakeKeyring:
        pass

    FakeKeyring.__module__ = "keyring.backends.Windows"
    monkeypatch.setattr(credentials.keyring, "get_keyring", lambda: FakeKeyring())
    monkeypatch.setattr(credentials.keyring, "set_password", lambda service, user, value: vault.__setitem__((service, user), value))
    monkeypatch.setattr(credentials.keyring, "get_password", lambda service, user: vault.get((service, user)))
    monkeypatch.setattr(credentials.keyring, "delete_password", lambda service, user: vault.pop((service, user), None) or (_ for _ in ()).throw(Exception("missing")))
    credentials.store_credentials("t1", {"password": "秘密-password"})
    assert vault[("sshtm.gui", "t1")] == json.dumps({"password": "秘密-password"}, ensure_ascii=False)
    assert credentials.get_credentials("t1") == {"password": "秘密-password"}
    credentials.replace_credentials("t1", {})
    assert credentials.get_credentials("t1") == {}
    # read-back mismatch is reported, not silently accepted
    monkeypatch.setattr(credentials.keyring, "get_password", lambda service, user: "different")
    with pytest.raises(credentials.KeyringUnavailableError):
        credentials.store_credentials("t2", {"password": "x"})
