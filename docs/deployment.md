# Deployment and Docker access

DevSandbox needs a Docker daemon to create agent and validation containers.
That is the most privileged part of the system: access to the daemon is
effectively host root. This document gives two deployment recipes that reduce
that exposure, plus the limits you must understand before using them.

The container sandbox itself is locked down (non-root, read-only rootfs,
`cap_drop: ALL`, no host mounts except the workspace). The risk described here
is the *orchestrator's* connection to the Docker API, not the agent container.

## 1. Threat model in one paragraph

A compromised orchestrator can create privileged containers and mount the host
filesystem. A compromised agent cannot: the sandbox manager never passes the
Docker socket or extra host mounts to agent/validator containers. So the
question is: how much can an attacker do with the Docker endpoint that the
orchestrator uses? Prefer, in order:

1. a dedicated host or VM (no unrelated workloads, no production credentials);
2. rootless Docker (the orchestrator has no host-root daemon to abuse);
3. a constrained Docker socket proxy in front of a dedicated daemon (smaller
   API surface, but **not** a substitute for rootless Docker);
4. a rootful socket mounted directly into the orchestrator container (local
   development only).

Never expose the Docker socket to an agent or validator container. The
DevSandbox images do not contain a Docker CLI, and the sandbox manager does not
mount the socket.

## 2. Option A — rootless Docker (recommended)

Rootless Docker runs the daemon as your unprivileged user. A compromised
orchestrator then has the same access as that user, not host root. It is a real
security boundary, with some operational constraints.

### Prerequisites

- Linux with cgroup v2 (`stat -fc %T /sys/fs/cgroup` prints `cgroup2fs`);
- `newuidmap` / `newgidmap` from `uidmap`, and subordinate UID/GID ranges in
  `/etc/subuid` and `/etc/subgid`;
- kernel support for unprivileged user namespaces;
- Docker Engine installed (the client is enough for some steps, but use the
  rootless daemon for the images DevSandbox runs).

On Debian/Ubuntu:

```bash
sudo apt-get install -y uidmap dbus-user-session
grep "^$(id -un):" /etc/subuid /etc/subgid
```

### Install and start

```bash
dockerd-rootless-setuptool.sh install
systemctl --user enable --now docker
export DOCKER_HOST="unix:///run/user/$(id -u)/docker.sock"
docker info
docker run --rm hello-world
```

Add the `DOCKER_HOST` export to the environment that starts `devsandbox serve`
(or to a systemd user unit). Do not set it globally if other tools expect the
rootful daemon.

### Build the images in the rootless daemon

The agent, validator, and (for allowlist mode) egress-proxy images must exist
in the same daemon the orchestrator uses:

```bash
docker/agent-base/build.sh
docker build -t devsandbox/validator:latest docker/validator-base
docker/egress-proxy/build.sh
```

The per-project data root must be writable by your user and readable/writable
by containers. Rootless containers run as your user (with subordinate UID
mapping), so the default `DEVSANDBOX_DATA_ROOT=$PWD/.devsandbox` works.

```bash
export DEVSANDBOX_API_TOKEN="$(openssl rand -hex 32)"
export DEVSANDBOX_DATA_ROOT="$PWD/.devsandbox"
devsandbox serve
```

### Rootless constraints to verify

- `--privileged`, host networking, and some kernel features are unavailable or
  restricted. DevSandbox does not use them, but check `docker info` on your
  host.
- Low-numbered published ports are not available. DevSandbox does not publish
  agent/validator ports; the API listens on loopback from the host process.
- The rootless daemon uses `slirp4netns`/`pasta`. Verify that
  `--network none`, the default bridge, and user-defined **internal** networks
  work on your kernel. Allowlist mode creates a per-attempt internal network
  plus a dual-homed egress proxy; run `DEVSANDBOX_E2E=1 pytest -q
  tests/security/test_allowlist.py` on the deployment host before relying on it.
- Storage drivers can differ. Run the smoke checks in
  [quickstart.md](quickstart.md) and `scripts/check-all.sh` after switching.
- A rootless socket is owned by your user. If you run the orchestrator in a
  container, mount that socket path and run the container with a matching
  UID/GID; the default `docker-compose` setup assumes the rootful path
  `/var/run/docker.sock`.

Example override for a rootless host (replace the UID):

```yaml
services:
  orchestrator:
    user: "1000:1000"
    volumes:
      - /run/user/1000/docker.sock:/var/run/docker.sock
      - ${DEVSANDBOX_DATA_ROOT:-/var/lib/devsandbox}:${DEVSANDBOX_DATA_ROOT:-/var/lib/devsandbox}
```

Do not use this override with a rootful daemon; the socket permissions and the
container UID must match.

## 3. Option B — constrained Docker socket proxy

If you cannot use rootless Docker, put a filtering proxy in front of a
**dedicated** daemon. The orchestrator talks HTTP to the proxy; only the proxy
mounts the Docker socket.

```bash
cd docker/socket-proxy
docker compose up -d
export DOCKER_HOST=tcp://127.0.0.1:23750
devsandbox serve
```

The example proxy allows only the API groups DevSandbox uses (containers,
images, networks, exec, info/ping/version) and disables build, swarm, secrets,
configs, plugins, and volumes. Review
[`docker/socket-proxy/compose.yaml`](../docker/socket-proxy/compose.yaml) before
using it and pin the proxy image by digest.

**Important limits:**

- The proxy still allows `POST /containers/create`. A compromised orchestrator
  can ask for a privileged container or a host mount, so the proxy does **not**
  turn a compromised orchestrator into a non-root process. It reduces the
  surface and prevents accidental calls to unrelated APIs.
- `EXEC=1` is required for `SandboxManager.exec_in`; it allows exec in any
  container the daemon manages. Use a dedicated daemon.
- The proxy itself must be treated as a privileged service. Keep it on a
  private network, bind its published port to loopback, and do not expose it to
  agent containers.
- If you use a TCP endpoint across hosts, enable Docker TLS with client
  certificates (`DOCKER_TLS_VERIFY=1`, `DOCKER_CERT_PATH=...`) or use an SSH
  tunnel. Never expose an unauthenticated Docker API on a network interface.

## 4. Kernel hardening — seccomp, AppArmor, user namespaces

These controls are independent of the Docker endpoint and apply to every agent
and validator container.

### seccomp (on by default)

`security.seccomp_profile=hardened` is the default. The bundled profile is
Docker's default profile plus explicit denials for namespace, mount, tracing,
keyring, module, and kernel-attack syscalls. No host setup is required: the
profile is a read-only file shipped inside the Python package and passed to
Docker as `seccomp=<path>`.

```bash
# keep the default
# DEVSANDBOX_SECURITY__SECCOMP_PROFILE=hardened
```

To use a custom profile, point at an **absolute** path. The file must exist and
be readable before Docker is contacted; otherwise the attempt fails with a
`PolicyViolation` instead of falling back to a weaker profile.

```bash
export DEVSANDBOX_SECURITY__SECCOMP_PROFILE=/etc/devsandbox/seccomp.json
```

`docker-default` keeps Docker's built-in profile. `unconfined` disables seccomp
and should only be used to diagnose a compatibility problem on a disposable
host.

### AppArmor (opt-in)

Docker applies its `docker-default` profile automatically. For a stricter
profile, load the one in this repository on every Docker host:

```bash
sudo apparmor_parser -r -W docker/apparmor/devsandbox-agent
sudo aa-status | grep devsandbox-agent
export DEVSANDBOX_SECURITY__APPARMOR_PROFILE=devsandbox-agent
```

The profile denies mounts, `ptrace`, signals to unconfined processes, and writes
to `/proc/sys`, `/sys`, `/proc/kcore`, process memory, and `/dev/mem`. Keep the
setting unset on hosts without AppArmor (for example macOS Docker Desktop);
containers still get Docker's default profile and the hardened seccomp profile.

### User-namespace remapping (opt-in)

Docker can remap container UIDs/GIDs into an unprivileged range on the host.
Enable `userns-remap` in the daemon first (Docker's `/etc/docker/daemon.json`),
then set:

```bash
export DEVSANDBOX_SECURITY__USERNS_MODE=private
```

Without daemon-side `userns-remap`, Docker rejects the container request and the
attempt fails closed. Note that remapping changes the container's view of the
workspace owner; verify that the bind-mounted workspace is still writable by the
mapped uid before enabling it in production. Run
`DEVSANDBOX_E2E=1 pytest -q tests/security` on the deployment host after
enabling any of these controls.

## 5. Option C — dedicated host or VM

This is the simplest boundary and the baseline recommendation. Run the
orchestrator, daemon, PostgreSQL, and data root on a host that holds no
production credentials and no unrelated containers. Snapshot or recreate the
host after experiments. Back up `<data_root>` if you need the audit history.

## 5.5 Container and systemd packaging (startup migrations)

Both supported service wrappers run the same command and apply the same schema
policy:

- **Container:** `docker/compose.yaml` builds `devsandbox/orchestrator:local`
  from `docker/orchestrator/Dockerfile`. The image runs `devsandbox serve`
  under `tini`, exposes a `/healthz` health check, and receives `SIGTERM` for a
  graceful engine shutdown. It also includes version-matched PostgreSQL client
  tools (`pg_dump`, `pg_restore`, `psql`) from PGDG, pinned by the
  `POSTGRES_CLIENT_MAJOR` build arg (default `17`). Set that arg to the database
  server major version or newer before building; see [db.md](db.md).
- **systemd:** `deploy/systemd/devsandbox.service` runs `devsandbox serve` as an
  unprivileged `devsandbox` user with `docker` as a supplementary group. Copy
  it to `/etc/systemd/system/`, install the environment file from
  `deploy/systemd/devsandbox.env.example` as
  `/etc/devsandbox/devsandbox.env` with mode `0600`, then:

  ```bash
  sudo useradd --system --create-home --home-dir /opt/devsandbox devsandbox
  sudo python3.12 -m venv /opt/devsandbox/.venv
  sudo /opt/devsandbox/.venv/bin/pip install 'devsandbox==0.1.0'
  sudo install -d -o devsandbox -g devsandbox -m 0750 /var/lib/devsandbox
  sudo systemctl daemon-reload
  sudo systemctl enable --now devsandbox
  sudo journalctl -u devsandbox -f
  ```

  Adjust `ReadWritePaths` and `DEVSANDBOX_DATA_ROOT` if the data root is not
  `/var/lib/devsandbox`. If you use rootless Docker, replace
  `SupplementaryGroups=docker` with the service user's own socket path/UID
  settings described in Option A.

  Database backups ship as a separate one-shot unit and timer
  (`deploy/systemd/devsandbox-backup.{service,timer}`); install them with the
  wrapper in `deploy/backup/` and follow
  [db.md](db.md#scheduled-backups-and-restore-rehearsals). Backups are not part
  of `devsandbox serve`.

**Startup migrations are on by default.** `devsandbox serve` applies the
Alembic chain packaged inside the installed module *before* the API binds or the
engine starts. The upgrade takes a PostgreSQL advisory lock, so a rolling
restart or two containers starting at once serialize the migration instead of
racing the schema. The wait is bounded by
`migrations.lock_timeout_seconds` (default 120 s); a timeout is a startup
failure, not a partially migrated service.

Operators who run migrations as a separate deploy step can set
`DEVSANDBOX_MIGRATIONS__AUTO_UPGRADE=false` and run `devsandbox init-db` (or
`devsandbox db upgrade`) first. `devsandbox init-db` uses the same advisory lock.
Downgrades remain an explicit offline operation (`devsandbox db downgrade`) and
never run at startup.

### systemd host checklist

The shipped unit assumes a rootful Docker daemon on the same host, the default
data root, and a `docker` group. Check these before enabling it; each mismatch
is a startup failure rather than a silent downgrade.

**Service user and Docker group.** The unit runs as `devsandbox:devsandbox` and
adds the `docker` supplementary group. Create the user without a login shell
and confirm the group exists:

```bash
sudo useradd --system --create-home --home-dir /opt/devsandbox \
  --shell /usr/sbin/nologin devsandbox
getent group docker
```

`SupplementaryGroups=docker` fails if the group is missing. Use the rootless or
socket-proxy drop-in below instead of creating a dummy group.

**Data root.** `StateDirectory=devsandbox` creates `/var/lib/devsandbox` with
mode `0750` and the service ownership. If `DEVSANDBOX_DATA_ROOT` is somewhere
else, align the unit as well as the environment:

```bash
sudo install -d -o devsandbox -g devsandbox -m 0750 /srv/devsandbox
```

```ini
# /etc/systemd/system/devsandbox.service.d/data-root.conf
[Service]
StateDirectory=
WorkingDirectory=/srv/devsandbox
ReadWritePaths=/srv/devsandbox
```

The service is confined with `ProtectSystem=strict`, so every writable path must
be listed. That includes `security.secret_dir` if you move it outside the data
root. Keep it under the data root unless you have a specific reason not to.

**Environment and token files.** `/etc/devsandbox/devsandbox.env` may be
`root:root 0600`: systemd reads it as PID 1 before dropping privileges. The
token file named by `api.token_file` is different — the running service reads it
on `SIGHUP`, so it must be readable by `devsandbox` (and writable only by the
operator):

```bash
sudo install -d -m 0750 /etc/devsandbox
sudo install -m 0600 -o root -g root \
  deploy/systemd/devsandbox.env.example /etc/devsandbox/devsandbox.env
sudo install -m 0600 -o devsandbox -g devsandbox /dev/null \
  /etc/devsandbox/api-tokens
```

If you use cron instead of the backup unit, the cron user must be able to read
the environment file; see [db.md](db.md#cron-alternative).

**PostgreSQL.** The unit orders after `network-online.target` but does not
require a local `postgresql.service`, because the database may be remote.
`devsandbox serve` applies migrations before binding the API; if PostgreSQL is
unreachable the process exits and systemd retries every five seconds. Verify
reachability from the service host first:

```bash
pg_isready -h 127.0.0.1 -p 5432
# or, for a remote database, test the exact URL from the env file:
sudo -u devsandbox env $(grep '^DEVSANDBOX_DATABASE_URL=' \
  /etc/devsandbox/devsandbox.env) /opt/devsandbox/.venv/bin/devsandbox db current
```

If PostgreSQL runs on the same host, add a drop-in with
`After=postgresql.service` (not `Requires=`) so the first start waits for the
socket. The unit deliberately does not require a local database because it may
be remote.

**Private registry images.** `DockerSandboxManager` pulls a missing image with
an anonymous Docker API request; it does not read `~/.docker/config.json` or a
credential helper. Pre-pull private images into the daemon (the image is then
visible to every local user) before starting the service:

```bash
sudo docker pull registry.example/devsandbox/agent@sha256:<digest>
sudo docker pull registry.example/devsandbox/validator@sha256:<digest>
# allowlist mode only:
sudo docker pull registry.example/devsandbox/egress-proxy@sha256:<digest>
```

Then set the same digest references in the environment file and enable
`security.require_pinned_images=true`. If you rotate images, pre-pull the new
digest before restarting; otherwise the first attempt fails closed with a pull
error instead of running an unexpected tag.

**Rootless Docker or the socket proxy.** Both replace the rootful daemon and
the `docker` group. Install a drop-in rather than editing the packaged unit.

Rootless Docker (the socket belongs to the service user; enable lingering so
`/run/user/<uid>` exists at boot):

```bash
sudo loginctl enable-linger devsandbox
```

```ini
# /etc/systemd/system/devsandbox.service.d/rootless.conf
[Unit]
Requires=
After=
[Service]
SupplementaryGroups=
Environment=DOCKER_HOST=unix:///run/user/1000/docker.sock
```

Use the service user's real UID, and make sure that user owns the rootless
daemon. A rootless daemon run by a different user needs the socket proxy or a
matching service account.

Socket proxy over loopback:

```ini
# /etc/systemd/system/devsandbox.service.d/socket-proxy.conf
[Unit]
Requires=
After=
[Service]
SupplementaryGroups=
Environment=DOCKER_HOST=tcp://127.0.0.1:23750
```

If the proxy is on another host, also set `DOCKER_TLS_VERIFY=1` and
`DOCKER_CERT_PATH` in the drop-in, and keep the certificate directory readable
by `devsandbox`. See [Option B](#3-option-b--constrained-docker-socket-proxy).

**Verify the unit.** After installing the environment file and any drop-in:

```bash
sudo systemctl daemon-reload
systemd-analyze security devsandbox.service
sudo systemctl enable --now devsandbox
sudo journalctl -u devsandbox -f
```

`systemd-analyze security` still reports the Docker socket as an exposure; that
is expected for an orchestrator. The remaining hardening (read-only system,
dropped capabilities, no core dumps, restricted address families) should be in
place, and `systemctl reload devsandbox` should rotate tokens without dropping
the engine or in-flight requests.

## 6. API exposure, TLS, and token rotation

The API binds to `127.0.0.1` by default. That is the recommended deployment:
keep the orchestrator on the Docker host and reach it through an SSH tunnel or
a local reverse proxy. If the API must be reachable from other machines, treat
it as an authenticated administrative interface:

- terminate TLS at a reverse proxy or ingress controller; never expose plain
  HTTP on a non-loopback interface;
- preserve the `Authorization` header and forward it unchanged;
- keep the upstream (`devsandbox serve`) on loopback or a private network;
- do not add permissive CORS or anonymous routes; `/healthz` and `/readyz` are
  the only unauthenticated endpoints and should not be used to proxy other
  traffic;
- terminate slow clients and cap request bodies in the proxy. The app's own
  cap is `api.max_spec_bytes` (default 1 MiB).

### Proxy-first deployment assets

The repository ships a hardened nginx example under
[`docker/api-proxy/`](../docker/api-proxy/):

- `nginx.conf` is a complete config for the unprivileged nginx image. It
  enables TLS 1.2/1.3, HSTS and the other security headers, forwards
  `Authorization` unchanged, caps request bodies at 2 MiB, disables response
  buffering for every SSE `/stream` path (audit events, live task status, and
  attempt logs), and applies a per-IP edge rate limit.
- `compose.override.yaml` adds the proxy in front of the compose
  `orchestrator` service. Only the proxy publishes public ports (80 and 443);
  port 80 permanently redirects to HTTPS.
- `README.md` covers certificate creation, key permissions, and verification.
- `tls/` holds local certificate material and is ignored by Git and Docker
  build contexts.

Start the stack from the repository root:

```bash
export DEVSANDBOX_API_TOKEN="$(openssl rand -hex 32)"
docker compose -f docker/compose.yaml \
  -f docker/api-proxy/compose.override.yaml up -d
```

The base compose file keeps `127.0.0.1:8000:8000` for local checks. That mapping
is loopback-only; never widen it to `0.0.0.0`, and do not bypass the proxy for
remote access. Inside the compose network the proxy reaches the app at
`orchestrator:8000`; the app itself still binds `0.0.0.0` only because it is
inside that private network.

**Direct TLS in the app is intentionally unsupported.** Do not add
`ssl_certfile`/`ssl_keyfile` settings or pass `--ssl-*` options to uvicorn.
uvicorn TLS termination would be a second, less-reviewed surface with its own
certificate reload, cipher, and header behaviour. Terminate TLS at the proxy or
ingress controller instead.

If the API runs directly on the host (`devsandbox serve`), either run nginx on
the host and change the upstream to `127.0.0.1:8000`, or use
`host.docker.internal:8000` from a proxy container on Docker Desktop.

Do not log `Authorization` headers at the proxy. The bundled config omits
request headers from its access log, and the app never logs the token; its
request log records method, path, status, and duration only. The in-memory rate
limiter is per API process, so run a single process or add proxy/ingress rate
limiting if you scale horizontally. The bundled per-IP limiter is a coarse
flood control, not a substitute for the app's authenticated expensive-endpoint
limiter.

### CI repair webhook ingress

If `ci_fix.enabled=true` and you receive GitHub webhooks, expose **only**
`POST /v1/ci/github/webhook` through the TLS proxy; keep the rest of `/v1`
behind the bearer token and your normal network controls. The route is
authenticated by `X-Hub-Signature-256`, not by `Authorization`.

Requirements for the proxy:

- forward the raw request body unchanged and preserve `Content-Type`,
  `X-GitHub-Event`, `X-GitHub-Delivery`, and `X-Hub-Signature-256`;
- set `client_max_body_size` at least `ci_fix.max_webhook_bytes` (default
  1 MiB) and make sure the edge rate limiter does not drop normal webhook
  bursts;
- do not retry a delivered webhook yourself; GitHub retries deliveries, and the
  app deduplicates by `X-GitHub-Delivery` and run id.

With no public ingress, leave the route closed and run `devsandbox ci scan`
from a cron/systemd timer instead. See
[ci-fix.md](ci-fix.md#4-no-public-ingress-scheduled-scan).

### Rotating the bearer token

The primary token is `DEVSANDBOX_API_TOKEN` (or `DEVSANDBOX_API__TOKEN`).
`api.additional_tokens` keeps old tokens valid during a rotation window:

```bash
# 1. Generate the new token and keep the old one valid.
export DEVSANDBOX_API_TOKEN="$(openssl rand -hex 32)"
export DEVSANDBOX_API__ADDITIONAL_TOKENS='["<old-token>"]'
devsandbox serve

# 2. Update clients, then remove the old token and restart.
unset DEVSANDBOX_API__ADDITIONAL_TOKENS
devsandbox serve
```

For restart-free rotation, point `api.token_file` at a 0600 file with one
token per line and send `SIGHUP` after each edit. The file may contain the old
and new tokens during the overlap window; settings tokens and file tokens are
combined and de-duplicated. The file alone is sufficient: `DEVSANDBOX_API_TOKEN`
may be empty when `api.token_file` is configured. A missing or empty file is a
startup failure, and an empty file at reload keeps the last good token set.

```bash
# /etc/devsandbox/api-tokens (chmod 600, owned by the service user)
new-token
old-token

DEVSANDBOX_API__TOKEN_FILE=/etc/devsandbox/api-tokens devsandbox serve

# After clients switch: remove old-token from the file, then reload.
sudo systemctl kill --signal=HUP devsandbox     # or: kill -HUP <pid>
```

A reload that produces no tokens (for example an empty or unreadable file) is
rejected and the last good set remains active, so a bad edit cannot lock the
API out or open it. Reload failures are logged without token values. If you
run the service under systemd, `ExecReload=/bin/kill -HUP $MAINPID` makes
`systemctl reload devsandbox` do the same thing.

Both primary and old tokens are compared in constant time; an unknown token
gets `401` with `WWW-Authenticate: Bearer`. Remove the old value as soon as the
last client is updated. Never commit tokens to Git, reuse a token across
environments, or place one in a project spec.

The expensive-endpoint limiter returns `429` with `Retry-After: 60`. It is
keyed by a hash of the presented token, so rotation does not merge buckets and
authentication failures never consume a bucket.

## 7. Operational checklist

- [ ] `main` is never touched by DevSandbox; only
      `devsandbox/<project>/staging` is advanced.
- [ ] `security.allow_push` is `false` unless you have an explicit review
      process.
- [ ] The Docker endpoint is not reachable by agent/validator containers.
- [ ] `security.require_pinned_images=true` in production; agent, validator,
      and egress-proxy images are referenced by digest. See
      [images.md](images.md).
- [ ] If allowlist egress is enabled, `security.allowlist_hosts` contains only
      the required hosts and the proxy image is pinned. The proxy is an
      HTTP/HTTPS application proxy, not a per-packet firewall.
- [ ] The data root is on a dedicated filesystem with free-space monitoring
      (`limits.disk_min_free_mb`).
- [ ] PostgreSQL is not exposed beyond loopback or a private network.
- [ ] The API token is generated with `openssl rand -hex 32` and rotated
      deliberately through `api.additional_tokens`.
- [ ] Remote API access is behind TLS and a proxy that preserves the bearer
      token; the upstream remains loopback/private and proxy access logs do not
      contain `Authorization`.
- [ ] Expensive-endpoint rate limiting is verified (`429` + `Retry-After`). If
      the API runs multiple processes, ingress rate limiting is configured too.
- [ ] If CI repair is enabled, the GitHub webhook secret is configured, the
      public ingress forwards only `/v1/ci/github/webhook` with the raw body
      and signature headers, and `ci_fix.allowed_repositories` is narrow. See
      [ci-fix.md](ci-fix.md).
- [ ] Database backups are scheduled (systemd timer or cron), verified with
      `--require-manifest`, shipped off-host together with their `.json`
      sidecars, and a restore rehearsal has succeeded recently. Per-project
      bare mirrors under `<data_root>/repos` are covered too. See
      [db.md](db.md#scheduled-backups-and-restore-rehearsals).
- [ ] You have run `scripts/check-all.sh` and the drills in
      [drills.md](drills.md) on the deployment host.

## 8. Related documents

- [security-review.md](security-review.md) — threat model, findings, residual
  risks.
- [ci-fix.md](ci-fix.md) — CI repair setup, ingress, operations, and limits.
- [images.md](images.md) — digest pinning and image upgrades.
- [sandbox.md](sandbox.md) — container isolation and network policy.
- [drills.md](drills.md) — Docker/PostgreSQL/disk failure drills.
