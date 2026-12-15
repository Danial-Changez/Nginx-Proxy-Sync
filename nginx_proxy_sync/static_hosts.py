"""Load proxy targets from the static JSON hosts file."""

import json
import logging

from nginx_proxy_sync.config import DEFAULT_SCHEME
from nginx_proxy_sync.models import ProxyTarget, parse_host

log = logging.getLogger("nginx-proxy-sync")

REQUIRED = {"host", "forward_host", "port"}
OPTIONAL = {"scheme", "auth", "hsts"}


def load_static_hosts(path) -> list[ProxyTarget]:
    """Parse the hosts file, raising OSError or ValueError if any of it is unusable."""
    with open(path, encoding="utf-8") as f:
        entries = json.load(f)
    if not isinstance(entries, list):
        raise ValueError("expected a JSON array of hosts")

    targets = [_parse(index, entry) for index, entry in enumerate(entries)]
    seen = set()
    for target in targets:
        if target.host in seen:
            raise ValueError(f"{target.host} is listed more than once")
        seen.add(target.host)

    log.info("Loaded %d static host(s) from %s", len(targets), path)
    return targets


def _parse(index, entry) -> ProxyTarget:
    def invalid(problem):
        return ValueError(f"entry {index}: {problem}")

    if not isinstance(entry, dict):
        raise invalid("expected an object")
    if missing := REQUIRED - entry.keys():
        raise invalid(f"missing {', '.join(sorted(missing))}")
    if unknown := entry.keys() - REQUIRED - OPTIONAL:
        raise invalid(f"unknown {', '.join(sorted(unknown))}")

    try:
        host = parse_host(entry["host"])
    except ValueError as e:
        raise invalid(e) from e
    forward_host = entry["forward_host"]
    if not isinstance(forward_host, str) or not forward_host:
        raise invalid("forward_host must be a non-empty string")
    if any(c.isspace() for c in forward_host):
        raise invalid("forward_host must not contain spaces")
    port = entry["port"]
    if type(port) is not int or not 1 <= port <= 65535:
        raise invalid("port must be an integer from 1 to 65535")
    scheme = entry.get("scheme", DEFAULT_SCHEME)
    if scheme not in ("http", "https"):
        raise invalid("scheme must be http or https")
    auth = entry.get("auth", "")
    if not isinstance(auth, str):
        raise invalid("auth must be a string")
    hsts = entry.get("hsts", False)
    if type(hsts) is not bool:
        raise invalid("hsts must be true or false")

    return ProxyTarget(
        host=host,
        port=str(port),
        forward_host=forward_host,
        scheme=scheme,
        auth=auth,
        hsts=hsts,
    )
