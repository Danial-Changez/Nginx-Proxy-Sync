"""NPM client requests, with the requests module faked."""

from types import SimpleNamespace

from nginx_proxy_sync.clients import NPMClient
from nginx_proxy_sync.clients import npm as npm_client


def test_every_request_times_out_after_10_seconds(monkeypatch):
    calls = []

    def fake(method, answer):
        def call(url, **kwargs):
            calls.append((method, url.removeprefix("http://npm.invalid"), kwargs))
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: answer)

        return call

    monkeypatch.setattr(npm_client, "DEFAULT_CERT_NAME", "*.example.test")
    monkeypatch.setattr(
        npm_client,
        "requests",
        SimpleNamespace(
            get=fake("GET", []),
            post=fake("POST", {"token": "unused", "id": 1}),
            put=fake("PUT", {"id": 1}),
            delete=fake("DELETE", None),
        ),
    )
    client = NPMClient()

    client.authenticate()
    client.lookup_cert()
    client.list_hosts()
    client.create_host("app.example.test", "10.0.0.5", "8080")
    client.update_host(1, "app.example.test", "10.0.0.5", "8080")
    client.set_enabled(1, "app.example.test", False)
    client.set_enabled(1, "app.example.test", True)
    client.delete_host(1, "app.example.test")

    assert [(method, path) for method, path, _ in calls] == [
        ("POST", "/api/tokens"),
        ("GET", "/api/nginx/certificates"),
        ("GET", "/api/nginx/proxy-hosts"),
        ("POST", "/api/nginx/proxy-hosts"),
        ("PUT", "/api/nginx/proxy-hosts/1"),
        ("POST", "/api/nginx/proxy-hosts/1/disable"),
        ("POST", "/api/nginx/proxy-hosts/1/enable"),
        ("DELETE", "/api/nginx/proxy-hosts/1"),
    ]
    assert all(kwargs.get("timeout") == 10 for _, _, kwargs in calls)
