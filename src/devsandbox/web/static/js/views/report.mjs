/* Project report: deterministic summary, evidence, costs, and downloads. */

import {
  api,
  apiDownload,
  downloadBlob,
  emptyState,
  errorPanel,
  fmtDate,
  fmtDuration,
  fmtMoney,
  fmtNumber,
  h,
  icon,
  loadingBlock,
  replace,
  shortId,
  statusBadge,
  toast,
  toastError,
  titleCase,
} from "../lib.mjs";

function download(project, format, extension) {
  return async (event) => {
    const button = event.currentTarget;
    button.classList.add("is-busy");
    try {
      const blob = await apiDownload(`/projects/${project.id}/report`, {
        query: { format },
      });
      const safeName = project.name.replace(/[^a-z0-9._-]+/gi, "-");
      downloadBlob(blob, `devsandbox-${safeName}-report.${extension}`);
      toast(`Downloaded ${format.toUpperCase()} report`, "ok");
    } catch (error) {
      toastError(error);
    } finally {
      button.classList.remove("is-busy");
    }
  };
}

function stat(label, value, hint) {
  return h(
    "div",
    { class: "stat" },
    h("div", { class: "stat-label", text: label }),
    h("div", { class: "stat-value", text: value }),
    hint ? h("div", { class: "stat-hint", text: hint }) : null,
  );
}

function section(title, body, extra) {
  return h(
    "div",
    { class: "card" },
    h(
      "div",
      { class: "card-head" },
      h("div", { class: "card-title", text: title }),
      extra || null,
    ),
    h("div", { class: "card-body" }, body),
  );
}

function listOrHint(items, emptyText) {
  if (!items || !items.length) return h("div", { class: "hint", text: emptyText });
  return h(
    "ul",
    { class: "list-clean small" },
    items.map((item) => h("li", { text: typeof item === "string" ? item : JSON.stringify(item) })),
  );
}

function headerCard(report) {
  const header = report.header;
  return h(
    "div",
    { class: "card" },
    h("div", { class: "card-head" }, h("div", { class: "card-title", text: "Report" })),
    h(
      "div",
      { class: "card-body" },
      h(
        "dl",
        { class: "kv" },
        h("dt", { text: "Project" }),
        h("dd", {}, header.name, " ", statusBadge(header.status)),
        h("dt", { text: "Mode" }),
        h("dd", { text: titleCase(header.mode) }),
        h("dt", { text: "Plan" }),
        h("dd", {
          class: "mono small",
          text: header.plan_id
            ? `v${header.plan_version ?? "?"} · ${shortId(header.plan_id, 12)}`
            : "—",
        }),
        h("dt", { text: "Branches" }),
        h(
          "dd",
          { class: "mono small" },
          h("span", { class: "chip", text: header.main_branch }),
          " ",
          h("span", { class: "chip", text: header.staging_branch || "—" }),
        ),
        h("dt", { text: "Staging head" }),
        h("dd", { class: "mono small", text: header.staging_head ? shortId(header.staging_head, 12) : "—" }),
        h("dt", { text: "Base commit" }),
        h("dd", { class: "mono small", text: header.base_commit ? shortId(header.base_commit, 12) : "—" }),
        h("dt", { text: "Generated" }),
        h("dd", { class: "muted small", text: fmtDate(header.generated_at) }),
      ),
    ),
  );
}

function taskTable(tasks) {
  if (!tasks.length) {
    return emptyState("No tasks", "The report contains no tasks for this project.");
  }
  return h(
    "div",
    { class: "table-wrap" },
    h(
      "table",
      { class: "table" },
      h(
        "thead",
        {},
        h(
          "tr",
          {},
          h("th", { text: "Task" }),
          h("th", { text: "Status" }),
          h("th", { text: "Attempts" }),
          h("th", { text: "Duration" }),
          h("th", { text: "Checks" }),
          h("th", { text: "Files" }),
        ),
      ),
      h(
        "tbody",
        {},
        tasks.map((task) => {
          const checks = task.attempts.flatMap((attempt) => attempt.checks || []);
          return h(
            "tr",
            {},
            h(
              "td",
              {},
              h(
                "div",
                { class: "cell-title" },
                h("span", { class: "t", text: task.title }),
                h("span", { class: "k", text: task.key }),
              ),
            ),
            h("td", {}, statusBadge(task.status)),
            h("td", { class: "muted small", text: String(task.attempt_count) }),
            h("td", { class: "muted small", text: fmtDuration(task.duration_seconds) }),
            h("td", {
              class: "muted small",
              text: checks.length
                ? `${checks.filter((check) => check.passed).length}/${checks.length} passed`
                : "—",
            }),
            h("td", { class: "muted small", text: String(task.files_changed.length) }),
          );
        }),
      ),
    ),
  );
}

function costTable(buckets) {
  if (!buckets.length) return h("div", { class: "hint", text: "No cost entries recorded." });
  return h(
    "div",
    { class: "table-wrap" },
    h(
      "table",
      { class: "table" },
      h(
        "thead",
        {},
        h(
          "tr",
          {},
          h("th", { text: "Bucket" }),
          h("th", { text: "Infra" }),
          h("th", { text: "Inference" }),
          h("th", { text: "Total" }),
          h("th", { text: "Tokens" }),
          h("th", { text: "Share" }),
        ),
      ),
      h(
        "tbody",
        {},
        buckets.map((bucket) =>
          h(
            "tr",
            {},
            h("td", { text: bucket.label }),
            h("td", { class: "muted small", text: fmtMoney(bucket.infra_usd) }),
            h("td", { class: "muted small", text: fmtMoney(bucket.inference_usd) }),
            h("td", { text: fmtMoney(bucket.total_usd) }),
            h("td", { class: "muted small", text: fmtNumber(bucket.tokens) }),
            h("td", { class: "muted small", text: `${bucket.share_percent.toFixed(1)}%` }),
          ),
        ),
      ),
    ),
  );
}

export function renderReportTab(project) {
  const container = h("div", { class: "grid" }, loadingBlock("Building report…"));
  const rawToggle = h("input", { type: "checkbox" });

  async function load() {
    let report;
    try {
      report = await api(`/projects/${project.id}/report`);
    } catch (error) {
      replace(container, errorPanel(error, { retry: load }));
      return;
    }
    const rawSlot = h("div", {});
    let rawShown = false;
    rawToggle.checked = false;
    rawToggle.onchange = () => {
      if (rawToggle.checked) {
        if (!rawShown) {
          replace(rawSlot, h("pre", { class: "json", text: JSON.stringify(report, null, 2) }));
          rawShown = true;
        }
      } else {
        replace(rawSlot);
      }
    };

    const counts = report.counts;
    const costs = report.costs;
    const outstanding = report.outstanding;
    const warnings = [...(report.warnings || []), ...(outstanding.warnings || [])];
    const failedChecks = report.test_results.filter((result) => result.failed + result.error > 0);
    const hasOutstanding =
      outstanding.unresolved_failures.length ||
      outstanding.blocked_tasks.length ||
      outstanding.suggested_actions.length ||
      warnings.length;

    replace(
      container,
      h(
        "div",
        { class: "card-head plan-toolbar" },
        h(
          "div",
          {},
          h("div", { class: "card-title", text: "Project report" }),
          h("div", {
            class: "hint",
            text: "Deterministic snapshot built from database state and persisted evidence.",
          }),
        ),
        h(
          "div",
          { class: "page-actions" },
          h(
            "button",
            { class: "btn btn-sm", type: "button", onClick: () => load() },
            icon("refresh"),
            "Rebuild",
          ),
          h(
            "button",
            { class: "btn btn-sm", type: "button", onClick: download(project, "markdown", "md") },
            icon("download"),
            "Markdown",
          ),
          h(
            "button",
            { class: "btn btn-sm", type: "button", onClick: download(project, "html", "html") },
            icon("download"),
            "HTML",
          ),
          h(
            "button",
            { class: "btn btn-sm", type: "button", onClick: download(project, "pdf", "pdf") },
            icon("download"),
            "PDF",
          ),
          h(
            "button",
            { class: "btn btn-sm", type: "button", onClick: download(project, "json", "json") },
            icon("download"),
            "JSON",
          ),
        ),
      ),
      h(
        "div",
        { class: "grid grid-4" },
        stat("Completed", `${counts.completed}/${counts.total}`, "validated and integrated"),
        stat("Failed", counts.failed, "needs a replan or retry"),
        stat("Blocked", counts.blocked, "waiting on dependencies"),
        stat("Total cost", fmtMoney(costs.total_usd), `${fmtNumber(costs.tokens)} tokens`),
      ),
      h(
        "div",
        { class: "grid grid-2" },
        headerCard(report),
        h(
          "div",
          { class: "grid" },
          section(
            "Outstanding",
            hasOutstanding
              ? h(
                  "div",
                  { class: "grid" },
                  listOrHint(outstanding.unresolved_failures, "No unresolved failures."),
                  listOrHint(outstanding.blocked_tasks, "No blocked tasks."),
                  listOrHint(outstanding.suggested_actions, "No suggested actions."),
                  listOrHint(warnings, "No warnings."),
                )
              : h("div", { class: "hint", text: "Nothing outstanding." }),
          ),
          section(
            "Costs",
            h(
              "dl",
              { class: "kv" },
              h("dt", { text: "Infra" }),
              h("dd", { text: fmtMoney(costs.infra_usd) }),
              h("dt", { text: "Inference" }),
              h("dd", { text: fmtMoney(costs.inference_usd) }),
              h("dt", { text: "Requests" }),
              h("dd", { text: fmtNumber(costs.requests) }),
              h("dt", { text: "Token budget left" }),
              h("dd", {
                text:
                  costs.budget_tokens_remaining === null
                    ? "unlimited"
                    : fmtNumber(costs.budget_tokens_remaining),
              }),
            ),
          ),
        ),
      ),
      report.test_results.length
        ? section(
            "Test results",
            h(
              "div",
              { class: "table-wrap" },
              h(
                "table",
                { class: "table" },
                h(
                  "thead",
                  {},
                  h(
                    "tr",
                    {},
                    h("th", { text: "Check" }),
                    h("th", { text: "Passed" }),
                    h("th", { text: "Failed" }),
                    h("th", { text: "Errors" }),
                    h("th", { text: "Skipped" }),
                    h("th", { text: "Total" }),
                  ),
                ),
                h(
                  "tbody",
                  {},
                  report.test_results.map((result) =>
                    h(
                      "tr",
                      { class: failedChecks.includes(result) ? "row-warn" : "" },
                      h("td", { class: "mono small", text: result.check }),
                      h("td", { text: String(result.passed) }),
                      h("td", { text: String(result.failed) }),
                      h("td", { text: String(result.error) }),
                      h("td", { text: String(result.skipped) }),
                      h("td", { text: String(result.total) }),
                    ),
                  ),
                ),
              ),
            ),
          )
        : null,
      section(
        "Tasks",
        taskTable(report.tasks),
        h(
          "label",
          { class: "checkbox small" },
          rawToggle,
          h("span", { text: "Raw JSON" }),
        ),
      ),
      report.cost_dashboard.by_kind.length
        ? section("Cost breakdown", costTable(report.cost_dashboard.by_kind))
        : null,
      report.integrations.length
        ? section(
            "Integrations",
            h(
              "div",
              { class: "table-wrap" },
              h(
                "table",
                { class: "table" },
                h(
                  "thead",
                  {},
                  h(
                    "tr",
                    {},
                    h("th", { text: "Task" }),
                    h("th", { text: "Status" }),
                    h("th", { text: "Staging" }),
                    h("th", { text: "Detail" }),
                    h("th", { text: "When" }),
                  ),
                ),
                h(
                  "tbody",
                  {},
                  report.integrations.map((integration) =>
                    h(
                      "tr",
                      {},
                      h("td", { class: "mono small", text: shortId(integration.task_id, 10) }),
                      h("td", {}, statusBadge(integration.status)),
                      h("td", {
                        class: "mono small",
                        text: `${integration.staging_before ? shortId(integration.staging_before, 8) : "—"} → ${
                          integration.staging_after ? shortId(integration.staging_after, 8) : "—"
                        }`,
                      }),
                      h("td", { class: "small muted", text: integration.detail || "—" }),
                      h("td", { class: "small muted nowrap", text: fmtDate(integration.at) }),
                    ),
                  ),
                ),
              ),
            ),
          )
        : null,
      rawSlot,
    );
  }

  void load();
  return container;
}
