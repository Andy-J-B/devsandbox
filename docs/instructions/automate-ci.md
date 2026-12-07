# Automate CI repair locally with Docker Desktop

This walkthrough gets the autonomous CI repair feature working on a local Mac
using Docker Desktop, PostgreSQL, and a GitHub fine-grained token. It uses
`devsandbox ci scan` instead of a public webhook, so nothing needs to be exposed
to the internet.

You will run:

- the **DevSandbox orchestrator** on macOS in a Python virtual environment;
- **PostgreSQL** in Docker Desktop;
- **agent and validator containers** on demand through Docker Desktop;
- **no webhook or tunnel** — `devsandbox ci scan` is the trigger.

Run every command from the repository root
(`/Users/Andy_1/dev/code/programs/GitHub/devsandbox`). `devsandbox.toml` is
loaded from the current directory.

For the feature design and security model, see [CI repair](../ci-fix.md). For
all settings, see [configuration](../config.md).

---

## 1. Install Docker Desktop

1. Download Docker Desktop for Mac from
   <https://www.docker.com/products/docker-desktop/>. Choose **Apple Silicon**
   or **Intel** for your Mac.
2. Open the `.dmg`, drag **Docker** to **Applications**, and launch it.
3. Accept the service agreement and finish onboarding. Signing in is optional.
4. Open **Settings → Resources** and give it at least:
   - 4 CPUs
   - 8 GB memory
   - 60 GB disk
5. Make sure `/Users` is shared with Docker. This is the default on current
   Docker Desktop.
6. Verify:

```bash
docker version
docker compose version
docker run --rm hello-world
```

If `docker` is not found, open Docker Desktop once, then restart the terminal.

---

## 2. Get the branch and Python environment

```bash
cd /Users/Andy_1/dev/code/programs/GitHub/devsandbox
git switch feat/autonomous-ci-fix
git status
```

The CI-repair code is on this branch, not `main`.

Install Python 3.12 and `jq` if needed:

```bash
brew install python@3.12 jq
```

Create the virtual environment and install DevSandbox:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

Verify:

```bash
devsandbox --help
```

---

## 3. Start PostgreSQL in Docker

Check whether port 5432 is already in use:

```bash
lsof -nP -iTCP:5432 -sTCP:LISTEN
```

If nothing is listening:

```bash
docker compose -f docker/compose.yaml up -d postgres
docker compose -f docker/compose.yaml ps
```

Wait until the health status is `healthy`:

```bash
docker compose -f docker/compose.yaml ps postgres
```

If port 5432 is already occupied and you do not want to stop that service, run
a dedicated PostgreSQL on 5433 instead:

```bash
docker run -d --name devsandbox-postgres \
  -e POSTGRES_USER=devsandbox \
  -e POSTGRES_PASSWORD=devsandbox \
  -e POSTGRES_DB=devsandbox \
  -p 127.0.0.1:5433:5432 \
  postgres:16
```

Then use port `5433` in the database URL below. If you use this fallback, shut
it down later with `docker rm -f devsandbox-postgres`.

---

## 4. Build the sandbox images

These are the supporting containers DevSandbox launches per task.

```bash
docker/agent-base/build.sh
docker build -t devsandbox/validator:latest docker/validator-base
```

The agent build runs a smoke test and can take several minutes.

### Build a validator image with this repository's dependencies

The stock validator has `pytest`, `ruff`, and Node, but not this project's
dependencies. CI repair validation would otherwise fail with missing imports.
Build a repository-specific validator:

```bash
mkdir -p ~/.config/devsandbox

cat > ~/.config/devsandbox/validator-devsandbox.Dockerfile <<'EOF'
FROM devsandbox/validator:latest
USER root
COPY pyproject.toml README.md /tmp/project/
COPY src /tmp/project/src
RUN pip install --no-cache-dir "/tmp/project[dev]" \
    && pip uninstall -y devsandbox
USER agent
EOF

docker build \
  -f ~/.config/devsandbox/validator-devsandbox.Dockerfile \
  -t devsandbox/validator-devsandbox:latest \
  .
```

Rebuild this image whenever `pyproject.toml` or dependency inputs change.

---

## 5. Store the GitHub token and secrets

The fine-grained token must have repository access only to
`Andy-J-B/devsandbox` and these permissions:

| Permission | Access |
|---|---|
| Actions | Read-only |
| Checks | Read-only |
| Contents | **Read and write** |
| Issues | **Read and write** |
| Metadata | Read-only |
| Pull requests | **Read and write** |

`Contents: write` is for pushing `devsandbox/*`. `Pull requests: write` is for
creating and marking PRs ready. `Issues: write` is for the verification
comment.

Store the token as a `0600` file:

```bash
mkdir -p ~/.config/devsandbox/secrets
chmod 700 ~/.config/devsandbox/secrets

# Put the token on the clipboard, then:
pbpaste | tr -d '\r\n' > ~/.config/devsandbox/secrets/github_token
chmod 600 ~/.config/devsandbox/secrets/github_token

openssl rand -hex 32 > ~/.config/devsandbox/secrets/github_webhook
chmod 600 ~/.config/devsandbox/secrets/github_webhook

openssl rand -hex 32 > ~/.config/devsandbox/secrets/api_token
chmod 600 ~/.config/devsandbox/secrets/api_token
```

Verify the token can read the private repository:

```bash
TOKEN="$(cat ~/.config/devsandbox/secrets/github_token)"

curl -fsS \
  -H "Authorization: Bearer $TOKEN" \
  -H "Accept: application/vnd.github+json" \
  https://api.github.com/repos/Andy-J-B/devsandbox \
  | jq '{full_name, private, default_branch, permissions}'

curl -fsS \
  -H "Authorization: Bearer $TOKEN" \
  -H "Accept: application/vnd.github+json" \
  "https://api.github.com/repos/Andy-J-B/devsandbox/actions/runs?per_page=1" \
  | jq '.workflow_runs[0] | {id, name, event, head_branch, conclusion}'
```

The webhook secret is required by settings validation even though this setup
uses `ci scan`. You do not need to register a GitHub webhook.

---

## 6. Create `devsandbox.toml`

Keep the local configuration out of git:

```bash
cd /Users/Andy_1/dev/code/programs/GitHub/devsandbox
printf '\ndevsandbox.toml\n' >> .git/info/exclude
```

Create `devsandbox.toml`:

```toml
data_root = "/Users/Andy_1/dev/code/programs/GitHub/devsandbox/.devsandbox"
database_url = "postgresql+asyncpg://devsandbox:devsandbox@localhost:5432/devsandbox"

[api]
run_engine = true

[agent]
default_model = "ollama/qwen3:8b"
base_url = "http://host.docker.internal:11434/v1"

[security]
allow_push = true
allow_network_default = true

[validation]
image = "devsandbox/validator-devsandbox:latest"

[pull_requests]
enabled = true
provider = "github"
token_ref = "github_token"

[ci_fix]
enabled = true
allowed_repositories = ["Andy-J-B/devsandbox"]
token_ref = "github_token"
webhook_secret_ref = "github_webhook"
draft_pr = true
mode = "supervised"
dry_run = false

[secrets.github_token]
path = "/Users/Andy_1/.config/devsandbox/secrets/github_token"

[secrets.github_webhook]
path = "/Users/Andy_1/.config/devsandbox/secrets/github_webhook"
```

Notes:

- If you used port `5433` for PostgreSQL, change the database URL.
- `dry_run = false` with `mode = "supervised"` is the safe first setting: a
  scan creates a project and waits for your approval; nothing runs
  automatically.
- If you set `dry_run = true`, the failure row stops at `ready` and is **not**
  retryable. Use dry-run only on a throwaway failure, or skip it and use
  supervised mode.
- `allowed_workflows` is optional. To repair only the main `ci` workflow, add:
  ```toml
  allowed_workflows = ["ci"]
  ```
- `draft_pr` must stay `true`; settings validation rejects `false`.
- `repair_pull_requests`, `allowed_branches`, and
  `default_branch_only = false` are reserved for a later PR-branch mode and are
  rejected at startup.

---

## 7. Start a local model for the agent

This uses Ollama on the Mac host. Quit the Ollama desktop app if it is already
running, then start the server so containers can reach it:

```bash
brew install ollama
OLLAMA_HOST=0.0.0.0:11434 ollama serve
```

Leave that terminal running. In another terminal:

```bash
ollama pull qwen3:8b
curl -sS http://127.0.0.1:11434/v1/models | jq
```

Verify Docker Desktop can reach it:

```bash
docker run --rm curlimages/curl:latest \
  -sS http://host.docker.internal:11434/v1/models
```

If that fails, Ollama is not listening on `0.0.0.0` or Docker Desktop
networking is blocked.

To use a hosted model instead, set `agent.default_model`, `agent.base_url`,
and `agent.secret_ref` for that provider. Keep
`security.allow_network_default = true` for this local setup.

---

## 8. Start DevSandbox

In a new terminal:

```bash
cd /Users/Andy_1/dev/code/programs/GitHub/devsandbox
source .venv/bin/activate

export DEVSANDBOX_API_TOKEN="$(cat ~/.config/devsandbox/secrets/api_token)"
export DEVSANDBOX_GIT_USERNAME=x-access-token
export DEVSANDBOX_GIT_PASSWORD="$(cat ~/.config/devsandbox/secrets/github_token)"

devsandbox init-db
devsandbox serve
```

`init-db` applies the `ci_failures` and `projects.base_branch` migrations.
`serve` starts the API and orchestration engine on `127.0.0.1:8000`.

Check it:

```bash
curl -fsS http://127.0.0.1:8000/healthz
```

In a second terminal, set the same API token:

```bash
cd /Users/Andy_1/dev/code/programs/GitHub/devsandbox
source .venv/bin/activate
export DEVSANDBOX_API_TOKEN="$(cat ~/.config/devsandbox/secrets/api_token)"

devsandbox ci list
```

The CLI uses `DEVSANDBOX_API_TOKEN` to authenticate to the local API.

---

## 9. Scan for failed GitHub workflows

Whenever you want to check for failures:

```bash
devsandbox ci scan \
  --repo Andy-J-B/devsandbox \
  --lookback-minutes 10080
```

That looks back seven days. The server:

1. Fetches recent failed default-branch runs from GitHub.
2. Applies `allowed_repositories`, workflow filters, dedupe, and rate limits.
3. Fetches redacted job logs.
4. With `dry_run = false` and `mode = "supervised"`, creates
   `ci-<failure-id>` and a proposed plan.

Inspect:

```bash
devsandbox ci list
devsandbox ci show <FAILURE_ID>
```

If there is no recent failure, ingest a specific known failed run on `main`:

```bash
devsandbox ci ingest \
  --repo Andy-J-B/devsandbox \
  --run-id <GITHUB_ACTIONS_RUN_ID>
```

Common scan results:

| Result | Meaning |
|---|---|
| `accepted` | Row queued or repair started. |
| `duplicate_run` | Already ingested. |
| `non_default_branch` | Only failures on `main` are accepted. |
| `repository_not_allowed` | Check `allowed_repositories`. |
| `workflow_ignored` / `workflow_not_allowed` | Check workflow filters. |
| `rate_limit_commit` | One repair per commit by default. |
| `intake_disabled` | The server did not load the config or needs a restart. |

### Approve the supervised repair

`ci show` prints the project id (`ci-<failure-id>`). Then:

```bash
devsandbox show-plan ci-<failure-id>
devsandbox approve <PLAN_ID>
devsandbox start ci-<failure-id>
```

Watch it:

```bash
devsandbox status ci-<failure-id> --watch
devsandbox tasks ci-<failure-id>
devsandbox logs <TASK_ID> --attempt 1 --stream agent --tail 100
```

When the project completes, DevSandbox:

1. Pushes `devsandbox/ci-<failure-id>/staging` to GitHub.
2. Opens a draft PR targeting `main`.
3. Waits for GitHub Actions on the exact staging SHA.
4. Marks the PR ready and comments when all runs for that SHA pass.

Scan again later:

```bash
devsandbox ci scan --repo Andy-J-B/devsandbox --lookback-minutes 1440
```

Once you trust the flow, change `mode = "autonomous"` in `devsandbox.toml`
and restart the server. Keep `draft_pr = true`.

---

## 10. Shut everything down

1. Stop DevSandbox with **Ctrl-C** in the `devsandbox serve` terminal. It waits
   briefly for the engine and CI worker to finish.
2. Stop PostgreSQL:
   ```bash
   docker compose -f docker/compose.yaml down
   ```
   If you used the fallback container:
   ```bash
   docker rm -f devsandbox-postgres
   ```
3. Stop Ollama with **Ctrl-C** in its terminal.
4. Quit Docker Desktop:
   ```bash
   osascript -e 'quit app "Docker"'
   ```
   Or quit it from the menu bar.
5. Check for leftover sandbox containers:
   ```bash
   docker ps
   ```
   Agent and validator containers are normally ephemeral. If a crashed run
   left one behind, remove it with `docker rm -f <container>`.

`docker compose down` keeps the PostgreSQL volume and `.devsandbox/` data for
next time. To wipe everything:

```bash
docker compose -f docker/compose.yaml down -v
rm -rf /Users/Andy_1/dev/code/programs/GitHub/devsandbox/.devsandbox
```

That deletes the database and all DevSandbox state.

---

## Limitations for this repository

- **Start with a unit, lint, or test failure.** The validator runs extracted
  commands locally. Failures that require the `integration` job's PostgreSQL
  service, Docker-in-Docker, repository secrets, or custom services will not
  reproduce locally; those repairs will fail validation even though GitHub CI
  is the final gate.
- **All workflows on the staging SHA must pass.** `ci.yml` and `security.yml`
  both run on the repair PR. If `security.yml` is flaky or cannot run on the
  private repository, verification will fail.
- **Branch protection:** allow the token/user to create and update
  `devsandbox/**`. Do not add a ruleset that restricts branch creation for
  those branches.
- **No webhook needed:** `ci scan` is the trigger. A GitHub webhook can be
  added later for real-time intake; see [CI repair](../ci-fix.md#3-github-webhook).

## Troubleshooting

| Symptom | Check |
|---|---|
| `docker: command not found` | Start Docker Desktop, then reopen the terminal. |
| `port is already allocated` on 5432 | Use the 5433 fallback or stop the process using 5432. |
| `devsandbox serve` exits with a settings error | Run from the directory containing `devsandbox.toml`; check secret file permissions (`chmod 600`). |
| `secret file ... is readable by group/other` | Run `chmod 600` on the file. |
| `ci scan` returns `intake_disabled` | Confirm `ci_fix.enabled = true` and restart the server. |
| Clone or push fails | Check `DEVSANDBOX_GIT_USERNAME` / `DEVSANDBOX_GIT_PASSWORD` are exported in the `serve` process; check the token has `Contents: write`. |
| No PR is opened | Check `security.allow_push`, `pull_requests.enabled`, `pull_requests.token_ref`, and branch protection for `devsandbox/**`. |
| PR stays draft | Check that GitHub Actions runs on the repair PR and that every workflow for the exact staging SHA passes. |
| Agent cannot reach the model | Check `OLLAMA_HOST=0.0.0.0:11434`, `host.docker.internal`, and `security.allow_network_default = true`. |
