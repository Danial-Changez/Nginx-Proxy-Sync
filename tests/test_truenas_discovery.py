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

DOCKER_UP = {"result": {"status": "RUNNING", "description": "running"}}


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
    monkeypatch.setattr(truenas_discovery, "TRUENAS_SETTLE_SECONDS", 0)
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
    sock, urls = connect({"result": True}, DOCKER_UP, {"result": apps})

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
    assert sock.methods == ["auth.login_with_api_key", "docker.status", "app.query"]
    assert sock.closed


def docker(status):
    return {"result": {"status": status, "description": status}}


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(truenas_discovery.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(truenas_discovery, "TRUENAS_SETTLE_SECONDS", 300)
    return now


def settled(clock):
    discovery = TrueNASDiscovery()
    clock[0] += 300
    return discovery


def discover_at(discovery, connect, docker_reply, apps):
    connect({"result": True}, docker_reply, {"result": apps})
    return discovery.discover()


def test_a_booting_truenas_holds_deletes_until_it_settles(connect, clock):
    discovery = TrueNASDiscovery()
    booting = [
        (docker("INITIALIZING"), []),
        (DOCKER_UP, [app("sonarr", state="DEPLOYING"), app("radarr", state="STOPPED")]),
        (DOCKER_UP, [app("sonarr"), app("radarr", state="STOPPED")]),
    ]
    for docker_reply, apps in booting:
        with pytest.raises(RuntimeError, match="nothing is deleted this cycle"):
            discover_at(discovery, connect, docker_reply, apps)
        clock[0] += 60

    clock[0] += 300
    settled = discover_at(discovery, connect, DOCKER_UP, [app("sonarr"), app("radarr")])
    assert [t.host for t in settled] == ["sonarr.example.test", "radarr.example.test"]


def test_an_app_that_never_settles_stops_holding_after_four_windows(connect, clock):
    discovery = TrueNASDiscovery()
    stuck = [app("sonarr"), app("broken", state="DEPLOYING")]
    with pytest.raises(RuntimeError):
        discover_at(discovery, connect, DOCKER_UP, stuck)

    clock[0] += 4 * 300 - 1
    with pytest.raises(RuntimeError):
        discover_at(discovery, connect, DOCKER_UP, stuck)

    clock[0] += 1
    [target] = discover_at(discovery, connect, DOCKER_UP, stuck)
    assert target.host == "sonarr.example.test"


def test_a_skipped_app_that_is_deploying_does_not_hold(connect, clock):
    apps = [app("sonarr"), app("glances", state="DEPLOYING")]

    [target] = discover_at(settled(clock), connect, DOCKER_UP, apps)
    assert target.host == "sonarr.example.test"


def test_a_settled_truenas_with_a_stopped_app_drops_only_that_app(connect, clock):
    apps = [app("sonarr"), app("radarr", state="STOPPED"), app("x", state="CRASHED")]

    [target] = discover_at(settled(clock), connect, DOCKER_UP, apps)
    assert target.host == "sonarr.example.test"


def test_a_fresh_start_holds_deletes_for_one_window(connect, clock):
    discovery = TrueNASDiscovery()
    with pytest.raises(RuntimeError, match="settling"):
        discover_at(discovery, connect, DOCKER_UP, [])

    clock[0] += 300
    assert discover_at(discovery, connect, DOCKER_UP, []) == []


def test_a_stopping_app_holds_deletes_while_truenas_shuts_down(connect, clock):
    discovery = settled(clock)
    stopping = [app("sonarr", state="STOPPING"), app("radarr", state="STOPPED")]
    with pytest.raises(RuntimeError, match="sonarr"):
        discover_at(discovery, connect, DOCKER_UP, stopping)


def test_docker_down_holds_past_the_cap(connect, clock):
    discovery = settled(clock)
    for _ in range(30):
        with pytest.raises(RuntimeError, match="FAILED"):
            discover_at(discovery, connect, docker("FAILED"), [])
        clock[0] += 60


def test_a_long_unreachable_truenas_holds_deletes_after_it_returns(
    connect, clock, monkeypatch
):
    discovery = TrueNASDiscovery()
    connect()

    def refuse(url, **kwargs):
        raise ConnectionRefusedError(url)

    monkeypatch.setattr(truenas_discovery, "create_connection", refuse)
    for _ in range(30):
        clock[0] += 60
        with pytest.raises(ConnectionRefusedError):
            discovery.discover()

    stopped = [app("sonarr", state="STOPPED")]
    for _ in range(4):
        clock[0] += 60
        with pytest.raises(RuntimeError, match="settling"):
            discover_at(discovery, connect, DOCKER_UP, stopped)

    clock[0] += 60
    assert discover_at(discovery, connect, DOCKER_UP, stopped) == []


def test_forward_host_and_tls_check_can_be_set(connect, monkeypatch):
    monkeypatch.setattr(truenas_discovery, "TRUENAS_FORWARD_HOST", "nas.home")
    monkeypatch.setattr(truenas_discovery, "TRUENAS_VERIFY_TLS", True)
    _, urls = connect({"result": True}, DOCKER_UP, {"result": [app("sonarr")]})

    [target] = TrueNASDiscovery().discover()

    assert target.forward_host == "nas.home"
    assert urls == [("wss://nas.example.test/api/current", 15, {})]


@pytest.mark.parametrize(
    "replies",
    [
        [{"result": False}],
        [{"error": {"message": "invalid key"}}],
        [{"result": True}, {"error": {"message": "denied"}}],
        [{"result": True}, DOCKER_UP, {"error": {"message": "denied"}}],
        [{"result": True}, {"result": None}, {"result": []}],
        [{"result": True}, DOCKER_UP, {"result": None}],
    ],
    ids=[
        "login-rejected",
        "login-error",
        "status-error",
        "query-error",
        "status-not-a-dict",
        "query-not-a-list",
    ],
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
