"""Discover proxy targets from local Docker containers via labels."""

import logging

from nginx_proxy_sync.config import DEFAULT_SCHEME, NPM_DOMAIN, NPM_NETWORK
from nginx_proxy_sync.discovery.base import DiscoverySource
from nginx_proxy_sync.models import ProxyTarget, parse_host

log = logging.getLogger("nginx-proxy-sync")


class DockerDiscovery(DiscoverySource):
    def __init__(self, client):
        self.client = client

    def discover(self) -> list[ProxyTarget]:
        """Return list of proxy targets from labeled containers."""
        results = []
        for container in self.client.containers.list():
            target = self._resolve(container)
            if target:
                results.append(target)
        return results

    def watch_events(self, on_change):
        """Block on Docker events, calling on_change when an npm-enabled container
        starts, stops or dies."""
        log.info("Watching Docker events...")
        for event in self.client.events(decode=True):
            action = event.get("Action")
            if action not in ("start", "stop", "die"):
                continue

            actor = event.get("Actor", {}).get("Attributes", {})
            if actor.get("npm.enable", "").lower() != "true":
                continue

            log.info("Event: %s %s", action, actor.get("name"))
            on_change()

    def _resolve(self, container) -> ProxyTarget | None:
        """Build proxy target from container labels + defaults."""
        labels = container.labels or {}
        if labels.get("npm.enable", "").lower() != "true":
            return None

        try:
            host = parse_host(
                labels.get("npm.host") or f"{container.name}.{NPM_DOMAIN}"
            )
        except ValueError as e:
            log.error("Container %s: %s, skipping", container.name, e)
            return None
        port = labels.get("npm.port") or self._detect_port(container)
        if not port:
            log.warning(
                "Container %s: npm.enable=true but no port detectable, skipping",
                container.name,
            )
            return None

        forward_host = labels.get("npm.forward_host") or self._get_ip(container)
        scheme = labels.get("npm.scheme", DEFAULT_SCHEME)

        return ProxyTarget(
            host=host,
            port=port,
            forward_host=forward_host,
            scheme=scheme,
            auth=labels.get("npm.auth", ""),
        )

    @staticmethod
    def _detect_port(container):
        """Auto-detect the exposed port from container config."""
        exposed = container.attrs.get("Config", {}).get("ExposedPorts") or {}
        ports = []
        for spec in exposed:
            try:
                ports.append(int(spec.split("/")[0]))
            except (ValueError, IndexError):
                continue
        if not ports:
            return None
        if len(ports) == 1:
            return str(ports[0])
        skip = {22, 443}
        filtered = [p for p in ports if p not in skip]
        return str(min(filtered or ports))

    @staticmethod
    def _get_ip(container):
        """Return the container's forward address.

        The container name is used when it shares NPM_NETWORK, where Docker DNS
        resolves it; otherwise the container's IP address.
        """
        networks = container.attrs.get("NetworkSettings", {}).get("Networks", {})
        if NPM_NETWORK and NPM_NETWORK in networks:
            return container.name
        for info in networks.values():
            ip = info.get("IPAddress")
            if ip:
                return ip
        return container.name
