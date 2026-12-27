"""Unit tests for pure mutations, port specs and backoff."""

from __future__ import annotations

import copy
import random

import pytest

from sshtm.backoff import Backoff
from sshtm.config import Config, ServerConfig, TunnelConfig
from sshtm.errors import ConflictError, NotFoundError, ValidationError
from sshtm.mutations import (
    add_server,
    add_tunnel,
    add_tunnels,
    build_port_tunnels,
    parse_port_spec,
    remove_server,
    remove_tunnels,
    resolve_removal_ids,
    update_server,
    update_tunnel,
)


def base_config() -> Config:
    cfg = Config(servers={"vps": ServerConfig(host="203.0.113.1")}, tunnels={})
    cfg.validate()
    return cfg


def test_add_and_update_tunnel():
    cfg = base_config()
    tid, t = add_tunnel(cfg, "web", {"server": "vps", "type": "remote", "listen_port": 8080, "target_host": "127.0.0.1", "target_port": 8000})
    assert tid == "web" and t.listen_host == ""
    old, new = update_tunnel(cfg, "web", {"listen_port": 8081, "enabled": False})
    assert old.listen_port == 8080 and new.listen_port == 8081 and new.enabled is False
    with pytest.raises(NotFoundError):
        update_tunnel(cfg, "nope", {"enabled": True})
    with pytest.raises(ValidationError):
        update_tunnel(cfg, "web", {"bogus": 1})


def test_add_tunnel_validation_errors():
    cfg = base_config()
    with pytest.raises(ValidationError):
        add_tunnel(cfg, "x", {"server": "missing", "type": "remote", "listen_port": 1, "target_host": "h", "target_port": 1})
    add_tunnel(cfg, "x", {"server": "vps", "type": "remote", "listen_port": 1, "target_host": "h", "target_port": 1})
    with pytest.raises(ConflictError):
        add_tunnel(cfg, "x", {"server": "vps", "type": "remote", "listen_port": 2, "target_host": "h", "target_port": 1})
    # default id from server + port
    tid, _ = add_tunnel(cfg, None, {"server": "vps", "type": "remote", "listen_port": 9000, "target_host": "h", "target_port": 1})
    assert tid == "vps-9000"
    with pytest.raises(ConflictError):
        add_tunnel(cfg, None, {"server": "vps", "type": "remote", "listen_port": 9000, "target_host": "h", "target_port": 1})


def test_batch_add_is_atomic_on_failure():
    cfg = base_config()
    add_tunnel(cfg, "dup", {"server": "vps", "type": "remote", "listen_port": 1, "target_host": "h", "target_port": 1})
    candidate = copy.deepcopy(cfg)
    items = [("ok-1", {"server": "vps", "type": "remote", "listen_port": 2, "target_host": "h", "target_port": 1}), ("dup", {"server": "vps", "type": "remote", "listen_port": 3, "target_host": "h", "target_port": 1})]
    with pytest.raises(ConflictError):
        add_tunnels(candidate, items)
    assert "ok-1" in candidate.tunnels  # candidate partially mutated
    assert "ok-1" not in cfg.tunnels  # original untouched → caller discards candidate


def test_update_type_to_dynamic_drops_targets():
    cfg = base_config()
    add_tunnel(cfg, "t", {"server": "vps", "type": "remote", "listen_port": 1080, "target_host": "h", "target_port": 1})
    _old, new = update_tunnel(cfg, "t", {"type": "dynamic"})
    assert new.target_host is None and new.target_port is None and new.listen_host == "127.0.0.1"


def test_remove_server_requires_force_when_referenced():
    cfg = base_config()
    add_tunnel(cfg, "a", {"server": "vps", "type": "dynamic", "listen_port": 1080})
    add_tunnel(cfg, "b", {"server": "vps", "type": "dynamic", "listen_port": 1081})
    with pytest.raises(ConflictError) as ei:
        remove_server(cfg, "vps")
    assert ei.value.details["tunnels"] == ["a", "b"]
    removed = remove_server(cfg, "vps", force=True)
    assert removed == ["a", "b"] and not cfg.tunnels and "vps" not in cfg.servers
    with pytest.raises(NotFoundError):
        remove_server(cfg, "vps")


def test_resolve_removal_ids():
    cfg = base_config()
    add_tunnel(cfg, "a", {"server": "vps", "type": "dynamic", "listen_port": 1080})
    add_tunnel(cfg, "b", {"server": "vps", "type": "dynamic", "listen_port": 1081})
    cfg.servers["other"] = ServerConfig(host="h2")
    add_tunnel(cfg, "c", {"server": "other", "type": "dynamic", "listen_port": 1082})
    assert resolve_removal_ids(cfg, ["a", "b", "a"]) == ["a", "b"]
    assert resolve_removal_ids(cfg, all_=True) == ["a", "b", "c"]
    assert resolve_removal_ids(cfg, server="vps", all_=True) == ["a", "b"]
    with pytest.raises(NotFoundError):
        resolve_removal_ids(cfg, ["a", "zzz"])
    with pytest.raises(ValidationError):
        resolve_removal_ids(cfg, [])
    with pytest.raises(NotFoundError):
        resolve_removal_ids(cfg, server="ghost", all_=True)
    assert remove_tunnels(cfg, server="vps", all_=True) == ["a", "b"]
    assert list(cfg.tunnels) == ["c"]


def test_update_server_changes_fields_and_validates():
    cfg = base_config()
    old, new = update_server(cfg, "vps", {"port": 2222, "host_key_policy": "accept-new", "key_files": ["~/.ssh/k"]})
    assert old.port is None and old.effective_port == 22 and new.port == 2222 and new.host_key_policy == "accept-new"
    with pytest.raises(ValidationError):
        update_server(cfg, "vps", {"bogus": 1})
    with pytest.raises(NotFoundError):
        update_server(cfg, "nope", {"port": 1})
    with pytest.raises(Exception):
        update_server(cfg, "vps", {"host_key_policy": "nope"})


@pytest.mark.parametrize(
    "spec, expected",
    [
        ("8000", [8000]),
        ("8001,8002", [8001, 8002]),
        ("8001-8003", [8001, 8002, 8003]),
        ("8001-8003,8002,9000", [8001, 8002, 8003, 9000]),
        ("8001-8003,8002", [8001, 8002, 8003]),
        (" 80 , 81 ", [80, 81]),
        ("1-1", [1]),
        ("65535", [65535]),
    ],
)
def test_parse_port_spec_valid(spec, expected):
    assert parse_port_spec(spec) == expected


def test_parse_port_spec_target_mode_keeps_duplicates():
    assert parse_port_spec("8000,8000,9000", dedupe=False) == [8000, 8000, 9000]
    assert parse_port_spec("80-82,80", dedupe=False) == [80, 81, 82, 80]


@pytest.mark.parametrize("spec", ["", "abc", "0", "65536", "8003-8001", "80-", "-80", "80-90-100", "80,,81", "80;81", "1-70000"])
def test_parse_port_spec_invalid(spec):
    with pytest.raises(ValidationError):
        parse_port_spec(spec)


def test_build_port_tunnels_defaults_and_mapping():
    items = build_port_tunnels(server="vps", type_="remote", listen_host="0.0.0.0", target_host=None, ports=[8001, 8002], target_ports=None, name_prefix=None)
    assert [tid for tid, _ in items] == ["vps-8001", "vps-8002"]
    assert items[0][1]["target_host"] == "127.0.0.1" and items[0][1]["target_port"] == 8001
    assert items[0][1]["listen_host"] == "0.0.0.0"
    items = build_port_tunnels(server="vps", type_="local", listen_host=None, target_host="10.0.0.1", ports=[9001, 9002], target_ports=[80, 443], name_prefix="x", enabled=False)
    assert items[0][0] == "x-9001" and items[0][1]["listen_host"] == "127.0.0.1" and items[0][1]["target_port"] == 80 and items[1][1]["target_port"] == 443 and items[0][1]["enabled"] is False
    socks = build_port_tunnels(server="vps", type_="dynamic", listen_host=None, target_host=None, ports=[1080], target_ports=None, name_prefix="socks")
    assert socks[0][0] == "socks-1080" and socks[0][1]["listen_host"] == "127.0.0.1" and "target_host" not in socks[0][1]
    with pytest.raises(ValidationError):
        build_port_tunnels(server="vps", type_="remote", listen_host=None, target_host=None, ports=[1, 2], target_ports=[1], name_prefix=None)
    with pytest.raises(ValidationError):
        build_port_tunnels(server="vps", type_="dynamic", listen_host=None, target_host="h", ports=[1], target_ports=None, name_prefix=None)


def test_backoff_grows_caps_and_resets():
    b = Backoff(base=1.0, maximum=10.0, factor=2.0, jitter=0.0, rng=random.Random(1))
    assert [b.next_delay() for _ in range(6)] == [1.0, 2.0, 4.0, 8.0, 10.0, 10.0]
    assert b.failures == 6
    b.reset()
    assert b.next_delay() == 1.0


def test_backoff_jitter_bounds():
    rng = random.Random(42)
    b = Backoff(base=2.0, maximum=100.0, factor=2.0, jitter=0.2, rng=rng)
    for expected_raw in [2.0, 4.0, 8.0, 16.0]:
        d = b.next_delay()
        assert expected_raw * 0.8 <= d <= expected_raw * 1.2, (d, expected_raw)
