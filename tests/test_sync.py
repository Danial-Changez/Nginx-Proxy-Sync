"""Reconcile decisions of SyncEngine against a faked NPM client."""

import json
import logging
from dataclasses import replace
from types import SimpleNamespace

import pytest
import requests

from nginx_proxy_sync import sync
from nginx_proxy_sync.clients import NPMClient
from nginx_proxy_sync.config import MANAGED_MARKER
from nginx_proxy_sync.discovery import (
    DiscoverySource,
    DockerDiscovery,
    TrueNASDiscovery,
)
from nginx_proxy_sync.discovery import docker as docker_discovery
from nginx_proxy_sync.discovery import truenas as truenas_discovery
from nginx_proxy_sync.models import ProxyTarget
from nginx_proxy_sync.sync import SyncEngine

APP = ProxyTarget(host="app.example.test", port="8080", forward_host="10.0.0.5")
OTHER = ProxyTarget(host="other.example.test", port="3000", forward_host="10.0.0.6")
SNIPPET = "proxy_set_header X-Example on;\n"
WITH_SNIPPET = f"{MANAGED_MARKER}\n{SNIPPET.rstrip()}"


class FakeNPM(NPMClient):
    """NPMClient with its HTTP calls replaced by an in-memory host list.

    Hosts are stored exactly as the real client would send them, so the
    managed marker is exercised end to end.
    """

    def __init__(self, hosts=()):
        super().__init__()
        self.hosts = list(hosts)
        self.writes = []

    def list_hosts(self):
        return list(self.hosts)

    def create_host(
        self,
        domain,
        forward_host,
        forward_port,
        scheme="http",
        advanced=MANAGED_MARKER,
        hsts=False,
    ):
        payload = self._base_payload(
            domain, forward_host, forward_port, scheme, advanced, hsts
        )
        self.hosts.append({"id": 100 + len(self.hosts), "enabled": True, **payload})
        self.writes.append(("create", domain, forward_host, forward_port, scheme))

    def update_host(
        self,
        host_id,
        domain,
        forward_host,
        forward_port,
        scheme="http",
        advanced=MANAGED_MARKER,
        hsts=False,
    ):
        payload = self._base_payload(
            domain, forward_host, forward_port, scheme, advanced, hsts
        )
        self.hosts = [
            {**host, **payload} if host["id"] == host_id else host
            for host in self.hosts
        ]
        self.writes.append(
            ("update", host_id, domain, forward_host, forward_port, scheme)
        )

    def set_enabled(self, host_id, domain, enabled):
        self.hosts = [
            {**host, "enabled": enabled} if host["id"] == host_id else host
            for host in self.hosts
        ]
        self.writes.append(("enable" if enabled else "disable", host_id, domain))

    def delete_host(self, host_id, domain):
        self.hosts = [host for host in self.hosts if host["id"] != host_id]
        self.writes.append(("delete", host_id, domain))


class RecordingPihole:
    def __init__(self):
        self.synced = None

    def sync_domains(self, domains):
        self.synced = set(domains)


class StaticSource(DiscoverySource):
    def __init__(self, *targets):
        self.targets = targets

    def discover(self):
        return list(self.targets)


class FailingSource(DiscoverySource):
    def discover(self):
        raise RuntimeError("API down")


def npm_host(host_id, domain, advanced_config=MANAGED_MARKER, **overrides):
    """A proxy host as the NPM API returns it (note the integer port)."""
    return {
        "id": host_id,
        "domain_names": [domain],
        "forward_host": "10.0.0.5",
        "forward_port": 8080,
        "forward_scheme": "http",
        "advanced_config": advanced_config,
        "enabled": True,
        **overrides,
    }


def engine(npm, *targets, pihole=None):
    return SyncEngine(npm, [StaticSource(*targets)], pihole=pihole)


def advanced_config(npm, domain):
    [host] = [host for host in npm.hosts if domain in host["domain_names"]]
    return host["advanced_config"]


@pytest.fixture
def auth_dir(tmp_path, monkeypatch):
    """An auth folder holding gate.conf, with another gate.conf just outside it."""
    (tmp_path / "auth").mkdir()
    (tmp_path / "auth" / "gate.conf").write_text(SNIPPET)
    (tmp_path / "gate.conf").write_text(SNIPPET)
    monkeypatch.setattr(sync, "AUTH_DIR", str(tmp_path / "auth"))
    return tmp_path / "auth"


def test_desired_state_merges_sources_and_last_source_wins():
    moved = replace(APP, forward_host="10.0.0.9")
    sources = [StaticSource(APP, OTHER), StaticSource(moved)]

    desired = SyncEngine(FakeNPM(), sources).build_desired_state()

    assert desired == ({APP.host: moved, OTHER.host: OTHER}, True)


def test_created_host_is_managed_on_later_syncs():
    npm = FakeNPM()
    source = StaticSource(APP)
    eng = SyncEngine(npm, [source])

    eng.sync()
    eng.sync()
    source.targets = (replace(APP, forward_host="10.0.0.9"),)
    eng.sync()

    assert npm.writes == [
        ("create", "app.example.test", "10.0.0.5", "8080", "http"),
        ("update", 100, "app.example.test", "10.0.0.9", "8080", "http"),
    ]


@pytest.mark.parametrize(
    "drift",
    [{"forward_host": "10.0.0.9"}, {"forward_port": 9090}, {"forward_scheme": "https"}],
)
def test_sync_updates_managed_host_that_drifted(drift):
    npm = FakeNPM([npm_host(7, APP.host, **drift)])
    eng = engine(npm, APP)

    eng.sync()
    eng.sync()

    assert npm.writes == [("update", 7, "app.example.test", "10.0.0.5", "8080", "http")]


@pytest.mark.parametrize("advanced_config", [None, "", "client_max_body_size 1g;"])
def test_sync_never_updates_host_without_marker(advanced_config):
    npm = FakeNPM([npm_host(7, APP.host, advanced_config, forward_host="10.0.0.9")])

    engine(npm, APP).sync()

    assert npm.writes == []


def test_orphans_are_kept_unless_deletion_is_enabled(monkeypatch):
    monkeypatch.setattr(sync, "DELETE_ORPHANS", False)
    npm = FakeNPM([npm_host(1, "gone.example.test")])

    engine(npm).sync()

    assert npm.writes == []


def test_only_managed_orphans_are_deleted(monkeypatch):
    monkeypatch.setattr(sync, "DELETE_ORPHANS", True)
    npm = FakeNPM(
        [
            npm_host(1, "gone.example.test"),
            npm_host(2, "manual.example.test", advanced_config=""),
            npm_host(3, APP.host),
        ]
    )

    engine(npm, APP).sync()

    assert npm.writes == [("delete", 1, "gone.example.test")]


def test_failed_source_blocks_orphan_deletion(monkeypatch):
    monkeypatch.setattr(sync, "DELETE_ORPHANS", True)
    npm = FakeNPM([npm_host(1, "gone.example.test")])

    SyncEngine(npm, [StaticSource(), FailingSource()]).sync()

    assert npm.writes == []


def test_failed_source_still_allows_creates(monkeypatch):
    monkeypatch.setattr(sync, "DELETE_ORPHANS", True)
    npm = FakeNPM([npm_host(1, "gone.example.test")])

    SyncEngine(npm, [StaticSource(APP), FailingSource()]).sync()

    assert npm.writes == [("create", "app.example.test", "10.0.0.5", "8080", "http")]


def test_sync_continues_after_a_failed_write(monkeypatch):
    npm = FakeNPM()
    create_host = npm.create_host

    def fail_for_app(domain, *args):
        if domain == APP.host:
            raise requests.HTTPError("500 Server Error")
        create_host(domain, *args)

    monkeypatch.setattr(npm, "create_host", fail_for_app)

    engine(npm, APP, OTHER).sync()

    assert npm.writes == [("create", "other.example.test", "10.0.0.6", "3000", "http")]


def test_sync_sends_managed_and_manual_domains_to_pihole():
    npm = FakeNPM([npm_host(2, "manual.example.test", advanced_config="")])
    pihole = RecordingPihole()

    engine(npm, APP, pihole=pihole).sync()

    assert pihole.synced == {"app.example.test", "manual.example.test"}


def test_new_host_gets_the_marker_and_its_snippet(auth_dir):
    npm = FakeNPM()

    engine(npm, replace(APP, auth="gate")).sync()

    assert advanced_config(npm, APP.host) == WITH_SNIPPET


def test_adding_a_snippet_later_updates_the_host(auth_dir):
    npm = FakeNPM([npm_host(7, APP.host)])

    engine(npm, replace(APP, auth="gate")).sync()

    assert advanced_config(npm, APP.host) == WITH_SNIPPET


def test_removing_the_snippet_strips_it(auth_dir):
    npm = FakeNPM([npm_host(7, APP.host, f"{WITH_SNIPPET}\n")])

    engine(npm, APP).sync()

    assert advanced_config(npm, APP.host) == MANAGED_MARKER


def test_unchanged_snippet_is_left_alone(auth_dir):
    npm = FakeNPM([npm_host(7, APP.host, f"{WITH_SNIPPET}\n")])

    engine(npm, replace(APP, auth="gate")).sync()

    assert npm.writes == []


@pytest.mark.parametrize("blank", ["", "\n  \n"])
def test_empty_snippet_is_an_error_and_never_ungates_the_host(auth_dir, caplog, blank):
    (auth_dir / "gate.conf").write_text(blank)
    npm = FakeNPM([npm_host(7, APP.host, f"{WITH_SNIPPET}\n")])

    engine(npm, replace(APP, auth="gate")).sync()

    assert advanced_config(npm, APP.host) != MANAGED_MARKER
    assert any(
        r.levelno == logging.ERROR and "snippet is empty" in r.getMessage()
        for r in caplog.records
    )


@pytest.mark.parametrize("auth", ["missing", "empty", "../gate", "Gate"])
def test_unusable_snippet_disables_the_host_until_it_is_fixed(
    auth_dir, monkeypatch, caplog, auth
):
    monkeypatch.setattr(sync, "DELETE_ORPHANS", True)
    (auth_dir / "empty.conf").write_text("\n")
    npm = FakeNPM([npm_host(7, OTHER.host)])
    source = StaticSource(replace(APP, auth=auth), replace(OTHER, auth=auth))
    eng = SyncEngine(npm, [source])

    eng.sync()
    eng.sync()

    assert npm.writes == [
        ("update", 7, "other.example.test", "10.0.0.6", "3000", "http"),
        ("disable", 7, "other.example.test"),
    ]
    assert advanced_config(npm, OTHER.host) == sync.LOCKED_CONFIG
    assert any(
        r.levelno == logging.ERROR
        and "other.example.test" in r.getMessage()
        and repr(auth) in r.getMessage()
        for r in caplog.records
    )

    npm.writes.clear()
    source.targets = (replace(APP, auth="gate"), replace(OTHER, auth="gate"))
    eng.sync()

    assert npm.writes == [
        ("create", "app.example.test", "10.0.0.5", "8080", "http"),
        ("enable", 7, "other.example.test"),
        ("update", 7, "other.example.test", "10.0.0.6", "3000", "http"),
    ]
    assert advanced_config(npm, OTHER.host) == WITH_SNIPPET


def test_a_failed_enable_keeps_the_lock_and_is_retried(auth_dir, monkeypatch):
    npm = FakeNPM([npm_host(7, APP.host, sync.LOCKED_CONFIG, enabled=False)])
    set_enabled = npm.set_enabled
    failures = [requests.HTTPError("502 Bad Gateway")]

    def fail_once(*args):
        if failures:
            raise failures.pop()
        set_enabled(*args)

    monkeypatch.setattr(npm, "set_enabled", fail_once)
    eng = engine(npm, replace(APP, auth="gate"))

    eng.sync()

    assert npm.writes == []
    assert advanced_config(npm, APP.host) == sync.LOCKED_CONFIG

    eng.sync()

    assert npm.writes == [
        ("enable", 7, "app.example.test"),
        ("update", 7, "app.example.test", "10.0.0.5", "8080", "http"),
    ]
    assert advanced_config(npm, APP.host) == WITH_SNIPPET
    assert npm.hosts[0]["enabled"] is True


@pytest.mark.parametrize("error", [requests.ConnectionError, requests.Timeout])
def test_a_network_error_on_one_host_does_not_stop_the_sync(
    auth_dir, monkeypatch, error
):
    monkeypatch.setattr(sync, "DELETE_ORPHANS", True)
    npm = FakeNPM(
        [
            npm_host(7, APP.host),
            npm_host(8, OTHER.host),
            npm_host(9, "gone.example.test"),
            npm_host(10, "stale.example.test"),
        ]
    )
    update_host, delete_host = npm.update_host, npm.delete_host

    def fail_for_app(host_id, *args):
        if host_id == 7:
            raise error("connection reset")
        update_host(host_id, *args)

    def fail_for_gone(host_id, domain):
        if host_id == 9:
            raise error("connection reset")
        delete_host(host_id, domain)

    monkeypatch.setattr(npm, "update_host", fail_for_app)
    monkeypatch.setattr(npm, "delete_host", fail_for_gone)
    pihole = RecordingPihole()

    engine(
        npm, replace(APP, auth="missing"), replace(OTHER, auth="missing"), pihole=pihole
    ).sync()

    assert npm.writes == [
        ("disable", 7, "app.example.test"),
        ("update", 8, "other.example.test", "10.0.0.6", "3000", "http"),
        ("disable", 8, "other.example.test"),
        ("delete", 10, "stale.example.test"),
    ]
    assert pihole.synced is not None


def test_a_host_disabled_by_hand_stays_disabled():
    npm = FakeNPM([npm_host(7, APP.host, enabled=False)])

    engine(npm, APP).sync()

    assert npm.writes == []


def hosts_file(tmp_path, monkeypatch, content):
    """Point HOSTS_FILE at a file holding `content` (a str is written as is)."""
    path = tmp_path / "hosts.json"
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    monkeypatch.setattr(sync, "HOSTS_FILE", str(path))


def test_static_host_overrides_discovered_and_warns_once_per_sync(
    tmp_path, monkeypatch, caplog
):
    entry = {"host": APP.host, "forward_host": "192.0.2.10", "port": 8080}
    hosts_file(tmp_path, monkeypatch, [entry])
    npm = FakeNPM()
    eng = SyncEngine(npm, [StaticSource(APP), StaticSource(APP, OTHER)])

    eng.sync()
    eng.sync()

    assert npm.writes == [
        ("create", "app.example.test", "192.0.2.10", "8080", "http"),
        ("create", "other.example.test", "10.0.0.6", "3000", "http"),
    ]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert [r.getMessage() for r in warnings] == [
        "Static host app.example.test overrides a discovered target"
    ] * 2


def test_static_host_without_auth_warns_that_it_drops_the_gate(
    tmp_path, monkeypatch, caplog
):
    entry = {"host": APP.host, "forward_host": "192.0.2.10", "port": 8080}
    hosts_file(tmp_path, monkeypatch, [entry])

    SyncEngine(FakeNPM(), [StaticSource(replace(APP, auth="gate"))]).sync()

    [warning] = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert warning.getMessage() == (
        "Static host app.example.test overrides a discovered target and drops "
        "its auth snippet 'gate'"
    )


@pytest.mark.parametrize(
    "content",
    [None, "[{", [{"host": APP.host, "forward_host": "192.0.2.10", "port": 0}]],
    ids=["missing", "invalid-json", "invalid-entry"],
)
def test_unusable_hosts_file_changes_nothing(tmp_path, monkeypatch, caplog, content):
    monkeypatch.setattr(sync, "DELETE_ORPHANS", True)
    if content is None:
        monkeypatch.setattr(sync, "HOSTS_FILE", str(tmp_path / "missing.json"))
    else:
        hosts_file(tmp_path, monkeypatch, content)
    npm = FakeNPM(
        [npm_host(1, "gone.example.test"), npm_host(2, APP.host, forward_host="x")]
    )
    pihole = RecordingPihole()

    engine(npm, APP, pihole=pihole).sync()

    assert npm.writes == []
    assert pihole.synced is None
    assert any(
        r.levelno == logging.ERROR and "Skipping sync" in r.getMessage()
        for r in caplog.records
    )


def refuse(*args, **kwargs):
    raise ConnectionError("unreachable")


def unreachable_docker(monkeypatch):
    return DockerDiscovery(SimpleNamespace(containers=SimpleNamespace(list=refuse)))


def unreachable_truenas(monkeypatch):
    monkeypatch.setattr(truenas_discovery, "TRUENAS_URL", "https://nas.example.test")
    monkeypatch.setattr(truenas_discovery, "TRUENAS_API_KEY", "unused")
    monkeypatch.setattr(truenas_discovery, "create_connection", refuse)
    return TrueNASDiscovery()


@pytest.mark.parametrize(
    "make_source", [unreachable_docker, unreachable_truenas], ids=["docker", "truenas"]
)
def test_unreachable_discovery_never_deletes(monkeypatch, make_source):
    monkeypatch.setattr(sync, "DELETE_ORPHANS", True)
    npm = FakeNPM([npm_host(1, "gone.example.test")])

    SyncEngine(npm, [make_source(monkeypatch)]).sync()

    assert npm.writes == []


@pytest.mark.parametrize(
    ("label", "stored"),
    [
        ("NAS.example.test", "nas.example.test"),
        ("nas.example.test", "NAS.example.test"),
    ],
)
def test_host_names_match_whatever_their_case(monkeypatch, label, stored):
    monkeypatch.setattr(sync, "DELETE_ORPHANS", True)
    labels = {
        "npm.enable": "true",
        "npm.host": label,
        "npm.port": "8080",
        "npm.forward_host": "10.0.0.5",
    }
    nas = SimpleNamespace(name="nas", labels=labels, attrs={})
    client = SimpleNamespace(containers=SimpleNamespace(list=lambda: [nas]))
    npm = FakeNPM([npm_host(7, stored)])

    SyncEngine(npm, [DockerDiscovery(client)]).sync()

    assert npm.writes == []


INVALID_NAMES = ["*.example.test", "bücher.example.test", "app-.example.test"]


def test_an_invalid_discovered_name_blocks_deletion(monkeypatch, caplog):
    monkeypatch.setattr(sync, "DELETE_ORPHANS", True)
    npm = FakeNPM([npm_host(i, name) for i, name in enumerate(INVALID_NAMES, 1)])
    invalid = [replace(APP, host=name) for name in INVALID_NAMES]

    engine(npm, APP, *invalid).sync()

    assert npm.writes == [("create", "app.example.test", "10.0.0.5", "8080", "http")]
    for name in INVALID_NAMES:
        assert repr(name) in caplog.text


def truenas_with_apps(monkeypatch, *names):
    """Point TrueNAS discovery at a fake that reports the given running apps."""
    ports = [
        {"protocol": "tcp", "host_ports": [{"host_ip": "0.0.0.0", "host_port": 1}]}
    ]
    apps = [
        {"name": name, "state": "RUNNING", "active_workloads": {"used_ports": ports}}
        for name in names
    ]
    replies = iter([True, apps])

    class Socket:
        def send(self, data):
            self.reply = {"id": json.loads(data)["id"], "result": next(replies)}

        def recv(self):
            return json.dumps(self.reply)

        def close(self):
            pass

    monkeypatch.setattr(truenas_discovery, "TRUENAS_URL", "https://nas.example.test")
    monkeypatch.setattr(truenas_discovery, "TRUENAS_API_KEY", "unused")
    monkeypatch.setattr(
        truenas_discovery, "create_connection", lambda url, **kwargs: Socket()
    )
    monkeypatch.setattr(truenas_discovery, "TRUENAS_SETTLE_SECONDS", 0)
    return TrueNASDiscovery()


@pytest.mark.parametrize("npm_domain", ["", "bad domain", "-bad.example.test"])
def test_an_unusable_npm_domain_deletes_nothing(monkeypatch, npm_domain):
    monkeypatch.setattr(sync, "DELETE_ORPHANS", True)
    monkeypatch.setattr(docker_discovery, "NPM_DOMAIN", npm_domain)
    monkeypatch.setattr(truenas_discovery, "NPM_DOMAIN", npm_domain)
    labels = {"npm.enable": "true", "npm.port": "80", "npm.forward_host": "10.0.0.5"}
    whoami = SimpleNamespace(name="whoami", labels=labels, attrs={})
    docker = DockerDiscovery(
        SimpleNamespace(containers=SimpleNamespace(list=lambda: [whoami]))
    )
    npm = FakeNPM(
        [npm_host(1, "whoami.example.test"), npm_host(2, "sonarr.example.test")]
    )

    SyncEngine(npm, [docker, truenas_with_apps(monkeypatch, "sonarr")]).sync()

    assert npm.writes == []


def test_hsts_is_written_and_kept_in_step():
    npm = FakeNPM([npm_host(1, "old.example.test")])
    targets = [
        ProxyTarget(host="new.example.test", port="80", forward_host="h", hsts=True),
        ProxyTarget(
            host="old.example.test", port="8080", forward_host="10.0.0.5", hsts=True
        ),
    ]

    engine(npm, *targets).sync()

    assert {h["domain_names"][0]: h["hsts_enabled"] for h in npm.hosts} == {
        "old.example.test": True,
        "new.example.test": True,
    }
