"""TrueNAS app discovery against a faked JSON-RPC websocket."""

import importlib
import json
import os
from unittest import mock

import pytest

from nginx_proxy_sync import config
from nginx_proxy_sync.discovery import TrueNASDiscovery
from nginx_proxy_sync.discovery import truenas as truenas_discovery
from nginx_proxy_sync.models import ProxyTarget


def app(name, state="RUNNING", host_ip="0.0.0.0"):
    ports = [
        {"protocol": "tcp", "host_ports": [{"host_ip": host_ip, "host_port": 30080}]}
    ]
    return {"name": name, "state": state, "active_workloads": {"used_ports": ports}}


class FakeSocket:
    """Answers each request with the next scripted reply, after an unrelated message."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.inbox = []
        self.methods = []
        self.closed = False

    def send(self, data):
        request = json.loads(data)
        self.methods.append(request["method"])
        self.inbox += [{"msg": "ping"}, {"id": request["id"], **self.replies.pop(0)}]

    def recv(self):
        return json.dumps(self.inbox.pop(0))

    def close(self):
        self.closed = True


@pytest.fixture
def connect(monkeypatch):
    """Point discovery at a fake TrueNAS that sends the given replies in order."""
    monkeypatch.setattr(truenas_discovery, "TRUENAS_URL", "https://nas.example.test")
    monkeypatch.setattr(truenas_discovery, "TRUENAS_API_KEY", "unused")
    monkeypatch.setattr(truenas_discovery, "TRUENAS_FORWARD_HOST", "")
    monkeypatch.setattr(truenas_discovery, "TRUENAS_VERIFY_TLS", False)
    monkeypatch.setattr(truenas_discovery, "TRUENAS_SKIP_APPS", {"glances"})
    monkeypatch.setattr(truenas_discovery, "NPM_DOMAIN", "example.test")
    monkeypatch.setattr(truenas_discovery, "DEFAULT_SCHEME", "http")
    monkeypatch.setattr(truenas_discovery, "TRUENAS_AUTH", {"sonarr": "gate"})
    urls = []

    def connect(*replies):
        sock = FakeSocket(replies)

        def create_connection(url, **kwargs):
            urls.append((url, kwargs["timeout"], kwargs["sslopt"]))
            return sock

        monkeypatch.setattr(truenas_discovery, "create_connection", create_connection)
        return sock, urls

    return connect


def test_running_apps_with_a_published_port_are_discovered(connect):
    apps = [
        app("sonarr"),
        app("glances"),
        app("stopped", state="STOPPED"),
        app("loopback", host_ip="127.0.0.1"),
    ]
    sock, urls = connect({"result": True}, {"result": apps})

    assert TrueNASDiscovery().discover() == [
        ProxyTarget(
            host="sonarr.example.test",
            port="30080",
            forward_host="nas.example.test",
            scheme="http",
            auth="gate",
        )
    ]
    assert urls == [("wss://nas.example.test/api/current", 15, {"cert_reqs": 0})]
    assert sock.methods == ["auth.login_with_api_key", "app.query"]
    assert sock.closed


def test_forward_host_and_tls_check_can_be_set(connect, monkeypatch):
    monkeypatch.setattr(truenas_discovery, "TRUENAS_FORWARD_HOST", "nas.home")
    monkeypatch.setattr(truenas_discovery, "TRUENAS_VERIFY_TLS", True)
    _, urls = connect({"result": True}, {"result": [app("sonarr")]})

    [target] = TrueNASDiscovery().discover()

    assert target.forward_host == "nas.home"
    assert urls == [("wss://nas.example.test/api/current", 15, {})]


@pytest.mark.parametrize(
    "replies",
    [
        [{"result": False}],
        [{"error": {"message": "invalid key"}}],
        [{"result": True}, {"error": {"message": "denied"}}],
        [{"result": True}, {"result": None}],
    ],
    ids=["login-rejected", "login-error", "query-error", "query-not-a-list"],
)
def test_a_failed_query_raises_instead_of_returning_no_apps(connect, replies):
    sock, _ = connect(*replies)

    with pytest.raises(RuntimeError):
        TrueNASDiscovery().discover()
    assert sock.closed


@pytest.mark.parametrize(
    "error",
    [
        {"code": -32001, "message": "denied", "data": {"args": ["secret-key"]}},
        "secret-key",
    ],
)
def test_a_failed_call_reports_only_the_error_message(connect, error):
    connect({"error": error})

    with pytest.raises(RuntimeError) as raised:
        TrueNASDiscovery().discover()
    assert "secret-key" not in str(raised.value)
    assert str(raised.value).startswith("TrueNAS auth.login_with_api_key failed: ")


def test_an_unreachable_truenas_raises(connect, monkeypatch):
    def refuse(url, **kwargs):
        raise ConnectionRefusedError(url)

    connect()
    monkeypatch.setattr(truenas_discovery, "create_connection", refuse)

    with pytest.raises(ConnectionRefusedError):
        TrueNASDiscovery().discover()


def test_auth_pairs_are_read_from_the_environment():
    pairs = {"NPM_TRUENAS_AUTH": " sonarr=gate-arr , glances=gate,"}
    with mock.patch.dict(os.environ, pairs):
        parsed = importlib.reload(config).TRUENAS_AUTH
    importlib.reload(config)

    assert parsed == {"sonarr": "gate-arr", "glances": "gate"}
