"""Pi-hole DNS reconciliation with the HTTP layer faked."""

from types import SimpleNamespace
from urllib.parse import unquote

import pytest

from nginx_proxy_sync.clients import PiholeClient
from nginx_proxy_sync.clients import pihole as pihole_client


def client_with_records(monkeypatch, records):
    """A PiholeClient whose requests are recorded and answered from `records`."""
    monkeypatch.setattr(pihole_client, "PIHOLE_URL", "http://pihole.invalid")
    monkeypatch.setattr(pihole_client, "PIHOLE_PASSWORD", "unused")
    monkeypatch.setattr(pihole_client, "NPM_IP", "10.0.0.2")
    client = PiholeClient()
    writes = []

    def fake_request(method, path):
        if method != "GET":
            writes.append((method, unquote(path.removeprefix("/config/dns/hosts/"))))
        return SimpleNamespace(json=lambda: {"config": {"dns": {"hosts": records}}})

    monkeypatch.setattr(client, "_request", fake_request)
    monkeypatch.setattr(client, "flush_cache", lambda: writes.append(("FLUSH", "")))
    return client, writes


def test_sync_domains_adds_repoints_and_removes_stale(monkeypatch):
    client, writes = client_with_records(
        monkeypatch,
        [
            "10.0.0.2 kept.example.test",
            "10.0.0.9 moved.example.test",
            "10.0.0.2 stale.example.test",
        ],
    )

    client.sync_domains({"kept.example.test", "moved.example.test", "new.example.test"})

    assert sorted(writes) == [
        ("DELETE", "10.0.0.2 stale.example.test"),
        ("DELETE", "10.0.0.9 moved.example.test"),
        ("FLUSH", ""),
        ("PUT", "10.0.0.2 moved.example.test"),
        ("PUT", "10.0.0.2 new.example.test"),
    ]


def test_sync_domains_keeps_records_that_point_elsewhere(monkeypatch):
    client, writes = client_with_records(monkeypatch, ["10.0.0.7 nas.example.test"])

    client.sync_domains({"app.example.test"})

    assert writes == [("PUT", "10.0.0.2 app.example.test"), ("FLUSH", "")]


def test_sync_domains_flushes_only_after_adding(monkeypatch):
    client, writes = client_with_records(
        monkeypatch,
        ["10.0.0.2 kept.example.test", "10.0.0.2 stale.example.test"],
    )

    client.sync_domains({"kept.example.test"})

    assert writes == [("DELETE", "10.0.0.2 stale.example.test")]


def test_each_record_is_sent_as_one_encoded_path_segment(monkeypatch):
    client, _ = client_with_records(monkeypatch, [])
    paths = []
    monkeypatch.setattr(client, "_request", lambda method, path: paths.append(path))

    client.add_host("a/../b.example.test")
    client.remove_host("a/../b.example.test")

    assert paths == ["/config/dns/hosts/10.0.0.2%20a%2F..%2Fb.example.test"] * 2


def fake_docker(monkeypatch, exit_code):
    """Fake docker.from_env(); return the list of (container, argv) it runs."""
    runs = []

    def get(name):
        def exec_run(argv):
            runs.append((name, argv))
            return exit_code, b"output"

        return SimpleNamespace(exec_run=exec_run)

    client = SimpleNamespace(containers=SimpleNamespace(get=get))
    monkeypatch.setattr(pihole_client.docker, "from_env", lambda: client)
    return runs


def test_flush_runs_reloaddns_in_the_pihole_container(monkeypatch):
    runs = fake_docker(monkeypatch, exit_code=0)

    PiholeClient().flush_cache()

    assert runs == [("pihole", ["pihole", "reloaddns"])]


def test_a_failed_flush_raises(monkeypatch):
    fake_docker(monkeypatch, exit_code=1)

    with pytest.raises(RuntimeError, match="exited 1"):
        PiholeClient().flush_cache()
