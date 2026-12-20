"""Nginx Proxy Sync entry point.

Auto-discovers services and manages Nginx Proxy Manager proxy hosts from:

  1. Docker containers with the label  npm.enable: "true"
  2. TrueNAS apps discovered via the TrueNAS API
  3. Entries in the JSON file named by NPM_HOSTS_FILE, which win over 1 and 2

Syncing never modifies entries it did not create.

Per-service label overrides:
  npm.host         custom domain (overrides auto-derived name)
  npm.port         forward port  (overrides auto-detected port)
  npm.scheme       forward scheme (overrides NPM_DEFAULT_SCHEME)
  npm.forward_host forward IP    (overrides container IP detection)
  npm.auth         auth snippet  (written into the host's advanced config)
"""

import argparse
import json
import logging
import os
import sys
import threading
import time

import docker

from nginx_proxy_sync.clients import NPMClient, PiholeClient
from nginx_proxy_sync.config import NPM_DOMAIN, SYNC_INTERVAL
from nginx_proxy_sync.discovery import DockerDiscovery, TrueNASDiscovery
from nginx_proxy_sync.sync import SyncEngine

log = logging.getLogger("nginx-proxy-sync")

BACKUP_DIR = "/data"
HEARTBEAT = "/tmp/heartbeat"
BACKUP_KEEP = 10


def backup_hosts(npm: NPMClient):
    """Save a snapshot of all proxy hosts to /data/npm-backup-latest.json."""
    hosts = npm.list_hosts()
    if not hosts:
        log.info("No proxy hosts to backup")
        return hosts

    os.makedirs(BACKUP_DIR, exist_ok=True)
    ts_file = f"{BACKUP_DIR}/npm-backup-{int(time.time())}.json"
    latest_file = f"{BACKUP_DIR}/npm-backup-latest.json"
    for path in (ts_file, latest_file):
        with open(path, "w") as f:
            json.dump(hosts, f, indent=2)
    log.info("Backed up %d hosts to %s", len(hosts), ts_file)
    _prune_backups()
    return hosts


def _prune_backups():
    """Keep only the newest BACKUP_KEEP timestamped backups."""
    backups = sorted(
        name
        for name in os.listdir(BACKUP_DIR)
        if name.startswith("npm-backup-") and name != "npm-backup-latest.json"
    )
    for name in backups[:-BACKUP_KEEP]:
        try:
            os.remove(os.path.join(BACKUP_DIR, name))
        except OSError as e:
            log.warning("Could not prune old backup %s: %s", name, e)


def backup_and_purge(npm: NPMClient):
    """Export all proxy hosts to JSON, then delete them all."""
    hosts = backup_hosts(npm)
    if not hosts:
        return

    for h in hosts:
        domains = ", ".join(h.get("domain_names", []))
        try:
            npm.delete_host(h["id"], domains)
        except Exception as e:
            log.error("Failed to delete %s: %s", domains, e)

    log.info("Purge complete")


def sync_loop(engine, sync_requested, interval):
    """Sync now, then every `interval` seconds or 2 seconds after a request.

    Each pass rewrites HEARTBEAT, whose age the container healthcheck reads.
    """
    while True:
        try:
            engine.sync()
        except Exception as e:
            log.error("Sync error: %s", e)
        with open(HEARTBEAT, "w"):
            pass
        if sync_requested.wait(timeout=interval):
            time.sleep(2)
            sync_requested.clear()


def main():
    parser = argparse.ArgumentParser(description="Nginx Proxy Sync")
    parser.add_argument(
        "--backup-and-purge",
        action="store_true",
        help="Backup all proxy hosts to JSON and delete them, then exit",
    )
    args = parser.parse_args()

    log.info("Nginx Proxy Sync starting")
    if NPM_DOMAIN:
        log.info("Domain: %s", NPM_DOMAIN)

    npm = NPMClient()
    for attempt in range(30):
        try:
            npm.authenticate()
            break
        except Exception:
            log.info("Waiting for NPM... (attempt %d/30)", attempt + 1)
            time.sleep(5)
    else:
        log.error("Could not connect to NPM after 30 attempts")
        sys.exit(1)

    if args.backup_and_purge:
        backup_and_purge(npm)
        return

    npm.lookup_cert()

    # Backup current state before any sync changes
    backup_hosts(npm)

    pihole = PiholeClient()
    if pihole.enabled:
        log.info("Pi-hole DNS sync enabled")

    client = docker.from_env()
    docker_disc = DockerDiscovery(client)
    sources = [docker_disc, TrueNASDiscovery()]
    engine = SyncEngine(npm, sources, pihole=pihole if pihole.enabled else None)
    sync_requested = threading.Event()

    threading.Thread(
        target=sync_loop, args=(engine, sync_requested, SYNC_INTERVAL), daemon=True
    ).start()
    log.info("Periodic sync every %ds", SYNC_INTERVAL)

    while True:
        try:
            docker_disc.watch_events(on_change=sync_requested.set)
        except Exception as e:
            log.error("Event watch error: %s, restarting in 10s...", e)
            time.sleep(10)


if __name__ == "__main__":
    main()
