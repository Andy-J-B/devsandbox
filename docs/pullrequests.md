# Pull/merge requests

> Status: implemented for GitHub and GitLab. PR creation is opt-in, runs only
> after a successful staging push, and never merges.

DevSandbox can open one pull request (GitHub) or merge request (GitLab) for a
project's `devsandbox/<project>/staging` branch after an integrated task is
pushed. It never targets, merges, or force-updates `main`; a human reviews and
merges the PR.

## Policy and configuration

Both gates must be enabled. They are operator settings only — a project spec
cannot turn either on.

```toml
# devsandbox.toml
[security]
allow_push = true

[pull_requests]
enabled = true
provider = "auto"          # auto | github | gitlab
token_ref = "github_token" # env var, [secrets.<name>], or a 0600 file
# api_base = "https://ghe.example/api/v3"   # self-hosted only
# base_branch = "main"
draft = false
title_template = "DevSandbox: {project_name}"
timeout_seconds = 30

[secrets.github_token]
env_var = "DEVSANDBOX_GITHUB_TOKEN"
```

Environment equivalents use the usual nested form, for example
`DEVSANDBOX_PULL_REQUESTS__ENABLED=true` and
`DEVSANDBOX_PULL_REQUESTS__TOKEN_REF=github_token`.

- `enabled` requires `security.allow_push = true`; startup rejects the
  combination otherwise.
- `token_ref` is required when enabled and resolves through the normal secret
  provider. The token is registered with the redactor, sent only as an
  `Authorization: Bearer` / `PRIVATE-TOKEN` header to the provider API, and is
  never written to config, events, reports, prompts, or logs. Use the narrowest
  scope that can create PRs/MRs: a GitHub fine-grained token with **Pull
  requests: write** (or classic `repo` where required), or a GitLab token with
  `api` scope. Push credentials are separate host-side Git configuration.
- `provider = "auto"` detects only `github.com` and `gitlab.com` (and their
  subdomains). Self-hosted instances must set `provider` **and** `api_base`
  explicitly; DevSandbox never derives an API host from a spec-controlled
  remote, because that would let a hostile spec receive the token. An unknown
  host is skipped, never guessed.
- `api_base` must be HTTPS except for loopback development. Credentials in the
  URL are rejected.
- `title_template` may only use `{project_name}`, `{project_id}`,
  `{head_branch}`, and `{base_branch}`. The body is generated deterministically
  from those fields plus the staging commit; no agent-authored text is
  published.

## Behaviour

1. After integration, the orchestrator pushes the staging branch when
   `security.allow_push` is set.
2. Only if the push succeeded and `pull_requests.enabled` is set, it looks for
   an open PR/MR whose source branch is the staging branch.
3. If none exists, it creates one against the project's `base_branch` when
   set (CI repair records the failing run's base), then the configured
   `pull_requests.base_branch`, then `main`. Repeated calls — one per
   integrated task, or after a restart — return the existing PR instead of
   creating duplicates.
4. The attempt records a `pull_request.finished` audit event with
   `status` (`created`, `existing`, `skipped`, or `error`), provider, number,
   URL, source/target branch, and a redacted detail. A PR failure, timeout, or
   missing token never fails the already-validated task.
5. A later integration retries push and PR creation; the existing-branch lookup
   makes that idempotent.

### Draft and ready-for-review

`pull_requests.draft=true` creates every PR/MR as a draft (GitHub
`draft: true`; GitLab `Draft:` title prefix). A draft never merges
automatically. `PullRequestService.mark_ready(spec, number)` clears the draft
flag only after independent remote-CI verification:

- GitHub: `PATCH /repos/{owner}/{repo}/pulls/{number}` with `{"draft": false}`.
- GitLab: `PUT /projects/{path}/merge_requests/{iid}` with the title's
  `Draft:`/`WIP:` prefix removed.

Both operations use the same policy gates, provider detection, and secret
resolution as creation; failures are returned (redacted) and never merge.
After a CI repair passes remote verification, `PullRequestService.comment(spec,
number, body)` posts a deterministic, redacted comment with the original and
verification run URLs (GitHub issue comment, GitLab MR note).

Operators can trigger the same idempotent path explicitly:

```bash
devsandbox open-pr PROJECT_ID
# or: POST /v1/projects/PROJECT_ID/pull-request
```

## Providers

| Provider | Auth header | Find open | Create |
| --- | --- | --- | --- |
| GitHub | `Authorization: Bearer` | `GET /repos/{owner}/{repo}/pulls?head=owner:branch&state=open` | `POST /repos/{owner}/{repo}/pulls` |
| GitLab | `PRIVATE-TOKEN` | `GET /projects/{url-encoded-path}/merge_requests?source_branch=...&state=opened` | `POST /projects/{path}/merge_requests` |

GitLab paths include nested groups (`group/sub/repo`); the path is URL-encoded
as a single project id. GitHub draft PRs use `draft: true`; GitLab drafts use a
`Draft:` title prefix.

## Security properties

- The token is resolved only when a PR is actually attempted (never at
  startup), registered with the redactor, and never included in a
  `PullRequestResult`, event, or log.
- HTTP redirects are not followed, so a provider cannot redirect the token to
  another host.
- Provider errors are bounded and passed through the process redactor before
  they reach the audit event.
- The module has no Docker or git credentials: it speaks HTTPS to the provider
  API only. Push credentials remain a separate host-side git concern.
- The target branch defaults to the project main branch; DevSandbox itself only
  ever writes staging/attempt branches.

## Testing

- `tests/unit/test_pullrequests.py` covers remote-URL parsing, auto-detection,
  policy skips, both provider request shapes, idempotent existing-PR handling,
  422/400 create races, draft handling, and token redaction (MockTransport, no
  network).
- `tests/integration/test_orchestrator_engine.py` covers wiring after a
  successful/failed push and the non-fatal error path.

## Out of scope

Merging the PR, approving reviews, branch protection changes, and pushing to
`main`.
