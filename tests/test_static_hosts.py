"""Parsing of the static hosts file."""

import json

import pytest

from nginx_proxy_sync import static_hosts
from nginx_proxy_sync.models import ProxyTarget
from nginx_proxy_sync.static_hosts import load_static_hosts

NAS = {"host": "nas.example.com", "forward_host": "192.0.2.10", "port": 8080}


@pytest.fixture(autouse=True)
def _default_scheme(monkeypatch):
    monkeypatch.setattr(static_hosts, "DEFAULT_SCHEME", "http")


def write(tmp_path, content):
    path = tmp_path / "hosts.json"
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    return path


def test_valid_file_is_parsed_into_targets(tmp_path):
    cam = {
        "host": "Cam.Example.com",
        "forward_host": "192.0.2.20",
        "port": 443,
        "scheme": "https",
        "auth": "forward-auth",
        "hsts": True,
    }

    assert load_static_hosts(write(tmp_path, [NAS, cam])) == [
        ProxyTarget(host="nas.example.com", port="8080", forward_host="192.0.2.10"),
        ProxyTarget(
            host="cam.example.com",
            port="443",
            forward_host="192.0.2.20",
            scheme="https",
            auth="forward-auth",
            hsts=True,
        ),
    ]


def test_empty_array_means_no_hosts(tmp_path):
    assert load_static_hosts(write(tmp_path, [])) == []


def test_missing_file_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_static_hosts(tmp_path / "hosts.json")


@pytest.mark.parametrize("content", ["", "[{", '[{"host": "nas.example.com",]'])
def test_invalid_json_raises(tmp_path, content):
    with pytest.raises(json.JSONDecodeError):
        load_static_hosts(write(tmp_path, content))


def invalid(content, match, id):
    return pytest.param(content, match, id=id)


@pytest.mark.parametrize(
    ("content", "match"),
    [
        invalid(NAS, "expected a JSON array", "not-an-array"),
        invalid(["nas.example.com"], "expected an object", "entry-not-an-object"),
        invalid(
            [{"host": "a.example.com", "port": 80}], "missing forward_host", "missing"
        ),
        invalid([{**NAS, "forward_port": 8080}], "unknown forward_port", "unknown"),
        invalid([{**NAS, "port": 0}], "port", "port-zero"),
        invalid([{**NAS, "port": 65536}], "port", "port-too-high"),
        invalid([{**NAS, "port": "8080"}], "port", "port-as-string"),
        invalid([{**NAS, "port": 80.5}], "port", "port-not-whole"),
        invalid([{**NAS, "port": True}], "port", "port-boolean"),
        invalid([{**NAS, "scheme": "ftp"}], "scheme", "bad-scheme"),
        invalid([{**NAS, "host": ""}], "host", "empty-host"),
        invalid([{**NAS, "host": "nas example.com"}], "host", "host-with-space"),
        invalid([{**NAS, "forward_host": None}], "forward_host", "null-forward-host"),
        invalid([{**NAS, "auth": 1}], "auth", "auth-not-a-string"),
        invalid([{**NAS, "hsts": "yes"}], "hsts", "hsts-not-a-boolean"),
        invalid([{**NAS, "host": "nas/x.example.com"}], "host", "host-with-slash"),
        invalid(
            [{**NAS, "host": "-nas.example.com"}], "host", "label-starts-with-dash"
        ),
        invalid([{**NAS, "host": "nas..example.com"}], "host", "empty-label"),
        invalid([{**NAS, "host": "nas.example.com."}], "host", "trailing-dot"),
        invalid([NAS, NAS], "more than once", "duplicate-host"),
        invalid(
            [NAS, {**NAS, "host": "NAS.example.com"}],
            "more than once",
            "duplicate-case",
        ),
    ],
)
def test_invalid_entry_raises(tmp_path, content, match):
    with pytest.raises(ValueError, match=match):
        load_static_hosts(write(tmp_path, content))
