"""Tests for configuration model, parsing, validation and serialisation."""

from __future__ import annotations

import pytest

from sshtm.config import (
    Config,
    DaemonConfig,
    ServerConfig,
    TunnelConfig,
    config_from_dict,
    load_toml_text,
    server_to_dict,
    tunnel_to_dict,
)
from sshtm.errors import ConfigError
from sshtm.storage import SAMPLE_CONFIG, render_config, write_config


def test_sample_config_is_valid_and_empty():
    cfg = load_toml_text(SAMPLE_CONFIG)
    assert cfg.servers == {} and cfg.tunnels == {}
    assert cfg.daemon.port == 17321


def test_full_config_roundtrip():
    cfg = config_from_dict(
        {
            "daemon": {"port": 18000, "log_level": "debug", "reconnect_min_delay": 0.5, "reconnect_max_delay": 10, "reconnect_factor": 1.5, "reconnect_jitter": 0.1, "stable_after": 5},
            "servers": {
                "vps-1": {
                    "host": "203.0.113.10",
                    "port": 2222,
                    "user": "tunnel",
                    "password_env": "VPS_PASS",
                    "key_files": ["~/.ssh/id_ed25519", "keys/second"],
                    "certificate_files": ["keys/second-cert.pub"],
                    "passphrase_env": "KEY_PP",
                    "host_key_policy": "accept-new",
                    "proxy_jump": "jump@bastion:2200",
                    "preferred_auth": ["publickey", "password"],
                    "kex_algs": ["curve25519-sha256"],
                    "connect_timeout": 8.5,
                    "keepalive_interval": 20,
                    "keepalive_count_max": 4,
                    "use_agent": False,
                }
            },
            "tunnels": {
                "web": {"server": "vps-1", "type": "remote", "listen_host": "0.0.0.0", "listen_port": 8080, "target_host": "127.0.0.1", "target_port": 8000},
                "db": {"server": "vps-1", "type": "local", "listen_host": "127.0.0.1", "listen_port": 15432, "target_host": "10.0.0.9", "target_port": 5432, "enabled": False},
                "socks": {"server": "vps-1", "type": "dynamic", "listen_port": 1080},
            },
        }
    )
    assert cfg.daemon.port == 18000
    assert cfg.servers["vps-1"].key_files == ["~/.ssh/id_ed25519", "keys/second"]
    assert cfg.servers["vps-1"].port == 2222
    assert cfg.tunnels["web"].listen_host == "0.0.0.0"
    assert cfg.tunnels["db"].enabled is False
    assert cfg.tunnels["socks"].listen_host == "127.0.0.1" and cfg.tunnels["socks"].target_host is None
    # round-trip through TOML
    text = render_config(cfg)
    cfg2 = load_toml_text(text)
    assert cfg2.to_dict() == cfg.to_dict()


def test_secrets_never_in_repr():
    s = ServerConfig(host="h", password="topsecret", passphrase="keysecret")
    assert "topsecret" not in repr(s) and "keysecret" not in repr(s)


def test_public_dict_redacts_secrets():
    cfg = Config(servers={"a": ServerConfig(host="h", password="p", passphrase="q", pkcs11_pin="1234")}, tunnels={})
    d = cfg.to_public_dict()
    assert d["servers"]["a"]["password"] == "***"
    assert d["servers"]["a"]["passphrase"] == "***"
    assert d["servers"]["a"]["pkcs11_pin"] == "***"


@pytest.mark.parametrize(
    "data, match",
    [
        ({"daemon": {"port": 70000}}, "daemon.port"),
        ({"daemon": {"host": "0.0.0.0"}}, "回环"),
        ({"daemon": {"log_level": "verbose"}}, "log_level"),
        ({"daemon": {"reconnect_factor": 0.5}}, "reconnect_factor"),
        ({"daemon": {"reconnect_jitter": 2}}, "reconnect_jitter"),
        ({"servers": {"a": {"host": ""}}}, "host"),
        ({"servers": {"a": {"host": "h", "port": 0}}}, "server.port"),
        ({"servers": {"a": {"host": "h", "port": "22"}}}, "server.port"),
        ({"servers": {"a": {"host": "h", "host_key_policy": "tofu"}}}, "host_key_policy"),
        ({"servers": {"a": {"host": "h", "preferred_auth": ["magic"]}}}, "preferred_auth"),
        ({"servers": {"a": {"host": "h", "unknown": 1}}}, "未知字段"),
        ({"servers": {"bad id!": {"host": "h"}}}, "ID"),
        ({"servers": {"a": {"host": "h"}, "A": {"host": "h"}}}, "冲突"),
        ({"tunnels": {"t": {"server": "missing", "type": "remote", "listen_port": 1, "target_host": "x", "target_port": 1}}}, "不存在的服务端"),
        ({"servers": {"a": {"host": "h"}}, "tunnels": {"t": {"server": "a", "type": "remote", "listen_port": 70000, "target_host": "x", "target_port": 1}}}, "listen_port"),
        ({"servers": {"a": {"host": "h"}}, "tunnels": {"t": {"server": "a", "type": "remote", "listen_port": 10, "target_host": "x"}}}, "target_port"),
        ({"servers": {"a": {"host": "h"}}, "tunnels": {"t": {"server": "a", "type": "dynamic", "listen_port": 10, "target_host": "x"}}}, "dynamic"),
        ({"servers": {"a": {"host": "h"}}, "tunnels": {"t": {"server": "a", "type": "socks", "listen_port": 10}}}, "tunnel.type"),
        ({"servers": {"a": {"host": "h"}}, "tunnels": {"t": {"server": "a", "type": "remote", "listen_port": 10, "target_host": "x", "target_port": 1, "enabled": "yes"}}}, "enabled"),
        ({"bogus": {}}, "未知表"),
        ({"servers": {"a": {"host": "h", "key_files": "not-a-list"}}}, "key_files"),
        ({"servers": {"a": {"host": "h", "connect_timeout": -1}}}, "connect_timeout"),
    ],
)
def test_invalid_configs_rejected(data, match):
    with pytest.raises(ConfigError) as ei:
        config_from_dict(data)
    assert match in ei.value.message, ei.value.message


def test_invalid_toml_syntax():
    with pytest.raises(ConfigError) as ei:
        load_toml_text("[daemon\nport=1")
    assert "TOML" in ei.value.message


def test_remote_listen_host_may_be_empty_but_local_defaults_to_loopback():
    r = TunnelConfig(server="a", type="remote", listen_host="", listen_port=80, target_host="x", target_port=81)
    r.validate()
    assert r.listen_host == ""
    loc = TunnelConfig(server="a", type="local", listen_host="", listen_port=80, target_host="x", target_port=81)
    loc.validate()
    assert loc.listen_host == "127.0.0.1"
    with pytest.raises(ConfigError):
        TunnelConfig(server="a", type="local", listen_host="bad host", listen_port=80, target_host="x", target_port=81).validate()


def test_server_to_dict_omits_defaults():
    srv = ServerConfig(host="h", port=2222, user="u", key_files=["k"])
    d = server_to_dict(srv)
    assert d == {"host": "h", "port": 2222, "user": "u", "key_files": ["k"]}
    assert list(d)[0] == "host"


def test_tunnel_to_dict_dynamic_minimal():
    t = TunnelConfig(server="a", type="dynamic", listen_port=1080)
    t.validate()
    assert tunnel_to_dict(t) == {"server": "a", "type": "dynamic", "listen_port": 1080, "listen_host": "127.0.0.1"}


def test_listen_port_zero_means_auto_assign():
    # 0 is accepted for every type: the OS/server picks a free port (reported as bound_port at runtime).
    for typ, extra in (("remote", {"target_host": "x", "target_port": 1}), ("local", {"target_host": "x", "target_port": 1}), ("dynamic", {})):
        t = TunnelConfig(server="a", type=typ, listen_port=0, **extra)
        t.validate()
        assert t.listen_port == 0


def test_render_config_preserves_comments_and_other_keys(tmp_path):
    path = tmp_path / "sshtm.toml"
    path.write_text(
        "# 顶部注释\n[daemon]\nport = 17321 # 控制端口注释\nlog_level = \"info\"\n\n# 服务端注释\n[servers.a]\nhost = \"1.2.3.4\" # 主机注释\nuser = \"root\"\n",
        encoding="utf-8",
    )
    cfg = config_from_dict({"daemon": {"port": 17400}, "servers": {"a": {"host": "1.2.3.4", "user": "root"}}, "tunnels": {"t": {"server": "a", "type": "remote", "listen_port": 80, "target_host": "127.0.0.1", "target_port": 80}}})
    write_config(path, cfg)
    text = path.read_text(encoding="utf-8")
    assert "# 顶部注释" in text and "# 控制端口注释" in text and "# 主机注释" in text and "# 服务端注释" in text
    assert "port = 17400" in text
    reloaded = load_toml_text(text)
    assert reloaded.daemon.port == 17400 and "t" in reloaded.tunnels
    # removing the tunnel removes the table
    del cfg.tunnels["t"]
    write_config(path, cfg)
    assert "[tunnels.t]" not in path.read_text(encoding="utf-8")


def test_relative_and_expanded_secret_paths(tmp_path):
    srv = ServerConfig(host="h", password_file=str(tmp_path / "pw.txt"), key_files=["~/k"])
    srv.validate()
    assert srv.password_file == str(tmp_path / "pw.txt")
    assert srv.key_files == ["~/k"]  # key paths expanded at use time
