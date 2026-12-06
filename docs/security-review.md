# Security review (plan 11)

**Review date:** 2026-11-07
**Scope:** the DevSandbox MVP: spec intake, planner output, agent containers,
Git integration, validation, API/CLI reads, and reporting.

This document records the threat model, the hardening changes made during plan
11, the test evidence, and the residual risks that remain accepted for the MVP.

## 1. Threat model

### Assets

- The host running the orchestrator and the Docker daemon.
- Host files outside `<data_root>` (SSH keys, cloud credentials, browser data).
- Model/provider API keys and any other configured secrets.
- The canonical bare repository and the `main` branch.
- Audit history: database rows, event log, reports, and Git history.
- Availability of the host (CPU, memory, pids, disk, log volume).

### Trust boundaries

| Boundary | Trusted? | Notes |
|---|---|---|
| Orchestrator process / Docker daemon | trusted | Daemon access is effectively host-root. |
| Agent container | **untrusted** | Runs arbitrary code supplied by the model/agent. |
| Agent workspace (`<data_root>/workspaces/...`) | **untrusted** | Agent can edit files and `.git`. |
| Project spec / planner output | **untrusted input** | May request elevated network/resources. |
| API client | authenticated, not trusted for policy | Can read logs/reports but cannot change policy. |
| PostgreSQL | trusted | Contains audit data; access is host-local. |
| LLM provider | external | Receives prompts/context when network is enabled. |

### Attacker capabilities considered

1. Prompt-injected agent that writes malicious files, Git config, hooks,
   symlinks, submodules, or huge diffs.
2. Agent code that attempts container escape, host file reads, Docker socket
   access, metadata-service access, or host-loopback access.
3. Agent code that tries to exhaust pids, memory, disk, or log volume.
4. Spec/planner content that requests `network: full`, more CPU/memory, or a
   push/main merge.
5. A caller of the log/artifact API supplying traversal paths or symlinks.
6. Secrets accidentally printed by the agent or embedded in a spec.

## 2. Findings and mitigations

| # | Severity | Finding | Status | Mitigation / evidence |
|---|---|---|---|---|
| F1 | High | Workspace-local `.git/config` could execute host commands via `core.fsmonitor`, `core.sshCommand`, `core.hooksPath`, filters, external diff, credential helpers, `include`/`includeIf`, transport redirection (`url.*.insteadOf`), `protocol.*.allow`, HTTP proxy settings, or a huge/symlinked config file. | **Fixed** | `GitManagerImpl._reject_dangerous_git_config` runs before any git command. `[core]` is allowlisted; command-like key names are denied in every section; command/transport namespaces (`include`/`includeIf`, `filter`, `diff`, `credential`, `url`, `protocol`, `http`, `remote`, `submodule`, `gpg`, `pager`, `browser`, `alias`, `extensions`) are denied wholesale; boolean (`key` without `=`) and deprecated `[section.subsection]` forms are normalized. Tests: `tests/security/test_git_hostile.py::test_hostile_git_config_is_rejected`. |
| F2 | High | Default `security.allow_network_default` was `True`, contrary to the authoritative default (off). | **Fixed** | Default is now `False`; `effective_network` narrows `full` to `none`. Tests: `test_network_defaults_to_off`, `test_network_can_only_be_narrowed_by_policy`. |
| F3 | High | Orchestrator requires Docker daemon access; a compromised orchestrator is host-root equivalent. | **Accepted / mitigated by deployment** | Documented residual risk. Deploy on a dedicated host/VM, use rootless Docker (recommended) or a constrained socket proxy, and never expose the daemon to the agent container. Recipes: [`deployment.md`](deployment.md), [`docker/socket-proxy/compose.yaml`](../docker/socket-proxy/compose.yaml). |
| F4 | High | Agent container is untrusted and may attempt escapes. | **Mitigated** | `--privileged` never set, `cap_drop: ALL`, `no-new-privileges`, read-only rootfs, non-root uid 1000, pids/memory/CPU limits, `network_mode=none` by default, only the workspace bind-mounted, no Docker socket. Tests: `tests/security/test_container_isolation.py`. |
| F5 | Medium | Secrets injected as container env are visible to anyone who can run `docker inspect`. | **Fixed (file-based injection)** | Secrets are written to a private `0700` host directory and bind-mounted read-only at `/run/secrets`; a wrapper exports them before `exec`. Values are never in the command, labels, logs, reports, workspace, or container environment. Set `security.secret_dir` to a host tmpfs to keep the files in memory. Tests: `tests/security/test_secrets.py::test_secret_is_not_visible_through_docker_inspect`. |
| F6 | Medium | `disk_mb` is a policy field but no per-container/per-workspace disk quota is enforced; workspace is a bind mount. | **Accepted / follow-up** | Scheduler enforces `disk_min_free_mb`; validation caps changed files/diff lines; log output is capped. For multi-tenant use, add project quotas or an overlay/XFS project quota. Test evidence: `test_log_flood_is_capped`; disk-fill is documented, not claimed contained. |
| F7 | Medium | Agent hooks in an untrusted workspace could run on the host. | **Mitigated** | Every Git subprocess uses `core.hooksPath=/dev/null`; executable non-sample hooks are rejected. Tests: `test_executable_hook_is_rejected_and_never_runs`. |
| F8 | Medium | Symlink escapes, `.gitmodules`, and `.git/**` edits could smuggle host content or rewrite history. | **Mitigated** | `_reject_dangerous_content` rejects symlinks resolving outside the workspace, `.gitmodules`, and `.git/**`. Tests: `test_symlink_escape_is_rejected`, `test_submodule_metadata_is_rejected`. |
| F9 | Medium | Agent could push to a remote or merge into `main` if policy were derivable from the spec. | **Mitigated** | Policy comes only from settings; push is denied by default and refuses `main` and non-`devsandbox/` branches; integration is staging-only and there is no main-merge code path or setting. Tests: `test_push_is_denied_by_default`, `test_push_never_allows_main_even_when_enabled`, `test_settings_rejects_removed_main_merge_setting`. |
| F10 | Medium | Log/artifact API path traversal or symlink read. | **Mitigated** | `_log_path` resolves and confines reads to `<data_root>/logs` or `<data_root>/workspaces`; byte/line caps and redaction are applied. Tests: `tests/security/test_path_traversal.py`. |
| F11 | Medium | Fork bomb / memory hog / log flood. | **Mitigated** | pids limit, memory limit + OOM detection, and capped logs with a truncation marker. Tests: `tests/security/test_resource_abuse.py`. |
| F12 | Medium | Secret literals embedded in a project spec. | **Mitigated** | Recursive secret-field guard plus `extra="forbid"` spec models. Test: `test_spec_literal_secret_fields_are_rejected`. |
| F13 | Low | `allowlist` network mode could widen access if implemented as a fallback. | **Fixed** | Allowlist mode runs the attempt on a per-attempt internal Docker network whose only reachable service is a non-root, read-only egress proxy. Hosts are intersected with `security.allowlist_hosts`; an empty ceiling denies all traffic. The proxy rejects unlisted hosts and DNS names resolving to loopback/private/link-local addresses. Tests: `tests/security/test_allowlist.py` (allowed host succeeds, unlisted host gets 403, direct egress fails), `tests/unit/test_config_policy.py`, `tests/unit/test_sandbox.py`. |
| F14 | Low | Unlisted container images could be used. | **Mitigated** | `allowed_images` is checked before any Docker call. Test: `test_sandbox_rejects_unlisted_image_before_docker`. |
| F15 | Low | LLM provider egress can exfiltrate context or secrets if enabled. | **Mitigated by allowlist / accepted for full** | Network is off by default. Prefer `network.mode=allowlist` with the provider host in `security.allowlist_hosts` and a scoped key; `full` remains an accepted residual risk. |
| F16 | Low | Log capture could silently lose output from fast containers (observability, not confidentiality). | **Fixed** | The sandbox attaches to the log socket before starting the container. Unit/integration coverage: `tests/unit/test_sandbox.py`, `tests/integration/test_sandbox_manager.py::test_run_echo_captures_logs`. |
| F17 | Medium | A single huge blob bypassed the diff-line cap (binary content has no lines) and could bloat the canonical mirror, integration worktree, and reports. | **Fixed** | `collect_changes` scans every object introduced by the attempt and rejects blobs above `git.max_blob_bytes` (default 10 MiB) with `GitChangeLimitError`, before integration. The scan also covers blobs added and later deleted in the same range. The orchestrator classifies it as a retryable `size_limit` failure, not an infra error. Tests: `tests/security/test_git_hostile.py` (oversized, intermediate, boundary, pre-existing rename), `tests/unit/test_orchestrator_failures.py::test_change_limit_is_a_retryable_size_failure`. |
| F18 | Medium | A rename was parsed from `git diff --name-status` as one mangled `old<TAB>new` path, so renaming a file into `.github/workflows/` (or another restricted/protected path) could evade path checks. | **Fixed** | Name-status is now read NUL-delimited (`-z`) and a rename contributes both paths. Non-UTF-8 or tab/newline-containing names can no longer be mis-split. Test: `tests/security/test_git_hostile.py::test_rename_into_restricted_path_is_detected`. |
| F19 | Low | A registered secret could survive redaction when it appeared in a mapping key or in a `bytes`/`set` container, and a short secret could rewrite the literal `[REDACTED]` marker emitted for a longer one. Common GitLab, Slack, Google, Hugging Face, npm, and JWT credential formats were not recognised. | **Fixed** | The redactor now scrubs mapping keys and supports `bytes`, `set`, and `frozenset`; all replacements use an internal placeholder restored once at the end; common token formats are matched. Seeded fuzz tests exercise nested payloads and overlapping secrets, and static canary checks cover prompts, logs, event payloads, and all report renderers. Tests: `tests/unit/test_redaction_fuzz.py`, `tests/security/test_redaction_canaries.py`, `tests/integration/test_reporting_golden.py::test_report_redacts_secrets_and_is_read_only`, `tests/e2e/test_e2e_canary.py`. |
| F20 | Medium | The API is an administrative interface with a static bearer token; exposing it over plaintext or without rotation guidance risks credential interception and long-lived tokens. | **Mitigated** | Loopback binding remains the default. [deployment.md](deployment.md#6-api-exposure-tls-and-token-rotation) provides a TLS reverse-proxy recipe, proxy logging requirements, and a primary-plus-rotation token overlap; `api.additional_tokens` accepts old tokens during rotation. Auth failures are `401` with `WWW-Authenticate: Bearer` and never consume rate-limit buckets; expensive endpoints return `429` with `Retry-After: 60`. Tests: `tests/integration/test_api.py::test_auth_failures_are_401_without_echoing_the_token`, `test_token_rotation_accepts_primary_and_old_tokens`, `test_rate_limit_blocks_expensive_requests_and_sets_retry_after`, `test_rate_limit_is_per_token_and_never_consumed_by_auth_failures`, `tests/unit/test_api_auth.py`. |

| F21 | Medium | Optional PR creation could send a provider token to a hostile remote or leak it into a logged API error. | **Mitigated** | PR/MR creation is off by default and requires `security.allow_push`. Auto-detection only recognises `github.com`/`gitlab.com`; self-hosted instances must set `provider` and `api_base` explicitly, HTTP is loopback-only, embedded URL credentials are rejected, redirects are not followed, the token is sent only in the provider header, and provider error details pass through the process redactor. Tests: `tests/unit/test_pullrequests.py`. |
| F22 | High | Autonomous CI repair accepts attacker-influenced webhook payloads and CI logs, then feeds a repair agent and later pushes a branch that runs repository CI. Failures could forge a repair, inject a prompt, leak a token, loop on DevSandbox branches, or write `main`. | **Mitigated** | The webhook is HMAC-authenticated over the raw body; only `workflow_run/completed` failure conclusions on allowlisted default-branch repositories are accepted. Fork and `devsandbox/*` runs are skipped; delivery/run/fingerprint dedupe and hourly/per-commit budgets bound cost. Logs are redacted, bounded, rejected if compressed, fetched with a one-hop HTTPS allowlist and no cross-host `Authorization`, and labelled untrusted data in the prompt. The CI/PR tokens are host-side only; `.github/workflows/**` and `.devsandbox/**` are restricted paths. Repairs open draft PRs, exact staging SHA correlation is required for verification, continuation depth is capped at one, and there is no `main`-merge path. Tests: `tests/unit/test_cifix_security.py`, `tests/unit/test_cifix_github.py`, `tests/unit/test_cifix_webhook.py`, `tests/integration/test_ci_fix_api.py`, `tests/integration/test_cifix_service.py`, `tests/integration/test_cifix_e2e.py`. See [ci-fix.md](ci-fix.md). |

No unresolved **high-severity** findings remain. F3/F5/F6/F15 are accepted MVP
residual risks and are called out below.

## 3. Container hardening checklist

Verified by `tests/security/test_container_isolation.py` against a real Docker
daemon:

- not privileged; `CapDrop=["ALL"]`; `no-new-privileges`;
- read-only root filesystem (`ReadonlyRootfs=true`);
- non-root user (`uid=1000`);
- pids limit present;
- `NetworkMode=none` for the default policy; allowlist attempts use a
  per-attempt internal network whose only reachable service is the egress
  proxy;
- only the attempt workspace is mounted; no `/var/run`, no `docker.sock`;
- host file reads, Docker socket access, metadata/loopback connections, and
  writes outside `/workspace` fail from inside the container.

## 4. Secrets handling

- Agent secrets live as `SecretStr` and are written to a private, `0700`
  per-attempt directory that is bind-mounted read-only at `/run/secrets`.
  A wrapper exports each file into the process environment before `exec`; the
  values are never in the container command, environment, or labels, so they
  are not visible through `docker inspect`. The directory is removed after the
  attempt. Set `security.secret_dir` to a host tmpfs to keep files in memory.
- All container output passes through `common.redaction.redact()`; registered
  provider secrets and common token formats are replaced with `[REDACTED]`.
  Mapping keys and nested `bytes`/`set` values are scrubbed too.
- API log reads redact again at the boundary.
- Validation/report/git/DB persist only redacted or agent-independent data.
- `tests/security/test_secrets.py` covers known-pattern canaries and arbitrary
  registered secrets, and confirms the canary is absent from logs and the
  workspace.
- `tests/unit/test_redaction_fuzz.py` runs seeded randomized payloads and
  overlapping secrets; `tests/security/test_redaction_canaries.py` checks
  prompts, logs, and event rows; `tests/e2e/test_e2e_canary.py` runs a real
  container whose agent prints a registered secret and then scans the database,
  data root, reports, and every project Git history (`git log -p --all`).

## 5. Residual risks (accepted for MVP)

| Risk | Why accepted | Recommended next step |
|---|---|---|
| Docker daemon access is host-root equivalent. | The orchestrator must create/attach/kill containers. | Dedicated host/VM, rootless Docker (recommended), or a constrained socket proxy; see [deployment.md](deployment.md). A socket proxy alone does not contain a compromised orchestrator because container creation remains available. |
| Secrets visible in `docker inspect` env. | **Fixed** for the agent path by file-based injection. | Use `security.secret_dir` on a host tmpfs if the secret files must not touch disk; daemon access remains host-root-equivalent (F3). |
| No per-workspace disk quota. | Bind mounts inherit host disk; quotas are host/filesystem-specific. | XFS project quotas, overlay upperdir quota, or a per-project volume. |
| LLM provider egress. | Real agents need provider access when enabled. | Prefer `network.mode=allowlist` with a scoped provider host and a scoped key; keep `allow_network_default=false` otherwise. The allowlist proxy is an application-layer control, not a per-packet firewall. |
| Allowlist proxy is an HTTP/HTTPS application proxy. | It cannot police non-HTTP protocols, and a compromised proxy process could be used as a general egress point by the agent. | Run the proxy non-root/read-only with `cap_drop=ALL`; pin its image by digest; use a per-container firewall or network policy if non-HTTP egress must be controlled. |
| Main-branch merge path absent. | MVP only advances `devsandbox/<project>/staging`. | Add an explicit, policy-gated merge path if required. |
| CI logs may not reproduce the real failure, and a repair branch runs repository CI. | Local validation is necessary but cannot emulate matrices, services, secrets, or custom runners. | Use a CI-parity validator image, keep repair PRs draft until the repository CI passes, and scope/disable repository secrets for `devsandbox/*` branches. See [ci-fix.md](ci-fix.md). |
| Circuit-breaker fields are not enforced yet. | The hourly/per-commit caps and one-continuation depth already bound automatic work in the first release. | Implement consecutive-failure cooldown and alerts before relying on unattended high-volume repair. |

## 6. How to run the security suite

```bash
# static policy / git / traversal checks (no Docker required)
python3 -m pytest -q tests/security

# real container isolation, secrets, pids/OOM, log cap
DEVSANDBOX_E2E=1 python3 -m pytest -q tests/security \
  tests/security/test_container_isolation.py \
  tests/security/test_secrets.py \
  tests/security/test_resource_abuse.py
```

The Docker-gated tests skip cleanly when `DEVSANDBOX_E2E` is unset or the
`devsandbox/validator:latest` image is unavailable.
