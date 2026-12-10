# Web UI

DevSandbox serves a browser UI at **`http://<api-host>:<port>/ui/`** (the root
`/` redirects there). It is a static, dependency-free single-page application
shipped inside the Python package; the API remains the only source of truth.

```bash
export DEVSANDBOX_API_TOKEN="$(openssl rand -hex 32)"
devsandbox serve
# open http://127.0.0.1:8000/ui/
```

Sign in with the same bearer token you pass to the CLI and `curl`. The token is
stored in the browser (session storage by default, local storage when you tick
"Keep me signed in") and sent as an `Authorization` header to this origin.

## Why a static UI inside the API process

- **No second server or build toolchain.** `src/devsandbox/web/static/` contains
  plain ES modules and CSS; there is no Node dependency, bundler, or artifact to
  publish. `pip install devsandbox` ships the UI with the wheel.
- **No CORS surface.** The UI and `/v1` share an origin, so the bearer token never
  crosses an origin boundary and the API's "no CORS middleware" stance holds.
- **No duplicated policy.** Every read and write calls the existing `/v1`
  routes; the UI cannot bypass authentication, state-machine rules, rate limits,
  or redaction. It is a client, exactly like the CLI.

## Views

| View | What it does |
| --- | --- |
| Sign-in | validates the token against `GET /v1/projects` before storing it |
| Projects | filterable project list with status, mode, task progress, and repository |
| New project | submit a spec (YAML) with an optional repository override |
| Project overview | task counts, metadata, branches, delivery/PR action, mode switch, recent tasks and events |
| Tasks | live task board (SSE) with status filters; open a task drawer |
| Task drawer | attempts, validation evidence, failure detail, per-attempt logs (live or snapshot), and pause/resume/cancel/retry |
| Plans | plan versions with status, warnings, and the current version |
| Plan detail | rationale, assumptions, risks, task graph, issues, diff, raw markdown, approve or reject |
| Events | append-only audit trail with a live tail, free-text filter, and payload details |
| Report | deterministic summary: counts, costs, test evidence, integrations, outstanding work, and Markdown/HTML/PDF/JSON downloads |
| System | engine and pressure state, host resources, data-root storage by category, and preview/apply garbage collection |

Rejecting a plan leaves the project in `AWAITING_APPROVAL`; the Plans tab then
offers **Generate new version**, which is the supported replan path.

The System page polls `/v1/system/status` and `/v1/system/storage` every five
seconds while it is visible. **Run GC** asks for confirmation first; **Preview
cleanup** calls the same endpoint with `dry_run=true` and reports what it would
delete.

## Security properties

| Concern | Behaviour |
| --- | --- |
| Authentication | the static assets are public but contain no project data; every `/v1` call requires the bearer token |
| Token placement | `Authorization` header only — never a query string, fragment, log, or referrer |
| Transport | same loopback/TLS expectations as the API; see [deployment.md](deployment.md#6-api-exposure-tls-and-token-rotation) |
| CSP | `default-src 'self'`, no inline script/style, `connect-src 'self'`, `frame-ancestors 'none'` |
| Other headers | `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`, `Cross-Origin-Opener-Policy: same-origin` |
| Rendering | API data is inserted as text nodes; the UI never assigns server-provided HTML |
| Live updates | server-sent events are read with `fetch()` so the token stays in a header (native `EventSource` cannot send one) |

## Source layout

| Path | Contents |
| --- | --- |
| `web/__init__.py` | static mount, CSP/security headers |
| `web/static/index.html` | document shell (no inline script or style) |
| `web/static/styles.css` | design system and layout |
| `web/static/js/app.mjs` | session, app shell, hash router |
| `web/static/js/lib.mjs` | DOM helpers, API client, SSE reader, dialogs, formatting |
| `web/static/js/views/` | page modules (projects, project tabs, plans, events, report, system) |
| `web/static/js/components/` | reusable widgets (task drawer) |

Task updates arrive over `GET /v1/projects/<id>/tasks/stream` and are applied
in place; attempt logs use the resumable `offset` contract of
`GET /v1/tasks/<id>/attempts/<n>/logs/stream`. The drawer reconnects with
exponential backoff and falls back to a bounded snapshot when "Follow live" is
off.

The router uses plain hash routes (`#/`, `#/projects/<id>/<tab>`,
`#/plans/<id>`, `#/system`), so deep links keep working when the app is served
from a subpath and no server-side fallback route is needed.

## Development

Edit files under `src/devsandbox/web/static/` and reload the page. There is no
build step. `tests/unit/test_web_ui.py` checks asset integrity, the strict-CSP
invariants, static serving, and (when Node is installed) that every module
parses. `tests/integration/test_api.py` asserts that serving the UI does not
relax `/v1` authentication.

To exercise the UI against a live server without running tasks:

```bash
DEVSANDBOX_API_TOKEN=dev-token DEVSANDBOX_DATA_ROOT="$PWD/.devsandbox" \
  devsandbox serve --no-engine
```

The engine only runs under plain `devsandbox serve`, so the dashboard is fully
usable with `--no-engine` for reviewing existing state.
