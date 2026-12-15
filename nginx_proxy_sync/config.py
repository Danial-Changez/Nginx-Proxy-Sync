"""Config loaded from environment variables."""

import logging
import os

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)

NPM_URL = os.environ["NPM_URL"]
NPM_EMAIL = os.environ["NPM_EMAIL"]
NPM_PASSWORD = os.environ["NPM_PASSWORD"]

NPM_DOMAIN = os.environ.get("NPM_DOMAIN", "")
DEFAULT_SCHEME = os.environ.get("NPM_DEFAULT_SCHEME", "http")
DEFAULT_CERT_NAME = os.environ.get("NPM_DEFAULT_CERT_NAME", "")

HOSTS_FILE = os.environ.get("NPM_HOSTS_FILE", "")
DELETE_ORPHANS = os.environ.get("NPM_DELETE_ORPHANS", "false").lower() == "true"

TRUENAS_URL = os.environ.get("TRUENAS_URL", "")


def _env_or_file(name):
    """NAME, or the contents of the file that NAME_FILE names (a Compose secret)."""
    path = os.environ.get(f"{name}_FILE")
    if not path:
        return os.environ.get(name, "")
    with open(path, encoding="utf-8") as f:
        return f.read().strip()


TRUENAS_API_KEY = _env_or_file("TRUENAS_API_KEY")
TRUENAS_FORWARD_HOST = os.environ.get("TRUENAS_FORWARD_HOST", "")
TRUENAS_VERIFY_TLS = os.environ.get("TRUENAS_VERIFY_TLS", "false").lower() == "true"
TRUENAS_SKIP_APPS = set(
    filter(None, os.environ.get("TRUENAS_SKIP_APPS", "glances").split(","))
)
TRUENAS_SETTLE_SECONDS = int(os.environ.get("TRUENAS_SETTLE_SECONDS", "300"))

PIHOLE_URL = os.environ.get("PIHOLE_URL", "")
PIHOLE_PASSWORD = os.environ.get("PIHOLE_PASSWORD", "")
NPM_IP = os.environ.get("NPM_IP", "")

NPM_NETWORK = os.environ.get("NPM_NETWORK", "")
SYNC_INTERVAL = int(os.environ.get("NPM_SYNC_INTERVAL", "60"))

AUTH_DIR = os.environ.get("NPM_AUTH_DIR", "/config/auth")
TRUENAS_AUTH = {
    app.strip(): name.strip()
    for app, name in (
        pair.split("=", 1)
        for pair in os.environ.get("NPM_TRUENAS_AUTH", "").split(",")
        if pair.strip()
    )
}

MANAGED_MARKER = "# managed-by:nginx-proxy-sync"
