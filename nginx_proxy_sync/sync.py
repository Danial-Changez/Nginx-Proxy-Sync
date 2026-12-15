"""Sync engine - reconciles desired proxy state with NPM."""

import logging
import os
import re
from dataclasses import replace

import requests

from nginx_proxy_sync.clients.npm import NPMClient
from nginx_proxy_sync.config import (
    AUTH_DIR,
    DELETE_ORPHANS,
    HOSTS_FILE,
    MANAGED_MARKER,
)
from nginx_proxy_sync.discovery.base import DiscoverySource
from nginx_proxy_sync.models import ProxyTarget, parse_host
from nginx_proxy_sync.static_hosts import load_static_hosts

log = logging.getLogger("nginx-proxy-sync")

AUTH_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
LOCK_LINE = "# locked-by:nginx-proxy-sync: its auth snippet is unusable"
LOCKED_CONFIG = f"{MANAGED_MARKER}\n{LOCK_LINE}\nreturn 503;"


class SyncEngine:
    def __init__(self, npm: NPMClient, sources: list[DiscoverySource], pihole=None):
        self.npm = npm
        self.sources = sources
        self.pihole = pihole

    def _write(self, action, domain, call, *args):
        """Make one NPM write, logging a request error. Returns whether it worked."""
        try:
            call(*args)
        except requests.RequestException as e:
            log.error("Failed to %s %s: %s", action, domain, e)
            return False
        return True

    def build_desired_state(self) -> tuple[dict[str, ProxyTarget], bool]:
        """Merge all discovery sources into a single desired state dict.

        Returns (desired, complete). Discovered names are lowercased. A source
        that fails, or reports a name that is not a valid host name, leaves the
        state incomplete: its services are unknown, not gone, so the caller must
        not delete anything based on it. Entries in HOSTS_FILE replace
        discovered targets for the same domain. An unusable HOSTS_FILE raises
        OSError or ValueError.
        """
        static = load_static_hosts(HOSTS_FILE) if HOSTS_FILE else []
        desired = {}
        complete = True
        for source in self.sources:
            try:
                targets = source.discover()
            except Exception as e:
                log.error("Discovery failed for %s: %s", type(source).__name__, e)
                complete = False
                continue
            for target in targets:
                try:
                    host = parse_host(target.host)
                except ValueError as e:
                    log.error(
                        "%s reported %s, so nothing is deleted this cycle",
                        type(source).__name__,
                        e,
                    )
                    complete = False
                    continue
                desired[host] = replace(target, host=host)
        for target in static:
            found = desired.get(target.host)
            if found and found.auth and not target.auth:
                log.warning(
                    "Static host %s overrides a discovered target and drops its "
                    "auth snippet %r",
                    target.host,
                    found.auth,
                )
            elif found:
                log.warning("Static host %s overrides a discovered target", target.host)
            desired[target.host] = target
        return desired, complete

    def sync(self):
        """Full reconciliation: create, update, delete."""
        try:
            desired, complete = self.build_desired_state()
        except (OSError, ValueError) as e:
            log.error("Skipping sync: hosts file %s is unusable: %s", HOSTS_FILE, e)
            return

        existing = self.npm.list_hosts()
        existing_by_domain = {}
        for h in existing:
            for d in h.get("domain_names", []):
                existing_by_domain[d.lower()] = h

        created = updated = deleted = 0

        for domain, target in desired.items():
            ex = existing_by_domain.get(domain)
            if ex is not None and not _is_managed(ex):
                log.warning(
                    "Skipping %s: an unmanaged proxy host already uses this domain",
                    domain,
                )
                continue
            try:
                advanced = _advanced_config(target)
            except (OSError, ValueError) as e:
                log.error(
                    "Keeping %s offline: auth snippet %r is unusable: %s",
                    domain,
                    target.auth,
                    e,
                )
                advanced = LOCKED_CONFIG
            locked = advanced == LOCKED_CONFIG
            forward = (target.forward_host, target.port, target.scheme)

            if ex is None:
                if not locked and self._write(
                    "create",
                    domain,
                    self.npm.create_host,
                    domain,
                    *forward,
                    advanced,
                    target.hsts,
                ):
                    created += 1
                continue

            enabled = ex.get("enabled", True)
            recovering = not locked and not enabled and _is_locked(ex)
            if recovering and not self._write(
                "enable", domain, self.npm.set_enabled, ex["id"], domain, True
            ):
                continue
            if _needs_update(ex, target, advanced):
                updated += self._write(
                    "update",
                    domain,
                    self.npm.update_host,
                    ex["id"],
                    domain,
                    *forward,
                    advanced,
                    target.hsts,
                )
            if locked and enabled:
                self._write(
                    "disable", domain, self.npm.set_enabled, ex["id"], domain, False
                )

        if DELETE_ORPHANS and not complete:
            log.warning("Skipping orphan deletion: discovery incomplete this cycle")
        elif DELETE_ORPHANS:
            for domain, ex in existing_by_domain.items():
                if domain not in desired and _is_managed(ex):
                    deleted += self._write(
                        "delete orphan", domain, self.npm.delete_host, ex["id"], domain
                    )

        log.info(
            "Sync complete: %d desired, %d existing, "
            "%d created, %d updated, %d deleted",
            len(desired),
            len(existing),
            created,
            updated,
            deleted,
        )

        # Sync Pi-hole DNS for ALL NPM proxy host domains (managed + manual)
        if self.pihole:
            all_domains = set(desired.keys())
            for h in self.npm.list_hosts():
                all_domains.update(d.lower() for d in h.get("domain_names", []))
            self.pihole.sync_domains(all_domains)


def _is_managed(host):
    return MANAGED_MARKER in (host.get("advanced_config") or "")


def _is_locked(host):
    return LOCK_LINE in (host.get("advanced_config") or "")


def _advanced_config(target: ProxyTarget):
    if not target.auth:
        return MANAGED_MARKER
    if not AUTH_NAME.fullmatch(target.auth):
        raise ValueError("names may only use a-z, 0-9 and -")
    with open(os.path.join(AUTH_DIR, f"{target.auth}.conf"), encoding="utf-8") as f:
        snippet = f.read().rstrip()
    if not snippet:
        raise ValueError("the snippet is empty")
    return f"{MANAGED_MARKER}\n{snippet}"


def _needs_update(existing, target: ProxyTarget, advanced):
    return (
        existing.get("forward_host") != target.forward_host
        or str(existing.get("forward_port")) != str(target.port)
        or existing.get("forward_scheme") != target.scheme
        or (existing.get("advanced_config") or "").rstrip() != advanced
        or bool(existing.get("hsts_enabled")) != target.hsts
    )
