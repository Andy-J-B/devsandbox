/* Task detail drawer with attempts, validation evidence, and log tailing. */

import {
  api,
  confirmDialog,
  copyText,
  emptyState,
  errorPanel,
  fmtDate,
  fmtDuration,
  fmtRelative,
  h,
  icon,
  loadingBlock,
  openModal,
  replace,
  startStream,
  statusBadge,
  statusTone,
  stopStream,
  titleCase,
  toast,
  toastError,
  upper,
} from "../lib.mjs";

const LOG_STREAM_KEY = "task-log";
const MAX_LOG_CHARS = 400_000;
const QUEUED = new Set(["PENDING", "READY", "RETRY_WAIT"]);
const TERMINAL = new Set(["COMPLETED", "FAILED", "BLOCKED", "CANCELLED"]);

function checkTable(checks) {
  if (!checks.length) return h("div", { class: "hint", text: "No validation checks defined." });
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
          h("th", { text: "Check" }),
          h("th", { text: "Command" }),
          h("th", { text: "Required" }),
          h("th", { text: "Timeout" }),
        ),
      ),
      h(
        "tbody",
        {},
        checks.map((check) =>
          h(
            "tr",
            {},
            h("td", { text: check.name }),
            h("td", {
              class: "mono small",
              text: Array.isArray(check.run) ? check.run.join(" ") : String(check.run),
            }),
            h(
              "td",
              {},
              h("span", {
                class: `badge ${check.required ? "tone-bad" : "tone-muted"}`,
                text: check.required ? "Required" : "Optional",
              }),
            ),
            h("td", { class: "muted small", text: fmtDuration(check.timeout_seconds) }),
          ),
        ),
      ),
    ),
  );
}

function failureBlock(failure) {
  if (!failure) return null;
  return h(
    "div",
    { class: "card" },
    h("div", { class: "card-head" }, h("div", { class: "card-title", text: "Failure" })),
    h(
      "div",
      { class: "card-body" },
      h("pre", { class: "json", text: JSON.stringify(failure, null, 2) }),
    ),
  );
}

function attemptItem(attempt, onSelectLogs, taskId) {
  const tone = statusTone(attempt.status);
  const detailButton = h(
    "button",
    {
      class: "btn btn-sm",
      type: "button",
      onClick: async (event) => {
        const button = event.currentTarget;
        button.classList.add("is-busy");
        try {
          const detail = await api(`/tasks/${taskId}/attempts/${attempt.number}`);
          openModal({
            title: `Attempt #${attempt.number} details`,
            wide: true,
            body: h(
              "div",
              { class: "grid" },
              h(
                "div",
                { class: "kv" },
                h("dt", { text: "Status" }),
                h("dd", {}, statusBadge(detail.status)),
                h("dt", { text: "Validation" }),
                h("dd", { text: detail.validation_summary || "—" }),
                h("dt", { text: "Branch" }),
                h("dd", { class: "mono small", text: detail.branch || "—" }),
                h("dt", { text: "Commits" }),
                h("dd", { class: "mono small" },
                  `${detail.base_commit ? detail.base_commit.slice(0, 12) : "—"} → ${
                    detail.head_commit ? detail.head_commit.slice(0, 12) : "—"
                  }`),
              ),
              h("h3", { class: "section-title", text: "Validation report" }),
              h("pre", {
                class: "json",
                text: detail.validation_report
                  ? JSON.stringify(detail.validation_report, null, 2)
                  : "No validation report recorded.",
              }),
              h("h3", { class: "section-title", text: "Failure" }),
              h("pre", {
                class: "json",
                text: detail.failure ? JSON.stringify(detail.failure, null, 2) : "None",
              }),
            ),
          });
        } catch (error) {
          toastError(error);
        } finally {
          button.classList.remove("is-busy");
        }
      },
    },
    "Details",
  );
  return h(
    "li",
    { class: "timeline-item" },
    h("span", { class: `timeline-dot ${tone}` }),
    h(
      "div",
      {},
      h(
        "div",
        { class: "timeline-head" },
        h("span", { class: "timeline-title", text: `Attempt #${attempt.number}` }),
        statusBadge(attempt.status),
        h("span", { class: "timeline-meta", text: fmtRelative(attempt.started_at) }),
        h("span", { class: "timeline-meta", text: fmtDuration(attempt.duration_seconds) }),
      ),
      h(
        "div",
        { class: "timeline-body" },
        attempt.validation_summary
          ? h("div", { text: attempt.validation_summary })
          : null,
        attempt.exit_status ? h("div", { class: "small", text: `exit: ${attempt.exit_status}` }) : null,
        h(
          "div",
          { class: "page-actions" },
          detailButton,
          h(
            "button",
            {
              class: "btn btn-sm",
              type: "button",
              onClick: () => onSelectLogs(attempt.number),
            },
            icon("terminal"),
            "View logs",
          ),
        ),
      ),
    ),
  );
}

export function openTaskDrawer({ task: initialTask, onChanged }) {
  const overlay = h("div", { class: "drawer-overlay" });
  const statusSlot = h("span", {});
  const keySlot = h("div", { class: "mono small muted", text: initialTask.key });
  const titleSlot = h("div", { class: "drawer-title", text: initialTask.title });
  const body = h("div", { class: "drawer-body" }, loadingBlock("Loading task…"));
  let task = initialTask;
  const ui = { attempt: null, stream: "agent", follow: true, offset: 0, logPre: null };
  let closed = false;

  const closeButton = h(
    "button",
    { class: "modal-close", type: "button", "aria-label": "Close task", onClick: () => close() },
    icon("close"),
  );
  const drawer = h(
    "aside",
    { class: "drawer", role: "dialog", "aria-modal": "true", "aria-label": `Task ${task.key}` },
    h(
      "div",
      { class: "drawer-head" },
      h("div", {}, titleSlot, keySlot),
      h("div", { class: "page-actions" }, statusSlot, closeButton),
    ),
    body,
  );
  overlay.append(drawer);

  const onKey = (event) => {
    if (event.key === "Escape") close();
  };
  const onTeardown = () => {
    closed = true;
    stopStream(LOG_STREAM_KEY);
    document.removeEventListener("keydown", onKey);
    window.removeEventListener("ds:teardown", onTeardown);
  };

  function close() {
    if (closed) return;
    closed = true;
    stopStream(LOG_STREAM_KEY);
    overlay.remove();
    document.removeEventListener("keydown", onKey);
    window.removeEventListener("ds:teardown", onTeardown);
  }

  function setFollowStatus(text, tone = "muted") {
    if (!ui.statusSlot) return;
    ui.statusSlot.className = `badge tone-${tone}`;
    replace(ui.statusSlot, text);
  }

  function selectAttempt(attemptNumber, scroll = false) {
    ui.attempt = attemptNumber;
    if (scroll) {
      ui.logCard?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
    startLogs();
  }

  function logPath() {
    const attempt = ui.attempt;
    return (
      `/tasks/${task.id}/attempts/${attempt}/logs/stream` +
      `?stream=${ui.stream}&poll_seconds=1&offset=${ui.offset}`
    );
  }

  async function startLogs() {
    stopStream(LOG_STREAM_KEY);
    ui.offset = 0;
    if (!ui.logPre || !ui.attempt) return;
    ui.logPre.textContent = "";
    if (!ui.follow) {
      ui.logPre.textContent = "Loading log…";
      try {
        const chunk = await api(`/tasks/${task.id}/attempts/${ui.attempt}/logs`, {
          query: { stream: ui.stream, tail: 800 },
        });
        ui.logPre.textContent = chunk.content || "(log file is empty)";
        setFollowStatus(
          chunk.truncated ? "Showing the tail (truncated)" : `${chunk.lines} lines`,
          "muted",
        );
      } catch (error) {
        ui.logPre.textContent = "";
        setFollowStatus(error.message || "Could not load log", "bad");
      }
      return;
    }
    setFollowStatus("Connecting…", "run");
    startStream(LOG_STREAM_KEY, logPath, {
      onOpen: () => setFollowStatus("Live", "run"),
      onError: (error) => setFollowStatus(error.message || "Reconnecting…", "warn"),
      onFrame: (frame) => {
        if (frame.event === "reset") {
          ui.offset = 0;
          ui.logPre.textContent = "";
          return;
        }
        if (frame.event !== "log" || !frame.data) return;
        const chunk = frame.data;
        if (typeof chunk.offset === "number") {
          if (chunk.offset < ui.offset) {
            ui.logPre.textContent = "";
          }
          ui.offset = chunk.offset;
        }
        const nearBottom =
          ui.logPre.scrollHeight - ui.logPre.scrollTop - ui.logPre.clientHeight < 80;
        ui.logPre.textContent += String(chunk.content || "");
        if (ui.logPre.textContent.length > MAX_LOG_CHARS) {
          ui.logPre.textContent = ui.logPre.textContent.slice(-MAX_LOG_CHARS);
        }
        if (nearBottom) ui.logPre.scrollTop = ui.logPre.scrollHeight;
      },
    });
  }

  function logSection() {
    const attempts = task.attempts || [];
    if (!attempts.length) {
      return h(
        "div",
        { class: "card" },
        h("div", { class: "card-head" }, h("div", { class: "card-title", text: "Attempt logs" })),
        h(
          "div",
          { class: "card-body" },
          emptyState("No attempts yet", "Logs appear after the scheduler launches this task."),
        ),
      );
    }
    if (!attempts.some((attempt) => attempt.number === ui.attempt)) {
      ui.attempt = attempts[attempts.length - 1].number;
    }
    const attemptSelect = h(
      "select",
      {
        class: "select",
        "aria-label": "Attempt",
        onChange: (event) => selectAttempt(Number(event.currentTarget.value)),
      },
      attempts.map((attempt) =>
        h("option", {
          value: String(attempt.number),
          selected: attempt.number === ui.attempt,
          text: `Attempt #${attempt.number} · ${titleCase(attempt.status)}`,
        }),
      ),
    );
    const streamSelect = h(
      "select",
      {
        class: "select",
        "aria-label": "Log stream",
        onChange: (event) => {
          ui.stream = event.currentTarget.value;
          startLogs();
        },
      },
      ["agent", "stdout", "stderr"].map((value) =>
        h("option", { value, text: value, selected: value === ui.stream }),
      ),
    );
    const follow = h("input", {
      type: "checkbox",
      checked: ui.follow,
      onChange: (event) => {
        ui.follow = event.currentTarget.checked;
        startLogs();
      },
    });
    ui.statusSlot = h("span", { class: "badge tone-muted", text: "Idle" });
    ui.logPre = h("pre", { class: "log-pre", text: "" });
    ui.logCard = h(
      "div",
      { class: "card" },
      h(
        "div",
        { class: "card-head" },
        h("div", { class: "card-title", text: "Attempt logs" }),
        ui.statusSlot,
      ),
      h(
        "div",
        { class: "card-body" },
        h(
          "div",
          { class: "log-toolbar" },
          attemptSelect,
          streamSelect,
          h("label", { class: "checkbox" }, follow, h("span", { text: "Follow live" })),
          h(
            "button",
            { class: "btn btn-sm", type: "button", onClick: () => startLogs() },
            icon("refresh"),
            "Reload",
          ),
        ),
        ui.logPre,
        h("div", {
          class: "hint",
          text: "Logs are redacted by the API before they leave the server.",
        }),
      ),
    );
    startLogs();
    return ui.logCard;
  }

  function actions(task) {
    const status = upper(task.status);
    const buttons = [];
    const run = (button, action, message) => async () => {
      button.classList.add("is-busy");
      try {
        await action();
        toast(message, "ok");
        await load();
        onChanged?.();
      } catch (error) {
        toastError(error);
        button.classList.remove("is-busy");
      }
    };

    buttons.push(
      h(
        "button",
        {
          class: "btn btn-sm",
          type: "button",
          onClick: async () => {
            await load();
            onChanged?.();
          },
        },
        icon("refresh"),
        "Refresh",
      ),
    );
    if (QUEUED.has(status) && !task.paused) {
      const button = h("button", { class: "btn btn-sm", type: "button" }, icon("pause"), "Pause task");
      button.addEventListener(
        "click",
        run(button, () => api(`/tasks/${task.id}/pause`, { method: "POST" }), "Task paused"),
      );
      buttons.push(button);
    }
    if (task.paused) {
      const button = h("button", { class: "btn btn-sm", type: "button" }, icon("play"), "Resume task");
      button.addEventListener(
        "click",
        run(button, () => api(`/tasks/${task.id}/resume`, { method: "POST" }), "Task resumed"),
      );
      buttons.push(button);
    }
    if (!TERMINAL.has(status)) {
      const button = h(
        "button",
        { class: "btn btn-sm btn-danger", type: "button" },
        icon("stop"),
        "Cancel task",
      );
      button.addEventListener("click", async () => {
        const confirmed = await confirmDialog({
          title: "Cancel this task?",
          message:
            "The task is cancelled and its dependents are blocked. An in-flight attempt is aborted by the engine.",
          confirmLabel: "Cancel task",
          danger: true,
        });
        if (!confirmed) return;
        button.classList.add("is-busy");
        try {
          const result = await api(`/tasks/${task.id}/cancel`, { method: "POST" });
          toast(
            result.blocked_dependents?.length
              ? `Task cancelled · ${result.blocked_dependents.length} dependent(s) blocked`
              : "Task cancelled",
            "ok",
          );
          await load();
          onChanged?.();
        } catch (error) {
          toastError(error);
          button.classList.remove("is-busy");
        }
      });
      buttons.push(button);
    }
    if (status === "BLOCKED") {
      const button = h("button", { class: "btn btn-sm", type: "button" }, icon("bolt"), "Retry");
      button.addEventListener("click", () => {
        const reset = h("input", { type: "checkbox" });
        openModal({
          title: "Re-open this blocked task",
          body: h(
            "div",
            {},
            h("p", {
              class: "muted",
              text: "Retry moves a BLOCKED task back to PENDING. FAILED tasks require a replan.",
            }),
            h(
              "label",
              { class: "checkbox" },
              reset,
              h("span", { text: "Reset attempt counters and budget (explicit and audited)" }),
            ),
          ),
          actions: [
            { label: "Cancel" },
            {
              label: "Retry task",
              kind: "primary",
              onClick: async () => {
                try {
                  await api(`/tasks/${task.id}/retry`, {
                    method: "POST",
                    body: { reset_budget: reset.checked },
                  });
                  toast("Task re-opened", "ok");
                  await load();
                  onChanged?.();
                } catch (error) {
                  toastError(error);
                }
              },
            },
          ],
        });
      });
      buttons.push(button);
    }
    return buttons;
  }

  function render() {
    stopStream(LOG_STREAM_KEY);
    replace(titleSlot, task.title);
    replace(keySlot, task.key);
    keySlot.className = "mono small muted";
    replace(statusSlot, statusBadge(task.status));

    const summaries = h(
      "div",
      { class: "grid grid-4" },
      h("div", { class: "stat" }, h("div", { class: "stat-label", text: "Status" }), h("div", { class: "stat-value small", text: titleCase(task.status) })),
      h("div", { class: "stat" }, h("div", { class: "stat-label", text: "Attempts" }), h("div", { class: "stat-value", text: String(task.attempt_count) })),
      h("div", { class: "stat" }, h("div", { class: "stat-label", text: "Priority" }), h("div", { class: "stat-value", text: String(task.priority) })),
      h("div", { class: "stat" }, h("div", { class: "stat-label", text: "Timeout" }), h("div", { class: "stat-value small", text: fmtDuration(task.timeout_seconds) })),
    );

    const details = h(
      "div",
      { class: "card" },
      h(
        "div",
        { class: "card-head" },
        h("div", { class: "card-title", text: "Task" }),
        h(
          "button",
          {
            class: "link-button small",
            type: "button",
            onClick: () => copyText(task.key, "Task key copied"),
          },
          "copy key",
        ),
      ),
      h(
        "div",
        { class: "card-body" },
        task.blocked_reason
          ? h("div", { class: "error-panel" }, h("div", { class: "error-title", text: task.blocked_reason }))
          : null,
        task.description ? h("p", { class: "muted", text: task.description }) : null,
        task.instructions
          ? h("pre", { class: "code-block", text: task.instructions })
          : h("div", { class: "hint", text: "No additional instructions." }),
        h("div", { class: "divider" }),
        h(
          "dl",
          { class: "kv" },
          h("dt", { text: "Dependencies" }),
          h(
            "dd",
            {},
            task.dependencies?.length
              ? h(
                  "span",
                  {},
                  task.dependencies.map((dep) =>
                    h("span", { class: "chip", text: dep.slice(0, 10) }),
                  ),
                )
              : "—",
          ),
          h("dt", { text: "Updated" }),
          h("dd", { class: "muted small", text: `${fmtDate(task.updated_at)} (${fmtRelative(task.updated_at)})` }),
          h("dt", { text: "Retry after" }),
          h("dd", { class: "muted small", text: task.retry_not_before ? fmtDate(task.retry_not_before) : "—" }),
        ),
        task.success_criteria?.length
          ? h(
              "div",
              {},
              h("div", { class: "divider" }),
              h("div", { class: "section-title", text: "Success criteria" }),
              h(
                "ul",
                { class: "list-clean" },
                task.success_criteria.map((criterion) => h("li", { text: criterion })),
              ),
            )
          : null,
        task.expected_files?.length || task.restricted_files?.length
          ? h(
              "div",
              {},
              h("div", { class: "divider" }),
              h(
                "div",
                { class: "kv" },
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
              ),
            )
          : null,
        h("div", { class: "divider" }),
        h("div", { class: "section-title", text: "Validation checks" }),
        h("div", { class: "divider" }),
        checkTable(task.checks || []),
      ),
    );

    const attempts = h(
      "div",
      { class: "card" },
      h("div", { class: "card-head" }, h("div", { class: "card-title", text: "Attempts" })),
      h(
        "div",
        { class: "card-body" },
        task.attempts?.length
          ? h(
              "ul",
              { class: "timeline" },
              task.attempts.map((attempt) =>
                attemptItem(attempt, (number) => selectAttempt(number, true), task.id),
              ),
            )
          : h("div", { class: "hint", text: "No attempts have been recorded." }),
      ),
    );

    replace(
      body,
      h(
        "div",
        { class: "grid" },
        h("div", { class: "page-actions" }, actions(task)),
        summaries,
        details,
        failureBlock(task.failure),
        attempts,
        logSection(),
      ),
    );
  }

  async function load() {
    try {
      task = await api(`/tasks/${initialTask.id}`);
      if (!closed) render();
    } catch (error) {
      if (!closed) replace(body, errorPanel(error, { retry: load }));
    }
  }

  overlay.addEventListener("click", (event) => {
    if (event.target === overlay) close();
  });
  document.addEventListener("keydown", onKey);
  window.addEventListener("ds:teardown", onTeardown);
  document.body.append(overlay);
  void load();

  return { close, refresh: load };
}
