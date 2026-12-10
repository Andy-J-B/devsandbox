/* Plans: proposal list, plan detail, approval/rejection, and diff review. */

import {
  api,
  apiText,
  emptyState,
  errorPanel,
  fmtRelative,
  h,
  icon,
  loadingBlock,
  navigate,
  openModal,
  promptDialog,
  replace,
  shortId,
  statusBadge,
  toast,
  toastError,
  upper,
} from "../lib.mjs";

const PLANS_TAB = "plans";

function issuesWith(plan, severity) {
  return (plan.issues || []).filter((issue) => issue.severity === severity);
}

function planCard(plan, project) {
  const current = plan.id === project.active_plan_id;
  const errors = issuesWith(plan, "error");
  const warnings = issuesWith(plan, "warning");
  return h(
    "a",
    {
      class: "card plan-card",
      href: `#/plans/${plan.id}`,
      "aria-label": `Open plan version ${plan.version}`,
    },
    h(
      "div",
      { class: "card-head" },
      h(
        "div",
        { class: "inline-form" },
        h("span", { class: "plan-version", text: `v${plan.version}` }),
        statusBadge(plan.status),
        current ? h("span", { class: "badge tone-purple", text: "Current" }) : null,
      ),
      h("span", { class: "small muted", text: plan.approved_at ? fmtRelative(plan.approved_at) : "" }),
    ),
    h(
      "div",
      { class: "card-body" },
      h("div", { class: "muted small", text: plan.rationale || "No rationale provided." }),
      h(
        "div",
        { class: "plan-meta" },
        h("span", { class: "chip", text: `${plan.tasks.length} tasks` }),
        plan.generated_by ? h("span", { class: "chip", text: plan.generated_by }) : null,
        errors.length
          ? h("span", { class: "badge tone-bad", text: `${errors.length} error(s)` })
          : null,
        warnings.length
          ? h("span", { class: "badge tone-warn", text: `${warnings.length} warning(s)` })
          : null,
        plan.approved_by ? h("span", { class: "chip", text: `by ${plan.approved_by}` }) : null,
      ),
      plan.rejection_reason
        ? h("div", { class: "hint", text: `Rejected: ${plan.rejection_reason}` })
        : null,
    ),
  );
}

async function generatePlan(project, button) {
  button.classList.add("is-busy");
  try {
    await api(`/projects/${project.id}/plans`, { method: "POST" });
    toast(
      upper(project.status) === "AWAITING_APPROVAL"
        ? "New plan version generated"
        : "Plan generation started",
      "ok",
    );
    navigate(`/projects/${project.id}/${PLANS_TAB}`);
  } catch (error) {
    toastError(error);
    button.classList.remove("is-busy");
  }
}

export function renderPlansTab(project) {
  const container = h("div", { class: "grid" }, loadingBlock("Loading plans…"));

  async function load() {
    const canGenerate = ["LOADED", "AWAITING_APPROVAL"].includes(upper(project.status));
    const generate = canGenerate
      ? h(
          "button",
          { class: "btn btn-primary", type: "button" },
          icon("layers"),
          upper(project.status) === "AWAITING_APPROVAL" ? "Generate new version" : "Generate plan",
        )
      : null;
    if (generate) {
      generate.addEventListener("click", () => generatePlan(project, generate));
    }
    try {
      const plans = await api(`/projects/${project.id}/plans`);
      if (!plans.length) {
        replace(
          container,
          h(
            "div",
            { class: "card" },
            emptyState(
              "No plans yet",
              "A plan turns the spec into a validated task graph. Generate one when the repository analysis is done.",
              generate,
            ),
          ),
        );
        return;
      }
      replace(
        container,
        h(
          "div",
          { class: "card-head plan-toolbar" },
          h(
            "div",
            {},
            h("div", { class: "card-title", text: "Plan versions" }),
            h("div", {
              class: "hint",
              text: `${plans.length} version(s) · approval gates execution because policy is supervised.`,
            }),
          ),
          generate ? h("div", { class: "page-actions" }, generate) : null,
        ),
        plans
          .slice()
          .sort((a, b) => b.version - a.version)
          .map((plan) => planCard(plan, project)),
      );
    } catch (error) {
      replace(container, errorPanel(error, { retry: load }));
    }
  }

  void load();
  return container;
}

function issueList(issues, tone) {
  if (!issues.length) return null;
  return h(
    "div",
    { class: "grid" },
    issues.map((issue) =>
      h(
        "div",
        { class: `issue tone-${tone}` },
        h(
          "div",
          { class: "issue-head" },
          h("span", { class: "badge", text: issue.code }),
          issue.task_key ? h("span", { class: "mono small", text: issue.task_key }) : null,
        ),
        h("div", { class: "small", text: issue.issue }),
        issue.path?.length
          ? h("div", { class: "hint mono", text: issue.path.join(" → ") })
          : null,
      ),
    ),
  );
}

function taskCard(task) {
  return h(
    "details",
    { class: "plan-task" },
    h(
      "summary",
      {},
      h(
        "span",
        { class: "plan-task-head" },
        h("span", { class: "cell-title" }, h("span", { class: "t", text: task.title })),
        h("span", { class: "mono small muted", text: task.key }),
        h("span", { class: "chip", text: `P${task.priority}` }),
        task.depends_on?.length
          ? h("span", { class: "chip", text: `after ${task.depends_on.join(", ")}` })
          : null,
      ),
    ),
    h(
      "div",
      { class: "plan-task-body" },
      task.description ? h("p", { class: "muted small", text: task.description }) : null,
      task.instructions
        ? h("pre", { class: "code-block small", text: task.instructions })
        : null,
      task.success_criteria?.length
        ? h(
            "ul",
            { class: "list-clean small" },
            task.success_criteria.map((item) => h("li", { text: item })),
          )
        : null,
      task.checks?.length
        ? h(
            "div",
            { class: "kv small" },
            h("dt", { text: "Checks" }),
            h(
              "dd",
              {},
              task.checks.map((check) =>
                h(
                  "div",
                  {},
                  h("span", { class: "chip", text: check.required ? "required" : "optional" }),
                  " ",
                  h("span", { class: "mono", text: Array.isArray(check.run) ? check.run.join(" ") : check.run }),
                ),
              ),
            ),
          )
        : null,
      task.expected_files?.length || task.restricted_files?.length
        ? h(
            "div",
            { class: "kv small" },
            h("dt", { text: "Expected files" }),
            h(
              "dd",
              {},
              (task.expected_files || []).map((path) => h("span", { class: "chip", text: path })),
            ),
            h("dt", { text: "Restricted files" }),
            h(
              "dd",
              {},
              (task.restricted_files || []).map((path) => h("span", { class: "chip", text: path })),
            ),
          )
        : null,
    ),
  );
}

function diffCard(diff) {
  if (!diff) return null;
  const rows = [
    ["Added", diff.added],
    ["Removed", diff.removed],
    ["Changed", diff.changed],
    ["Dependencies", diff.dependency_changes],
  ].filter(([, values]) => values?.length);
  if (!rows.length && !diff.rationale_changed) return null;
  return h(
    "div",
    { class: "card" },
    h(
      "div",
      { class: "card-head" },
      h(
        "div",
        { class: "card-title", text: `Changes from v${diff.version_from ?? "—"}` },
      ),
      h("span", { class: "small muted", text: `to v${diff.version_to ?? "—"}` }),
    ),
    h(
      "div",
      { class: "card-body" },
      rows.length
        ? h(
            "dl",
            { class: "kv small" },
            rows.flatMap(([label, values]) => [
              h("dt", { text: label }),
              h(
                "dd",
                {},
                values.map((value) => h("span", { class: "chip", text: value })),
              ),
            ]),
          )
        : null,
      diff.rationale_changed ? h("div", { class: "hint", text: "Rationale changed." }) : null,
    ),
  );
}

async function approvePlan(plan) {
  const warnings = issuesWith(plan, "warning");
  const note = h("textarea", {
    class: "textarea short",
    placeholder: "Approval note (optional)",
  });
  const acknowledge = h("input", { type: "checkbox", checked: warnings.length === 0 });
  const dialog = openModal({
    title: `Approve plan v${plan.version}?`,
    body: h(
      "div",
      { class: "grid" },
      h("p", {
        class: "muted",
        text: "Approving activates the plan and starts execution in this supervised project. Instance policy still applies to every task.",
      }),
      warnings.length
        ? h(
            "div",
            { class: "issue tone-warn" },
            h(
              "div",
              { class: "issue-head" },
              h("span", { class: "badge tone-warn", text: `${warnings.length} warning(s)` }),
            ),
            h(
              "ul",
              { class: "list-clean small" },
              warnings.map((issue) => h("li", { text: `${issue.code}: ${issue.issue}` })),
            ),
          )
        : null,
      h("label", { class: "field" }, h("span", { class: "label", text: "Note" }), note),
      warnings.length
        ? h(
            "label",
            { class: "checkbox" },
            acknowledge,
            h("span", { text: "I reviewed and acknowledge the warnings above" }),
          )
        : null,
    ),
    actions: [
      { label: "Cancel" },
      {
        label: "Approve and start",
        kind: "primary",
        onClick: async ({ close }) => {
          if (warnings.length && !acknowledge.checked) {
            toast("Acknowledge the warnings before approving", "warn");
            return false;
          }
          try {
            await api(`/plans/${plan.id}/approve`, {
              method: "POST",
              body: {
                approver: "ui",
                note: note.value.trim() || null,
                acknowledge_warnings: acknowledge.checked,
              },
            });
            toast(`Plan v${plan.version} approved`, "ok");
            close();
            navigate(`/projects/${plan.project_id}/${PLANS_TAB}`);
          } catch (error) {
            toastError(error);
          }
          return false;
        },
      },
    ],
  });
  return dialog;
}

async function rejectPlan(plan) {
  const reason = await promptDialog({
    title: `Reject plan v${plan.version}?`,
    label: "Reason (recorded in the audit trail)",
    placeholder: "What needs to change?",
    confirmLabel: "Reject plan",
  });
  if (reason === null) return;
  try {
    await api(`/plans/${plan.id}/reject`, {
      method: "POST",
      body: { reason: reason || "rejected by user" },
    });
    toast(`Plan v${plan.version} rejected`, "ok");
    navigate(`/projects/${plan.project_id}/${PLANS_TAB}`);
  } catch (error) {
    toastError(error);
  }
}

export async function renderPlanPage(host, planId) {
  replace(host, h("div", { class: "page" }, loadingBlock("Loading plan…")));
  let plan;
  let diff = null;
  try {
    plan = await api(`/plans/${planId}`);
    diff = plan.version > 1 ? await api(`/plans/${planId}/diff`).catch(() => null) : null;
  } catch (error) {
    replace(host, h("div", { class: "page" }, errorPanel(error, { retry: () => renderPlanPage(host, planId) })));
    return;
  }
  document.title = `Plan v${plan.version} · DevSandbox`;

  const projectId = plan.project_id;
  const proposed = upper(plan.status) === "PROPOSED";
  const errors = issuesWith(plan, "error");
  const warnings = issuesWith(plan, "warning");
  const rawToggle = h("input", { type: "checkbox" });
  const rawSlot = h("div", {});
  let rawLoaded = false;
  rawToggle.addEventListener("change", async () => {
    if (rawToggle.checked) {
      if (!rawLoaded) {
        replace(rawSlot, loadingBlock("Loading markdown…"));
        try {
          const markdown = await apiText(`/plans/${plan.id}`, { query: { format: "markdown" } });
          replace(rawSlot, h("pre", { class: "code-block plan-markdown", text: markdown }));
          rawLoaded = true;
        } catch (error) {
          replace(rawSlot, errorPanel(error));
        }
      }
    } else {
      replace(rawSlot);
    }
  });

  const actions = h(
    "div",
    { class: "page-actions" },
    proposed
      ? h(
          "button",
          { class: "btn", type: "button", onClick: () => rejectPlan(plan) },
          icon("x"),
          "Reject",
        )
      : null,
    proposed
      ? h(
          "button",
          { class: "btn btn-primary", type: "button", onClick: () => approvePlan(plan) },
          icon("check"),
          "Approve",
        )
      : null,
  );

  const issues =
    plan.issues?.length || diff
      ? h(
          "div",
          { class: "grid grid-2" },
          issueList(errors, "bad"),
          issueList(warnings, "warn"),
          diffCard(diff),
        )
      : null;

  replace(
    host,
    h(
      "div",
      { class: "page" },
      h(
        "div",
        { class: "breadcrumbs" },
        h("a", { href: "#/" }, "Projects"),
        projectId ? h("span", { class: "sep", text: "/" }) : null,
        projectId
          ? h("a", { href: `#/projects/${projectId}/${PLANS_TAB}` }, shortId(projectId, 10))
          : null,
        h("span", { class: "sep", text: "/" }),
        h("span", { text: `Plan v${plan.version}` }),
      ),
      h(
        "div",
        { class: "page-head" },
        h(
          "div",
          {},
          h(
            "h1",
            { class: "page-title" },
            `Plan v${plan.version}`,
            statusBadge(plan.status),
            plan.approved_by
              ? h("span", { class: "chip", text: `approved by ${plan.approved_by}` })
              : null,
          ),
          h(
            "p",
            { class: "page-sub" },
            h("span", { class: "mono", text: shortId(plan.id, 12) }),
            " · ",
            `${plan.tasks.length} tasks`,
            " · ",
            plan.generated_by || "unknown planner",
            " · ",
            plan.planner_version,
          ),
        ),
        actions,
      ),
      h(
        "div",
        { class: "card" },
        h(
          "div",
          { class: "card-head" },
          h("div", { class: "card-title", text: "Rationale" }),
          h(
            "label",
            { class: "checkbox small" },
            rawToggle,
            h("span", { text: "Show rendered markdown" }),
          ),
        ),
        h(
          "div",
          { class: "card-body" },
          h("p", { class: "muted", text: plan.rationale || "No rationale provided." }),
          plan.assumptions?.length
            ? h(
                "div",
                { class: "grid" },
                h("div", { class: "section-title", text: "Assumptions" }),
                h(
                  "ul",
                  { class: "list-clean small" },
                  plan.assumptions.map((item) => h("li", { text: item })),
                ),
              )
            : null,
          plan.risks?.length
            ? h(
                "div",
                { class: "grid" },
                h("div", { class: "section-title", text: "Risks" }),
                h(
                  "ul",
                  { class: "list-clean small" },
                  plan.risks.map((item) => h("li", { text: item })),
                ),
              )
            : null,
          rawSlot,
        ),
      ),
      issues,
      h(
        "div",
        { class: "card" },
        h(
          "div",
          { class: "card-head" },
          h("div", { class: "card-title", text: `Tasks (${plan.tasks.length})` }),
          h(
            "span",
            { class: "small muted" },
            plan.source_revision
              ? h("span", { class: "mono", text: shortId(plan.source_revision, 12) })
              : null,
          ),
        ),
        h(
          "div",
          { class: "card-body" },
          plan.tasks.length
            ? h("div", { class: "grid" }, plan.tasks.map(taskCard))
            : h("div", { class: "hint", text: "This plan has no tasks." }),
        ),
      ),
      plan.approval_note || plan.approval_conditions?.length
        ? h(
            "div",
            { class: "card" },
            h("div", { class: "card-head" }, h("div", { class: "card-title", text: "Approval" })),
            h(
              "div",
              { class: "card-body" },
              plan.approval_note ? h("p", { class: "muted", text: plan.approval_note }) : null,
              plan.approval_conditions?.length
                ? h(
                    "ul",
                    { class: "list-clean small" },
                    plan.approval_conditions.map((item) => h("li", { text: item })),
                  )
                : null,
            ),
          )
        : null,
    ),
  );
}
