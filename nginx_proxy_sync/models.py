"""Shared data models for proxy target configuration."""

import re
from dataclasses import dataclass

_LABEL = r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?"
HOST_NAME = re.compile(rf"{_LABEL}(?:\.{_LABEL})*")


@dataclass
class ProxyTarget:
    """A discovered service that should be proxied."""

    host: str
    port: str
    forward_host: str
    scheme: str = "http"
    auth: str = ""
    hsts: bool = False


def parse_host(name) -> str:
    """Return a host name in lowercase, or raise ValueError if it is not valid."""
    host = name.lower() if isinstance(name, str) else ""
    if len(host) > 253 or not HOST_NAME.fullmatch(host):
        raise ValueError(f"{name!r} is not a valid host name")
    return host
