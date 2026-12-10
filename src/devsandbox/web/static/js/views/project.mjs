/* Project detail: overview, tasks, lifecycle controls, and delivery info. */

import {
  api,
  confirmDialog,
  copyText,
  emptyState,
  errorPanel,
  fmtDate,
  fmtRelative,
  h,
  icon,
  loadingBlock,
  replace,
  shortId,
  startStream,
  statCard,
  statusBadge,
  statusTone,
  stopStream,
  titleCase,
  toast,
  toastError,
  upper,
} from "../lib.mjs";
import { openTaskDrawer } from "../components/task-drawer.mjs";
import { renderEventsTab } from "./events.mjs";
import { renderPlansTab } from "./plans.mjs";
import { renderReportTab } from "./report.mjs";

const TABS = [
  { key: "overview", label: "Overview" },
  { key: "tasks", label: "Tasks" },
  { key: "plans", label: "Plans" },
  { key: "events", label: "Events" },
  { key: "report", label: "Report" },
];

const STREAM_KEY = "project-tasks";

const TASK_STATUSES = [
  "pending",
  "ready",
  "scheduled",
  "running",
  "validating",
  "validated",
  "integrating",
  "completed",
  "retry_wait",
  "blocked",
  "failed",
  "cancelled",
];

function tabLink(project, tab, active) {
  return h(
    "a",
    {
      class: `tab${active ? " active" : ""}`,
      href: `#/projects/${project.id}/${tab.key}`,
    },
    tab.label,
    tab.key === "tasks" && project.counts?.total
      ? h("span", { class: "count", text: String(project.counts.total) })
      : null,
  );
}

function taskRow(task) {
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
    h("td", {
      class: "muted small",
      text: `${task.attempt_count}/${task.max_retries + 1} attempts`,
    }),
    h("td", {
      class: "muted small",
      text: task.dependencies?.length ? task.dependencies.join(", ") : "—",
    }),
    h("td", { class: "muted small nowrap", text: fmtRelative(task.updated_at) }),
  );
}

function taskTable(tasks) {
  if (!tasks.length) {
    return emptyState(
      "No tasks yet",
      "Tasks appear after a plan is generated and the project starts executing.",
    );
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
          h("th", { text: "Depends on" }),
          h("th", { text: "Updated" }),
        ),
      ),
      h("tbody", {}, tasks.map(taskRow)),
    ),
  );
}

function eventLine(event) {
  const transition =
    event.from_state || event.to_state
      ? `${event.from_state ? titleCase(event.from_state) : "—"} → ${
          event.to_state ? titleCase(event.to_state) : "—"
        }`
      : null;
  return h(
    "li",
    { class: "timeline-item" },
    h("span", { class: `timeline-dot ${statusTone(event.to_state) || "muted"}` }),
    h(
      "div",
      {},
      h(
        "div",
        { class: "timeline-head" },
        h("span", { class: "timeline-title mono", text: event.type }),
        transition ? h("span", { class: "timeline-meta", text: transition }) : null,
        h("span", { class: "timeline-meta", text: fmtRelative(event.at) }),
      ),
      Object.keys(event.payload || {}).length
        ? h(
            "details",
            { class: "timeline-body" },
            h("summary", { text: "Payload" }),
            h("pre", { class: "json", text: JSON.stringify(event.payload, null, 2) }),
          )
        : null,
    ),
  );
}

function metadataCard(project) {
  return h(
    "div",
    { class: "card" },
    h("div", { class: "card-head" }, h("div", { class: "card-title", text: "Project" })),
    h(
      "div",
      { class: "card-body" },
      h(
        "dl",
        { class: "kv" },
        h("dt", { text: "Project id" }),
        h(
          "dd",
          {},
          h("span", { class: "mono small", text: project.id }),
          " ",
          h(
            "button",
            {
              class: "link-button",
              type: "button",
              title: "Copy project id",
              onClick: () => copyText(project.id, "Project id copied"),
            },
            "copy",
          ),
        ),
        h("dt", { text: "Repository" }),
        h("dd", { class: "mono small", text: project.repo_source || project.repo_path || "—" }),
        h("dt", { text: "Branches" }),
        h(
          "dd",
          {},
          h("span", { class: "chip", text: project.main_branch }),
          " ",
          h("span", { class: "chip", text: project.staging_branch }),
        ),
        h("dt", { text: "Spec hash" }),
        h("dd", { class: "mono small", text: project.spec_hash || "—" }),
        h("dt", { text: "Created" }),
        h("dd", { class: "muted small", text: fmtDate(project.created_at) }),
        h("dt", { text: "Updated" }),
        h("dd", { class: "muted small", text: `${fmtDate(project.updated_at)} (${fmtRelative(project.updated_at)})` }),
      ),
    ),
  );
}

function deliveryCard(project) {
  const button = h(
    "button",
    {
      class: "btn btn-sm",
      type: "button",
      onClick: async (event) => {
        const target = event.currentTarget;
        target.classList.add("is-busy");
        try {
          const result = await api(`/projects/${project.id}/pull-request`, { method: "POST" });
          const message =
            result.status === "created"
              ? `Pull request created${result.number ? ` #${result.number}` : ""}`
              : result.status === "existing"
                ? "Using the existing open pull request"
                : result.detail || `Pull request ${result.status}`;
          toast(message, result.status === "error" ? "bad" : "ok", 7000);
          if (result.url) window.open(result.url, "_blank", "noopener,noreferrer");
        } catch (error) {
          toastError(error);
        } finally {
          target.classList.remove("is-busy");
        }
      },
    },
    icon("branch"),
    "Create pull request",
  );

  return h(
    "div",
    { class: "card" },
    h("div", { class: "card-head" }, h("div", { class: "card-title", text: "Delivery" })),
    h(
      "div",
      { class: "card-body" },
      h(
        "p",
        { class: "muted small" },
        "Validated commits are integrated onto the staging branch in the per-project bare mirror. ",
        h("strong", { text: "main is never modified." }),
      ),
      h("div", { class: "divider" }),
      h(
        "div",
        { class: "kv" },
        h("dt", { text: "Staging branch" }),
        h("dd", {}, h("span", { class: "chip", text: project.staging_branch })),
        h("dt", { text: "Active plan" }),
        h(
          "dd",
          { class: "mono small" },
          project.active_plan_id
            ? h(
                "a",
                { href: `#/projects/${project.id}/plans` },
                shortId(project.active_plan_id, 12),
              )
            : "—",
        ),
      ),
      h("div", { class: "divider" }),
      h(
        "div",
        { class: "small muted" },
        "Push and PR creation are opt-in settings; the server returns 409 when they are disabled.",
      ),
      h("div", { class: "divider" }),
      buttonsRow([button]),
    ),
  );
}

function buttonsRow(buttons) {
  return h("div", { class: "page-actions" }, buttons.filter(Boolean));
}

function modeCard(project, host, tab) {
  const next = project.mode === "autonomous" ? "supervised" : "autonomous";
  const button = h(
    "button",
    {
      class: "btn btn-sm",
      type: "button",
      onClick: async (event) => {
        const confirmed = await confirmDialog({
          title: `Switch to ${next} mode?`,
          message:
            next === "autonomous"
              ? "Autonomous mode starts approved plans without waiting for a human. Instance policy must allow it or the server rejects the change."
              : "Supervised mode pauses new plans for human approval before execution.",
          confirmLabel: `Switch to ${next}`,
          danger: next === "autonomous",
        });
        if (!confirmed) return;
        const target = event.currentTarget;
        target.classList.add("is-busy");
        try {
          await api(`/projects/${project.id}/mode`, { method: "POST", body: { mode: next } });
          toast(`Mode switched to ${next}`, "ok");
          renderProjectPage(host, project.id, tab.current);
        } catch (error) {
          toastError(error);
          target.classList.remove("is-busy");
        }
      },
    },
    icon("shield"),
    `Switch to ${next}`,
  );
  return h(
    "div",
    { class: "card" },
    h("div", { class: "card-head" }, h("div", { class: "card-title", text: "Execution mode" })),
    h(
      "div",
      { class: "card-body" },
      h(
        "div",
        { class: "page-actions" },
        h("span", { class: `badge ${project.mode === "autonomous" ? "tone-purple" : "tone-muted"}`,
          text: titleCase(project.mode) }),
        button,
      ),
      h("p", {
        class: "hint",
        text:
          "Specs cannot widen policy; mode changes are validated against instance settings and audited.",
      }),
    ),
  );
}

function overviewBody(project, tasks, events, host, tab) {
  const counts = project.counts || {};
  const stats = h(
    "div",
    { class: "grid grid-4" },
    statCard("Completed", `${counts.completed || 0}/${counts.total || 0}`, "validated + integrated"),
    statCard("Running", counts.running || 0, "attempts in flight"),
    statCard(
      "Queued",
      (counts.pending || 0) + (counts.ready || 0) + (counts.retry_wait || 0),
      "pending, ready, retry wait",
    ),
    statCard(
      "Failed / blocked",
      (counts.failed || 0) + (counts.blocked || 0),
      "needs attention",
    ),
  );

  const recent = tasks
    .slice()
    .sort((a, b) => String(b.updated_at || "").localeCompare(String(a.updated_at || "")))
    .slice(0, 6);

  return h(
    "div",
    { class: "grid" },
    stats,
    h(
      "div",
      { class: "grid grid-2" },
      metadataCard(project),
      h("div", { class: "grid" }, deliveryCard(project), modeCard(project, host, tab)),
    ),
    h(
      "div",
      { class: "card" },
      h(
        "div",
        { class: "card-head" },
        h("div", { class: "card-title", text: "Recent tasks" }),
        h("a", { class: "small", href: `#/projects/${project.id}/tasks` }, "All tasks →"),
      ),
      recent.length
        ? taskTable(recent)
        : h(
            "div",
            {},
            emptyState(
              "No tasks yet",
              project.active_plan_id
                ? "Tasks appear as soon as a plan is active."
                : "Generate a plan to create the task graph.",
            ),
          ),
    ),
    h(
      "div",
      { class: "card" },
      h(
        "div",
        { class: "card-head" },
        h("div", { class: "card-title", text: "Recent events" }),
        h("a", { class: "small", href: `#/projects/${project.id}/events` }, "Audit trail →"),
      ),
      h(
        "div",
        { class: "card-body" },
        events.length
          ? h(
              "ul",
              { class: "timeline" },
              events
                .slice()
                .reverse()
                .map(eventLine),
            )
          : h("div", { class: "hint", text: "No events recorded yet." }),
      ),
    ),
  );
}

function headerActions(project, host, tab) {
  const actions = [];
  actions.push(
    h(
      "button",
      {
        class: "btn",
        type: "button",
        onClick: () => renderProjectPage(host, project.id, tab.current),
      },
      icon("refresh"),
      "Refresh",
    ),
  );

  const status = upper(project.status);
  const busy = (button, action, message) => async () => {
    button.classList.add("is-busy");
    try {
      await action();
      toast(message, "ok");
      renderProjectPage(host, project.id, tab.current);
    } catch (error) {
      toastError(error);
      button.classList.remove("is-busy");
    }
  };

  if (status === "LOADED") {
    const button = h("button", { class: "btn btn-primary", type: "button" }, icon("layers"), "Generate plan");
    button.addEventListener(
      "click",
      busy(
        button,
        () => api(`/projects/${project.id}/plans`, { method: "POST" }),
        "Plan generation started",
      ),
    );
    actions.push(button);
  }
  if (status === "AWAITING_APPROVAL") {
    actions.push(
      h(
        "a",
        { class: "btn btn-primary", href: `#/projects/${project.id}/plans` },
        icon("check"),
        "Review plan",
      ),
    );
  }
  if (status === "EXECUTING") {
    const button = h("button", { class: "btn", type: "button" }, icon("pause"), "Pause");
    button.addEventListener(
      "click",
      busy(button, () => api(`/projects/${project.id}/pause`, { method: "POST" }), "Project paused"),
    );
    actions.push(button);
  }
  if (status === "PAUSED") {
    const button = h("button", { class: "btn btn-primary", type: "button" }, icon("play"), "Resume");
    button.addEventListener(
      "click",
      busy(button, () => api(`/projects/${project.id}/resume`, { method: "POST" }), "Project resumed"),
    );
    actions.push(button);
  }
  if (!["COMPLETED", "FAILED", "CANCELLED"].includes(status)) {
    const button = h("button", { class: "btn btn-danger", type: "button" }, icon("stop"), "Cancel");
    button.addEventListener("click", async () => {
      const confirmed = await confirmDialog({
        title: "Cancel this project?",
        message:
          "Every cancellable task is cancelled and in-flight attempts are aborted by the engine process. This cannot be undone.",
        confirmLabel: "Cancel project",
        danger: true,
      });
      if (!confirmed) return;
      button.classList.add("is-busy");
      try {
        await api(`/projects/${project.id}/cancel`, { method: "POST" });
        toast("Project cancelled", "ok");
        renderProjectPage(host, project.id, tab.current);
      } catch (error) {
        toastError(error);
        button.classList.remove("is-busy");
      }
    });
    actions.push(button);
  }
  return actions;
}

function tasksTabView(project, initialTasks, host) {
  const byId = new Map(initialTasks.map((task) => [task.id, task]));
  const search = h("input", {
    class: "input",
    type: "search",
    placeholder: "Filter tasks by title or key…",
    "aria-label": "Filter tasks",
  });
  const statusFilter = h(
    "select",
    { class: "select", "aria-label": "Filter by task status" },
    h("option", { value: "all", text: "All statuses" }),
    TASK_STATUSES.map((status) => h("option", { value: status, text: titleCase(status) })),
  );
  const tbody = h("tbody", {});
  const countLabel = h("span", { class: "hint", text: `${initialTasks.length} tasks` });
  const live = h("span", { class: "badge tone-run" }, h("span", { class: "pulse" }), "Connecting");
  let drawer = null;

  function setLive(kind, text) {
    live.className = `badge tone-${kind}`;
    replace(
      live,
      kind === "run" ? h("span", { class: "pulse" }) : null,
      text || (kind === "run" ? "Live" : "Reconnecting"),
    );
  }

  function open(task) {
    drawer?.close();
    drawer = openTaskDrawer({ task });
  }

  function interactiveRow(task) {
    return h(
      "tr",
      {
        class: "row-click",
        tabindex: "0",
        role: "button",
        "aria-label": `Open task ${task.title}`,
        onClick: () => open(task),
        onKeydown: (event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            open(task);
          }
        },
      },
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
      h("td", {}, statusBadge(task.status), task.paused ? h("span", { class: "badge tone-warn", text: "Held" }) : null),
      h("td", {
        class: "muted small",
        text: `${task.attempt_count}/${task.max_retries + 1} attempts`,
      }),
      h("td", {
        class: "muted small",
        text: task.dependencies?.length ? task.dependencies.map((id) => id.slice(0, 8)).join(", ") : "—",
      }),
      h("td", { class: "muted small nowrap", text: fmtRelative(task.updated_at) }),
    );
  }

  function renderRows() {
    const query = search.value.trim().toLowerCase();
    const status = statusFilter.value;
    const rows = [...byId.values()].filter((task) => {
      if (status !== "all" && String(task.status).toLowerCase() !== status) return false;
      if (!query) return true;
      return `${task.title} ${task.key}`.toLowerCase().includes(query);
    });
    replace(tbody, rows.map(interactiveRow));
    if (!rows.length) {
      tbody.append(
        h(
          "tr",
          {},
          h(
            "td",
            { colspan: "5" },
            emptyState(
              byId.size ? "No tasks match this filter" : "No tasks yet",
              byId.size
                ? "Clear the search or status filter."
                : "Tasks appear after a plan is generated.",
            ),
          ),
        ),
      );
    }
    countLabel.textContent = `${rows.length} of ${byId.size} tasks`;
  }

  search.addEventListener("input", renderRows);
  statusFilter.addEventListener("change", renderRows);

  const node = h(
    "div",
    { class: "card" },
    h(
      "div",
      { class: "card-head" },
      h(
        "div",
        { class: "inline-form" },
        h("div", { class: "field" }, search),
        h("div", { class: "field" }, statusFilter),
      ),
      h("div", { class: "page-actions" }, countLabel, live),
    ),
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
            h("th", { text: "Attempts" }),
            h("th", { text: "Depends on" }),
            h("th", { text: "Updated" }),
          ),
        ),
        tbody,
      ),
    ),
    h("div", {
      class: "hint",
      text: "Live updates arrive over server-sent events; click a row for attempts, validation evidence, and logs.",
    }),
  );
  renderRows();

  const controller = {
    snapshot(data) {
      byId.clear();
      for (const task of data.tasks || []) byId.set(task.id, task);
      renderRows();
    },
    task(task) {
      byId.set(task.id, task);
      renderRows();
    },
    removed(data) {
      byId.delete(data.id);
      renderRows();
    },
    projectFrame(nextProject) {
      if (upper(nextProject.status) !== upper(project.status)) {
        renderProjectPage(host, project.id, "tasks");
      }
    },
    setLive,
  };
  return { node, controller };
}

function projectPage(project, tasks, events, host, tab) {
  const current = TABS.some((item) => item.key === tab.current) ? tab.current : "overview";
  let body;
  let controller = null;
  if (current === "tasks") {
    const view = tasksTabView(project, tasks, host);
    body = view.node;
    controller = view.controller;
  } else if (current === "plans") {
    body = renderPlansTab(project);
  } else if (current === "events") {
    body = renderEventsTab(project);
  } else if (current === "report") {
    body = renderReportTab(project);
  } else {
    body = overviewBody(project, tasks, events, host, tab);
  }

  const node = h(
    "div",
    { class: "page" },
    h(
      "div",
      { class: "breadcrumbs" },
      h("a", { href: "#/" }, "Projects"),
      h("span", { class: "sep", text: "/" }),
      h("span", { text: project.name }),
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
          project.name,
          statusBadge(project.status),
          h("span", {
            class: `badge ${project.mode === "autonomous" ? "tone-purple" : "tone-muted"}`,
            text: titleCase(project.mode),
          }),
        ),
        h(
          "p",
          { class: "page-sub" },
          h("span", { class: "mono", text: shortId(project.id, 10) }),
          " · ",
          project.repo_source || project.repo_path || "no repository",
        ),
      ),
      h("div", { class: "page-actions" }, headerActions(project, host, { ...tab, current })),
    ),
    h("nav", { class: "tabs" }, TABS.map((item) => tabLink(project, item, item.key === current))),
    body,
  );
  return { node, controller };
}

export async function renderProjectPage(host, projectId, tab) {
  const tabState = { current: tab || "overview" };
  replace(
    host,
    h("div", { class: "page" }, loadingBlock("Loading project…")),
  );
  let project;
  let tasks;
  let events;
  try {
    [project, tasks, events] = await Promise.all([
      api(`/projects/${projectId}`),
      api(`/projects/${projectId}/tasks`),
      api(`/projects/${projectId}/events`, { query: { limit: 12 } }).catch(() => []),
    ]);
  } catch (error) {
    replace(
      host,
      h(
        "div",
        { class: "page" },
        h(
          "div",
          { class: "breadcrumbs" },
          h("a", { href: "#/" }, "Projects"),
          h("span", { class: "sep", text: "/" }),
          h("span", { text: shortId(projectId, 10) }),
        ),
        errorPanel(error, { retry: () => renderProjectPage(host, projectId, tab) }),
      ),
    );
    return;
  }
  document.title = `${project.name} · DevSandbox`;
  stopStream(STREAM_KEY);
  const view = projectPage(project, tasks, events, host, tabState);
  replace(host, view.node);
  if (view.controller) {
    const controller = view.controller;
    startStream(STREAM_KEY, () => `/projects/${projectId}/tasks/stream?poll_seconds=1`, {
      onOpen: () => controller.setLive("run", "Live"),
      onError: () => controller.setLive("warn", "Reconnecting"),
      onFrame: (frame) => {
        if (frame.event === "snapshot") {
          controller.snapshot(frame.data || {});
          if (frame.data?.project) controller.projectFrame(frame.data.project);
          controller.setLive("run", "Live");
        } else if (frame.event === "task") {
          controller.task(frame.data);
        } else if (frame.event === "task.removed") {
          controller.removed(frame.data || {});
        } else if (frame.event === "project") {
          controller.projectFrame(frame.data || {});
        }
      },
    });
  }
}
