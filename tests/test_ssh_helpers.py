"""Credential resolution, option building, ProxyJump parsing and trust store tests."""

from __future__ import annotations

import os

import asyncssh
import pytest

from sshtm.config import ServerConfig
from sshtm.errors import ConfigError
from sshtm.ssh import (
    JumpHop,
    TrustStore,
    build_connect_kwargs,
    classify_error,
    fetch_host_key,
    parse_proxy_jump,
    resolve_credentials,
    resolve_password,
    resolve_passphrase,
)


def test_parse_proxy_jump_variants():
    assert parse_proxy_jump("bastion") == [JumpHop(None, "bastion", None)]
    assert parse_proxy_jump("jump@bastion") == [JumpHop("jump", "bastion", None)]
    assert parse_proxy_jump("jump@bastion:2222") == [JumpHop("jump", "bastion", 2222)]
    assert parse_proxy_jump("[::1]:2200") == [JumpHop(None, "::1", 2200)]
    assert parse_proxy_jump("u@[2001:db8::1]") == [JumpHop("u", "2001:db8::1", None)]
    assert parse_proxy_jump("a:22,b@c:23") == [JumpHop(None, "a", 22), JumpHop("b", "c", 23)]


@pytest.mark.parametrize("bad", ["", " ", "a,,b", "@host", "host:", "host:abc", "host:70000", "::1", "[::1", "[::1]x", ":22"])
def test_parse_proxy_jump_invalid(bad):
    with pytest.raises(ConfigError):
        parse_proxy_jump(bad)


def test_password_resolution_priority(tmp_path):
    pw_file = tmp_path / "pw.txt"
    pw_file.write_text("from-file\n", encoding="utf-8")
    env = {"PW_ENV": "from-env"}
    # explicit wins
    srv = ServerConfig(host="h", password="explicit", password_env="PW_ENV", password_file=str(pw_file))
    assert resolve_password(srv, env) == "explicit"
    # file beats env
    srv = ServerConfig(host="h", password_env="PW_ENV", password_file=str(pw_file))
    assert resolve_password(srv, env) == "from-file"
    # env used when no file
    srv = ServerConfig(host="h", password_env="PW_ENV")
    assert resolve_password(srv, env) == "from-env"
    # missing env → ConfigError naming the variable
    with pytest.raises(ConfigError) as ei:
        resolve_password(ServerConfig(host="h", password_env="MISSING_VAR"), env)
    assert "MISSING_VAR" in ei.value.message
    # missing file
    with pytest.raises(ConfigError) as ei:
        resolve_password(ServerConfig(host="h", password_file=str(tmp_path / "nope")), env)
    assert "无法读取" in ei.value.message
    # empty file
    empty = tmp_path / "empty.txt"
    empty.write_text("\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        resolve_password(ServerConfig(host="h", password_file=str(empty)), env)
    # CRLF trimmed
    crlf = tmp_path / "crlf.txt"
    crlf.write_bytes(b"secret\r\n")
    assert resolve_password(ServerConfig(host="h", password_file=str(crlf)), env) == "secret"


def test_passphrase_resolution(tmp_path):
    f = tmp_path / "pp"
    f.write_text("file-pp", encoding="utf-8")
    assert resolve_passphrase(ServerConfig(host="h", passphrase="x", passphrase_file=str(f), passphrase_env="E"), {"E": "e"}) == "x"
    assert resolve_passphrase(ServerConfig(host="h", passphrase_file=str(f), passphrase_env="E"), {"E": "e"}) == "file-pp"
    assert resolve_passphrase(ServerConfig(host="h", passphrase_env="E"), {"E": "e"}) == "e"
    with pytest.raises(ConfigError):
        resolve_passphrase(ServerConfig(host="h", passphrase_env="NOPE"), {})
    assert resolve_passphrase(ServerConfig(host="h"), {}) is None


def test_credentials_expand_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("SSHTM_TEST_HOME", str(tmp_path))
    srv = ServerConfig(host="h", key_files=["$SSHTM_TEST_HOME/id"], certificate_files=["~/cert.pub"])
    creds = resolve_credentials(srv)
    assert [os.path.normpath(p) for p in creds.key_files] == [os.path.normpath(os.path.join(str(tmp_path), "id"))]
    assert creds.certificate_files == [os.path.expanduser("~/cert.pub")]


def test_build_connect_kwargs_defaults():
    srv = ServerConfig(host="203.0.113.5")
    kw = build_connect_kwargs(srv)
    # port is passed as () when unset so an ssh_config "Port" entry can take effect
    assert kw["host"] == "203.0.113.5" and kw["port"] == ()
    assert "username" not in kw
    assert kw["config"] == ()  # default: read ~/.ssh/config
    # explicit empty list disables ssh_config; asyncssh would treat [] as "use defaults"
    kw_none = build_connect_kwargs(ServerConfig(host="h", ssh_config=[]))
    assert isinstance(kw_none["config"], list) and len(kw_none["config"]) == 1 and os.path.isfile(kw_none["config"][0]) and os.path.getsize(kw_none["config"][0]) == 0
    assert kw["client_keys"] == ()  # default keys / ssh_config IdentityFile enabled
    assert "password" not in kw and "passphrase" not in kw
    assert "agent_path" not in kw and "agent_identities" not in kw  # agent enabled by default
    assert kw["keepalive_interval"] == 15.0 and kw["keepalive_count_max"] == 3
    assert kw["encoding"] is None


def test_build_connect_kwargs_full():
    srv = ServerConfig(
        host="h",
        port=2222,
        user="u",
        password="pw",
        key_files=["/k1", "/k2"],
        certificate_files=["/c1"],
        passphrase="pp",
        use_agent=False,
        agent_path="/custom/agent",
        identities_only=True,
        preferred_auth=["publickey", "password"],
        gssapi=True,
        gss_host="gss.example",
        pkcs11_provider="/lib/pkcs11.so",
        pkcs11_pin="1234",
        ssh_config=["/etc/ssh/custom"],
        proxy_command="nc %h %p",
        host_key_alias="alias",
        kex_algs=["curve25519-sha256"],
        encryption_algs=["aes256-gcm@openssh.com"],
        mac_algs=["hmac-sha2-256"],
        server_host_key_algs=["ssh-ed25519"],
        keepalive_interval=0,
        keepalive_count_max=0,
    )
    kw = build_connect_kwargs(srv)
    assert kw["username"] == "u" and kw["password"] == "pw" and kw["passphrase"] == "pp"
    assert kw["client_keys"] == ["/k1", "/k2"] and kw["client_certs"] == ["/c1"]
    assert kw["agent_path"] is None  # agent disabled wins
    assert kw["preferred_auth"] == ["publickey", "password"]
    assert kw["gss_auth"] is True and kw["gss_kex"] is True and kw["gss_host"] == "gss.example"
    assert kw["pkcs11_provider"] == "/lib/pkcs11.so" and kw["pkcs11_pin"] == "1234"
    assert kw["config"] == ["/etc/ssh/custom"] and kw["proxy_command"] == "nc %h %p"
    assert kw["host_key_alias"] == "alias"
    assert kw["kex_algs"] == ["curve25519-sha256"] and kw["encryption_algs"] == ["aes256-gcm@openssh.com"] and kw["mac_algs"] == ["hmac-sha2-256"] and kw["server_host_key_algs"] == ["ssh-ed25519"]
    assert kw["keepalive_interval"] is None and kw["keepalive_count_max"] is None


def test_build_connect_kwargs_agent_and_default_keys_toggles():
    kw = build_connect_kwargs(ServerConfig(host="h", use_default_keys=False, ssh_config=[]))
    assert kw["client_keys"] is None and "agent_path" not in kw
    kw = build_connect_kwargs(ServerConfig(host="h", use_agent=False, agent_path="/x"))
    assert kw["agent_path"] is None
    kw = build_connect_kwargs(ServerConfig(host="h", agent_path="/x"))
    assert kw["agent_path"] == "/x"
    kw = build_connect_kwargs(ServerConfig(host="h", identities_only=True))
    assert kw["agent_identities"] is None  # nothing explicit to restrict to → agent identities disabled
    kw = build_connect_kwargs(ServerConfig(host="h", identities_only=True, key_files=["/k"]))
    assert kw["agent_path"] is None and kw["client_keys"] == ["/k"]  # explicit keys only, no agent keys


def test_default_keys_disabled_still_honours_ssh_config_identityfile(tmp_path):
    key_path = tmp_path / "cfg_key"
    key_path.write_bytes(asyncssh.generate_private_key("ssh-ed25519").export_private_key())
    cfg = tmp_path / "ssh_config"
    cfg.write_text(f"Host alias\n  HostName 127.0.0.1\n  User bob\n  IdentityFile {key_path}\n", encoding="utf-8")
    kw = build_connect_kwargs(ServerConfig(host="alias", use_default_keys=False, ssh_config=[str(cfg)]))
    assert [os.path.normcase(p) for p in kw["client_keys"]] == [os.path.normcase(str(key_path))]
    # without an IdentityFile entry there are simply no client keys
    cfg2 = tmp_path / "ssh_config2"
    cfg2.write_text("Host alias\n  HostName 127.0.0.1\n", encoding="utf-8")
    kw2 = build_connect_kwargs(ServerConfig(host="alias", use_default_keys=False, ssh_config=[str(cfg2)]))
    assert kw2["client_keys"] is None


def test_trust_store_roundtrip(tmp_path):
    store = TrustStore(tmp_path / "kh.json")
    assert store.get("127.0.0.1", 2222) is None
    store.record("127.0.0.1", 2222, "ssh-ed25519", "SHA256:abc")
    assert store.get("127.0.0.1", 2222)["fingerprint"] == "SHA256:abc"
    # reload from disk
    assert TrustStore(tmp_path / "kh.json").get("127.0.0.1", 2222)["algorithm"] == "ssh-ed25519"
    assert store.key("::1", 22) == "[::1]:22"
    assert store.remove("127.0.0.1", 2222) is True
    assert store.remove("127.0.0.1", 2222) is False


def test_classify_error_categories():
    assert classify_error(asyncssh.PermissionDenied("x"))[0] == "auth"
    assert classify_error(asyncssh.HostKeyNotVerifiable("x"))[0] == "host_key"
    assert classify_error(asyncssh.KeyExchangeFailed("x"))[0] == "kex"
    assert classify_error(asyncssh.ChannelListenError("x"))[0] == "forward_failed"
    assert classify_error(TimeoutError())[0] == "timeout"
    assert classify_error(ConnectionRefusedError())[0] == "refused"
    assert classify_error(asyncssh.ConnectionLost("x"))[0] == "connection_lost"
    assert classify_error(ConfigError("boom"))[0] == "config_error"
    assert classify_error(OSError("x"))[0] == "network"


async def test_fetch_host_key():
    from .helpers import FakeSSHServer

    srv = FakeSSHServer(users={"tester": "secret"})
    await srv.start()
    try:
        cfg = ServerConfig(host="127.0.0.1", port=srv.port, ssh_config=[], password="wrong-not-used", connect_timeout=5)
        info = await fetch_host_key(cfg)
        assert info.host == "127.0.0.1" and info.port == srv.port
        assert info.algorithm == srv.host_key.get_algorithm()
        assert info.fingerprint == srv.host_key.get_fingerprint("sha256")
        assert info.fingerprint.startswith("SHA256:")
        # fetch does not authenticate
        assert srv.auth_attempts == []
    finally:
        await srv.stop()
