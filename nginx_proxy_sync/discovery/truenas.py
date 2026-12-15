"""Discover proxy targets from TrueNAS apps via the JSON-RPC websocket API."""

import json
import logging
import ssl
from urllib.parse import urlparse

from websocket import create_connection

from nginx_proxy_sync.config import (
    DEFAULT_SCHEME,
    NPM_DOMAIN,
    TRUENAS_API_KEY,
    TRUENAS_AUTH,
    TRUENAS_FORWARD_HOST,
    TRUENAS_SKIP_APPS,
    TRUENAS_URL,
    TRUENAS_VERIFY_TLS,
)
from nginx_proxy_sync.discovery.base import DiscoverySource
from nginx_proxy_sync.models import ProxyTarget

log = logging.getLogger("nginx-proxy-sync")


class TrueNASDiscovery(DiscoverySource):
    def discover(self) -> list[ProxyTarget]:
        """Query TrueNAS and return proxy targets for running apps.

        Raises if TrueNAS cannot be queried, so a failed query is never
        mistaken for "no apps".
        """
        if not TRUENAS_URL or not TRUENAS_API_KEY:
            return []

        forward_host = TRUENAS_FORWARD_HOST or urlparse(TRUENAS_URL).hostname

        results = []
        for app in self._rpc_apps():
            name = app.get("name", "")
            if app.get("state") != "RUNNING" or name in TRUENAS_SKIP_APPS:
                continue

            port = self._find_web_port(app)
            if not port:
                continue

            results.append(
                ProxyTarget(
                    host=f"{name}.{NPM_DOMAIN}",
                    port=str(port),
                    forward_host=forward_host,
                    scheme=DEFAULT_SCHEME,
                    auth=TRUENAS_AUTH.get(name, ""),
                )
            )

        log.info("Discovered %d TrueNAS app(s) from %s", len(results), TRUENAS_URL)
        return results

    @staticmethod
    def _rpc_apps():
        """Log in with the API key, then return the result of app.query."""
        url = urlparse(TRUENAS_URL)
        scheme = "wss" if url.scheme == "https" else "ws"
        # TrueNAS usually serves a self-signed certificate.
        sslopt = {} if TRUENAS_VERIFY_TLS else {"cert_reqs": ssl.CERT_NONE}
        ws = create_connection(
            f"{scheme}://{url.netloc}/api/current", timeout=15, sslopt=sslopt
        )
        try:
            if _call(ws, 1, "auth.login_with_api_key", [TRUENAS_API_KEY]) is not True:
                raise RuntimeError("TrueNAS API key login rejected")
            apps = _call(ws, 2, "app.query", [])
        finally:
            ws.close()
        if not isinstance(apps, list):
            raise RuntimeError(f"TrueNAS app.query returned {type(apps).__name__}")
        return apps

    @staticmethod
    def _find_web_port(app):
        """Find the first TCP host-mapped port for an app."""
        for port_info in app.get("active_workloads", {}).get("used_ports", []):
            if port_info.get("protocol") != "tcp":
                continue
            for hp in port_info.get("host_ports", []):
                if hp.get("host_ip") == "0.0.0.0":
                    return hp["host_port"]
        return None


def _call(ws, req_id, method, params):
    """Send one JSON-RPC request and return its result, skipping other messages."""
    request = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
    ws.send(json.dumps(request))
    msg = json.loads(ws.recv())
    while msg.get("id") != req_id:
        msg = json.loads(ws.recv())
    if "error" in msg:
        error = msg["error"]
        message = error.get("message") if isinstance(error, dict) else None
        if not isinstance(message, str):
            message = "no error message"
        raise RuntimeError(f"TrueNAS {method} failed: {message}")
    return msg.get("result")
