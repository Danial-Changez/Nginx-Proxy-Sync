"""Docker label resolution and event handling against a faked Docker client."""

from types import SimpleNamespace

import pytest

from nginx_proxy_sync.discovery import DockerDiscovery
from nginx_proxy_sync.discovery import docker as docker_discovery
from nginx_proxy_sync.models import ProxyTarget

ENABLED = {"npm.enable": "true"}
BRIDGE = {"bridge": {"IPAddress": "172.17.0.2"}}


@pytest.fixture(autouse=True)
def _config(monkeypatch):
    monkeypatch.setattr(docker_discovery, "NPM_DOMAIN", "example.test")
    monkeypatch.setattr(docker_discovery, "NPM_NETWORK", "")
    monkeypatch.setattr(docker_discovery, "DEFAULT_SCHEME", "http")


def container(name, labels=ENABLED, ports=("80/tcp",), networks=BRIDGE):
    return SimpleNamespace(
        name=name,
        labels=labels,
        attrs={
            "Config": {"ExposedPorts": {port: {} for port in ports}},
            "NetworkSettings": {"Networks": networks},
        },
    )


def event(action, name, labels=ENABLED):
    return {
        "Type": "container",
        "Action": action,
        "Actor": {"ID": f"{name}-id", "Attributes": {"name": name, **labels}},
    }


def discovery(containers=(), events=()):
    """DockerDiscovery over a fake client with fixed containers and events."""
    client = SimpleNamespace(
        containers=SimpleNamespace(list=lambda: list(containers)),
        events=lambda decode: iter(events),
    )
    return DockerDiscovery(client)


def changes(disc):
    """Run watch_events to the end of the fake stream; return how often it fired."""
    calls = []
    disc.watch_events(on_change=lambda: calls.append(None))
    return len(calls)


def test_discover_returns_only_enabled_containers_with_defaults():
    disc = discovery([container("whoami"), container("db", labels={})])

    assert disc.discover() == [
        ProxyTarget(
            host="whoami.example.test",
            port="80",
            forward_host="172.17.0.2",
            scheme="http",
        )
    ]


def test_labels_override_defaults():
    labels = {
        **ENABLED,
        "npm.host": "Custom.Example.org",
        "npm.port": "9000",
        "npm.scheme": "https",
        "npm.forward_host": "10.0.0.5",
        "npm.auth": "gate",
    }

    assert discovery([container("whoami", labels)]).discover() == [
        ProxyTarget(
            host="custom.example.org",
            port="9000",
            forward_host="10.0.0.5",
            scheme="https",
            auth="gate",
        )
    ]


def test_forwards_by_container_name_on_the_shared_network(monkeypatch):
    monkeypatch.setattr(docker_discovery, "NPM_NETWORK", "proxy-net")
    networks = {"proxy-net": {"IPAddress": "172.18.0.3"}}

    [target] = discovery([container("whoami", networks=networks)]).discover()

    assert target.forward_host == "whoami"


@pytest.mark.parametrize(
    ("ports", "expected"),
    [
        (("443/tcp",), "443"),
        (("22/tcp", "443/tcp", "9000/tcp", "8080/tcp"), "8080"),
        (("22/tcp", "443/tcp"), "22"),
    ],
)
def test_port_is_detected_from_exposed_ports(ports, expected):
    [target] = discovery([container("whoami", ports=ports)]).discover()

    assert target.port == expected


def test_container_without_a_port_is_skipped():
    assert discovery([container("whoami", ports=())]).discover() == []


@pytest.mark.parametrize("host", ["bad/host.example.org", "two words.example.org"])
def test_container_with_an_invalid_host_name_is_skipped(caplog, host):
    disc = discovery([container("whoami", labels={**ENABLED, "npm.host": host})])

    assert disc.discover() == []
    assert "not a valid host name" in caplog.text


def test_start_stop_and_die_events_signal_a_change():
    disc = discovery(
        events=[event("start", "whoami"), event("stop", "whoami"), event("die", "api")]
    )

    assert changes(disc) == 3


def test_unrelated_events_and_unlabelled_containers_are_ignored():
    disc = discovery(
        events=[
            event("create", "whoami"),
            event("destroy", "whoami"),
            event("start", "db", labels={}),
            event("die", "db", labels={}),
        ],
    )

    assert changes(disc) == 0
