# Nginx Proxy Sync

Keeps [Nginx Proxy Manager](https://github.com/NginxProxyManager/nginx-proxy-manager) (NPM) proxy hosts, and optionally Pi-hole local DNS records, in step with the services that are actually running. It discovers Docker containers by label and TrueNAS apps through the TrueNAS JSON-RPC API, reads any other services from a static hosts file, then creates, updates and deletes proxy hosts through the NPM REST API.

## How it works

1. On start it logs in to NPM (up to 30 attempts, 5 seconds apart), looks up the certificate named by `NPM_DEFAULT_CERT_NAME`, and writes any existing proxy hosts to `/data/npm-backup-<timestamp>.json` and `/data/npm-backup-latest.json`, keeping the newest 10 timestamped backups.
2. It runs a full sync, then repeats it every `NPM_SYNC_INTERVAL` seconds:
   - a discovered service whose domain has no proxy host gets one;
   - a managed host whose forward host, port, scheme or [auth snippet](#auth-snippets) no longer matches its service is updated;
   - with `NPM_DELETE_ORPHANS=true`, a managed host whose service is gone is deleted. If any source fails to answer or reports an invalid domain name, nothing is deleted that cycle, since its services are unknown rather than gone.
   - if the [static hosts file](#static-hosts-file) is unusable, the sync changes nothing at all.
3. Between syncs it follows Docker events. When a labelled container starts, stops or dies, it waits 2 seconds and runs a full sync early, so a burst of events (a stop followed by a die, a restart) leads to one sync. Every sync runs on the same thread, so two never overlap. A stopped container's host is only deleted by that sync, and only with `NPM_DELETE_ORPHANS=true`.

Domain names from every source are lowercased and must be valid host names: labels of `a-z`, `0-9`, `-` and `_` separated by dots. Wildcard domains such as `*.example.com` are rejected, as are names with other characters. A container or TrueNAS app with an invalid name is skipped with an error naming it, and nothing is deleted that cycle, as when a source fails, so an existing host with that name is kept. In the hosts file an invalid name makes the whole file invalid. Existing proxy hosts are matched without regard to case.

Hosts created by this tool carry the marker `# managed-by:nginx-proxy-sync` in NPM's advanced-config field. Syncing only updates or deletes hosts that carry it, so a host you created by hand is left alone even if a discovered service uses the same domain.

The one exception is `python -m nginx_proxy_sync --backup-and-purge`, which backs up and then deletes **every** proxy host, managed or not, and exits.

### Pi-hole

When `PIHOLE_URL` and `PIHOLE_PASSWORD` are set, each sync also gives every discovered domain and every NPM proxy-host domain (managed or not) a Pi-hole v6 local DNS record pointing at `NPM_IP`, and removes records pointing at `NPM_IP` whose domain is no longer in that set. Records for other domains that point elsewhere are not touched.

After adding records, it flushes Pi-hole's DNS cache by running `pihole reloaddns` in the container named `pihole` through the Docker socket. Otherwise a name looked up before its record existed can stay cached as missing. If Pi-hole is not a container on the same Docker host, the flush fails and is logged, and the records are still added.

## Docker labels

| Label | Default | Description |
|---|---|---|
| `npm.enable` | - | Must be `"true"` for the container to be discovered |
| `npm.host` | `<container name>.<NPM_DOMAIN>` | Domain of the proxy host |
| `npm.port` | detected | Forward port. Detected from the exposed ports: the only one, or else the lowest that is not 22 or 443. A container with no exposed port and no label is skipped. |
| `npm.scheme` | `NPM_DEFAULT_SCHEME` | Forward scheme |
| `npm.forward_host` | detected | Forward address. Detected as the container name if the container is on `NPM_NETWORK`, otherwise its IP address. |
| `npm.auth` | none | Name of an [auth snippet](#auth-snippets) to write into the host's advanced config |

TrueNAS apps need no labels: each app in state `RUNNING` is proxied as `<app name>.<NPM_DOMAIN>`, forwarding to `TRUENAS_FORWARD_HOST` (default: the host of `TRUENAS_URL`) on the app's first TCP port published on `0.0.0.0`. `NPM_TRUENAS_AUTH` gives them auth snippets.

While TrueNAS starts or stops, its sync pass is held: nothing is deleted, and no TrueNAS host is added, while TrueNAS is unreachable, Docker on TrueNAS is not `RUNNING`, or any app is `DEPLOYING` or `STOPPING`, and for `TRUENAS_SETTLE_SECONDS` after. Each start of nginx-proxy-sync also begins with one hold. So a reboot does not drop the hosts of apps that are still coming up. Once Docker runs, the hold ends after four settle windows even if an app never turns healthy, and the sync then uses the apps as they are. A failed TrueNAS call restarts that count.

## Auth snippets

An auth snippet is a file of NPM advanced config, such as forward-auth directives, that a host asks for by name. The advanced config of a managed host holds only the marker followed by its snippet, so text typed into that field in NPM's UI is replaced on the next sync. Put such config in a snippet instead.

- Save each snippet as `<name>.conf` in `NPM_AUTH_DIR`, for example by mounting a folder there. Names use only `a-z`, `0-9` and `-`.
- Docker containers pick one with the `npm.auth` label. TrueNAS apps pick one through `NPM_TRUENAS_AUTH`.
- Snippets are read on every sync, so adding, changing or removing one updates its hosts on the next sync.
- A host whose snippet is missing, empty or badly named is never served without it, and each sync logs an error naming the host and the snippet:
  - a new host is not created;
  - an existing managed host is locked: its advanced config becomes the marker, the line `# locked-by:nginx-proxy-sync: its auth snippet is unusable` and `return 503;`, and the host is disabled, so NPM's list shows it as disabled.
  - Once the snippet is usable again, the next sync enables the host while it still answers 503, then writes the snippet. If either step fails, the lock line stays and the next sync tries again. A managed host disabled by hand, without the lock line, stays disabled.

## Static hosts file

Set `NPM_HOSTS_FILE` to the path of a JSON file to proxy services that are neither labelled containers nor TrueNAS apps, such as a VM or a device on the network. The file is read again on every sync, so an edit applies on the next one. [examples/config/hosts.json](examples/config/hosts.json) is a starting point:

```json
[
  {"host": "nas.example.com", "forward_host": "192.0.2.10", "port": 8080},
  {"host": "cam.example.com", "forward_host": "192.0.2.20", "port": 443, "scheme": "https", "auth": "forward-auth"}
]
```

| Field | Required | Description |
|---|---|---|
| `host` | yes | Domain of the proxy host. Each domain may appear once, whatever its case. |
| `forward_host` | yes | Address NPM forwards to |
| `port` | yes | Forward port, a JSON integer from 1 to 65535 |
| `scheme` | no | `http` or `https`. Defaults to `NPM_DEFAULT_SCHEME`. |
| `auth` | no | Name of an [auth snippet](#auth-snippets) |
| `hsts` | no | `true` turns on NPM's HSTS for the host. Defaults to `false`. Like the advanced config, it is reset on managed hosts: discovered hosts always get `false` |

- A domain in the file that Docker or TrueNAS also discovers uses the file's entry, and every sync logs a warning naming it. If the discovered target had an auth snippet and the entry has none, the warning says the snippet is dropped. To move an app, add it to the file first, then remove it from where it was discovered.
- If the file is missing, unreadable or invalid (not a JSON array, a missing or unknown field, a wrong type, an invalid or wildcard host name, a bad port or scheme, a domain listed twice), the sync logs an error and changes nothing that cycle: no proxy host is created, updated or deleted and Pi-hole is left alone, whatever `NPM_DELETE_ORPHANS` is set to. A failing Docker or TrueNAS source only stops deletions, but a broken file stops everything, because without its overrides a sync would push the discovered targets back onto the overridden hosts.
- Mount the folder that holds the file rather than the file itself. Editors that save by replacing the file leave a single-file mount showing the old copy.

## Configuration

All configuration is read from environment variables at start-up.

| Variable | Default | Description |
|---|---|---|
| `NPM_URL` | required | Base URL of the NPM admin API, e.g. `http://npm:81` |
| `NPM_EMAIL` | required | NPM account email |
| `NPM_PASSWORD` | required | NPM account password |
| `NPM_DOMAIN` | empty | Base domain for generated hostnames. Set it unless every container has an `npm.host` label and TrueNAS discovery is off. |
| `NPM_DEFAULT_SCHEME` | `http` | Forward scheme when `npm.scheme` is not set |
| `NPM_DEFAULT_CERT_NAME` | empty | Name of an existing NPM certificate (matched against its domain names or its nice name) to assign to created and updated hosts, which then also force SSL and enable HTTP/2 |
| `NPM_NETWORK` | empty | Docker network shared with NPM; containers on it are forwarded by name instead of IP |
| `NPM_DELETE_ORPHANS` | `false` | `true` deletes managed hosts whose service is gone during a sync |
| `NPM_SYNC_INTERVAL` | `60` | Seconds between syncs |
| `NPM_HOSTS_FILE` | empty | Path of the [static hosts file](#static-hosts-file). Empty turns it off. |
| `TRUENAS_URL` | empty | TrueNAS base URL. Discovery runs when this and `TRUENAS_API_KEY` are set. Apps are read over the JSON-RPC websocket API at `/api/current` (`wss://` for an `https://` URL). |
| `TRUENAS_API_KEY` | empty | TrueNAS API key |
| `TRUENAS_API_KEY_FILE` | empty | File holding the TrueNAS API key, such as a Compose secret. Wins over `TRUENAS_API_KEY` |
| `TRUENAS_VERIFY_TLS` | `false` | Check the TLS certificate of `TRUENAS_URL`. Turn it on when the URL has a trusted certificate, such as TrueNAS reached through NPM |
| `TRUENAS_SETTLE_SECONDS` | `300` | How long after TrueNAS last looked like it was starting or stopping the sync keeps holding |
| `TRUENAS_FORWARD_HOST` | host of `TRUENAS_URL` | Host NPM forwards TrueNAS apps to. Set it when `TRUENAS_URL` is not TrueNAS itself, such as a proxy |
| `TRUENAS_SKIP_APPS` | `glances` | Comma-separated app names to ignore |
| `NPM_TRUENAS_AUTH` | empty | Auth snippets for TrueNAS apps, as comma-separated `app=snippet` pairs, e.g. `sonarr=forward-auth,radarr=forward-auth` |
| `NPM_AUTH_DIR` | `/config/auth` | Folder holding the auth snippets |
| `PIHOLE_URL` | empty | Pi-hole base URL. DNS sync runs when this and `PIHOLE_PASSWORD` are set. |
| `PIHOLE_PASSWORD` | empty | Pi-hole password |
| `NPM_IP` | empty | Address the Pi-hole records point at; set it when DNS sync is on |

## Running with Docker

The service needs the Docker socket and network access to NPM. [examples/docker-compose.yml](examples/docker-compose.yml) runs it next to NPM and a sample `whoami` container:

```sh
cp examples/.env.example examples/.env   # then fill in the NPM account
docker compose -f examples/docker-compose.yml up -d --build
```

To build the image on its own:

```sh
docker build -t nginx-proxy-sync .
```

Mount a volume at `/data` to keep the start-up backups. The example also mounts `examples/config` read-only at `/config`, where the default `NPM_AUTH_DIR` (`/config/auth`) and the hosts file it suggests live.

## Development

Requires Python 3.12 or newer.

```sh
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"

ruff format --check .
ruff check .
pytest
```

The tests replace the NPM, Pi-hole and Docker clients with fakes, so they need neither a network nor a Docker daemon. CI runs the same three commands on every push and pull request. On main, the image workflow runs them first and
publishes `ghcr.io/danial-changez/nginx-proxy-sync:1.<run>.<attempt>` only if they pass. Pull requests that touch the
image build it without pushing.

```
nginx_proxy_sync/
├── __main__.py     entry point: start-up, periodic sync, event loop
├── config.py       environment variables
├── models.py       ProxyTarget dataclass
├── sync.py         reconciliation engine
├── static_hosts.py static hosts file parser
├── clients/        NPM and Pi-hole API clients
└── discovery/      Docker and TrueNAS sources
tests/
examples/
```

## License

[MIT](LICENSE)
