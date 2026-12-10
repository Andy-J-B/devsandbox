/* System page: engine, host resources, budgets, and storage maintenance. */

import {
  api,
  confirmDialog,
  emptyState,
  errorPanel,
  fmtBytes,
  fmtDate,
  fmtNumber,
  fmtRelative,
  h,
  icon,
  loadingBlock,
  openModal,
  replace,
  startPolling,
  toast,
  toastError,
  titleCase,
} from "../lib.mjs";

const POLL_KEY = "system-status";

function pressureTone(pressure) {
  if (pressure === "critical") return "bad";
  if (pressure === "elevated") return "warn";
  return "ok";
}

function stat(label, value, hint) {
  return h(
    "div",
    { class: "stat" },
    h("div", { class: "stat-label", text: label }),
    h("div", { class: "stat-value", text: String(value) }),
    hint ? h("div", { class: "stat-hint", text: hint }) : null,
  );
}

function resourceCard(resources) {
  if (!resources) {
    return h(
      "div",
      { class: "card" },
      h("div", { class: "card-head" }, h("div", { class: "card-title", text: "Host resources" })),
      h("div", { class: "card-body" }, emptyState("No sample", "The host monitor is unavailable.")),
    );
  }
  return h(
    "div",
    { class: "card" },
    h("div", { class: "card-head" }, h("div", { class: "card-title", text: "Host resources" })),
    h(
      "div",
      { class: "card-body" },
      h(
        "dl",
        { class: "kv" },
        h("dt", { text: "CPU" }),
        h("dd", { text: `${resources.cpu_percent.toFixed(1)}% of ${resources.cpu_count} cores` }),
        h("dt", { text: "Memory" }),
        h("dd", {
          text: `${resources.memory_used_percent.toFixed(1)}% used · ${fmtNumber(
            resources.memory_available_mb,
          )} MiB free of ${fmtNumber(resources.memory_total_mb)} MiB`,
        }),
        h("dt", { text: "Disk free" }),
        h("dd", {
          text:
            `${fmtBytes(resources.disk_free_mb * 1024 * 1024)} host` +
            (resources.docker_disk_free_mb !== null
              ? ` · ${fmtBytes(resources.docker_disk_free_mb * 1024 * 1024)} docker`
              : ""),
        }),
        h("dt", { text: "Load average" }),
        h("dd", { class: "mono small", text: (resources.load_avg || []).map((n) => n.toFixed(2)).join(" / ") }),
        h("dt", { text: "Processes" }),
        h("dd", { text: fmtNumber(resources.process_count) }),
        h("dt", { text: "Sampled" }),
        h("dd", { class: "muted small", text: resources.sampled_at ? fmtRelative(resources.sampled_at) : "—" }),
      ),
    ),
  );
}

function statusCard(status) {
  const engine = status.engine;
  return h(
    "div",
    { class: "card" },
    h("div", { class: "card-head" }, h("div", { class: "card-title", text: "Engine" })),
    h(
      "div",
      { class: "card-body" },
      h(
        "div",
        { class: "page-actions" },
        h(
          "span",
          { class: `badge tone-${pressureTone(status.pressure)}` },
          `Pressure: ${titleCase(status.pressure)}`,
        ),
        h(
          "span",
          { class: `badge ${engine.paused ? "tone-warn" : "tone-ok"}` },
          engine.paused ? "Paused" : "Running",
        ),
        engine.lease_holder
          ? h("span", { class: "chip", text: `lease: ${engine.lease_holder}` })
          : null,
      ),
      h("div", { class: "divider" }),
      h(
        "dl",
        { class: "kv" },
        h("dt", { text: "Version" }),
        h("dd", { class: "mono small", text: status.version }),
        h("dt", { text: "Projects" }),
        h("dd", { text: fmtNumber(status.projects) }),
        h("dt", { text: "Attempts total" }),
        h("dd", { text: fmtNumber(engine.attempts_total) }),
        h("dt", { text: "Last round" }),
        h("dd", {
          class: "muted small",
          text: engine.last_round_at ? `${fmtDate(engine.last_round_at)} (${fmtRelative(engine.last_round_at)})` : "—",
        }),
        h("dt", { text: "API" }),
        h("dd", {
          class: "mono small",
          text: `${status.api.host}:${status.api.port} · auth required`,
        }),
      ),
      h("div", { class: "divider" }),
      h("div", { class: "section-title", text: `Running (${engine.running.length})` }),
      engine.running.length
        ? h(
            "ul",
            { class: "list-clean small mono" },
            engine.running.map((task) => h("li", { text: task })),
          )
        : h("div", { class: "hint", text: "No attempts are running." }),
      h("div", { class: "divider" }),
      h("div", { class: "section-title", text: `Ready queue (${engine.ready_queue.length})` }),
      engine.ready_queue.length
        ? h(
            "ul",
            { class: "list-clean small mono" },
            engine.ready_queue.slice(0, 25).map((task) => h("li", { text: task })),
          )
        : h("div", { class: "hint", text: "The ready queue is empty." }),
      Object.keys(engine.deferred || {}).length
        ? h(
            "div",
            {},
            h("div", { class: "divider" }),
            h("div", { class: "section-title", text: "Deferred" }),
            h(
              "dl",
              { class: "kv small" },
              Object.entries(engine.deferred).map(([task, reason]) => [
                h("dt", { class: "mono", text: task }),
                h("dd", { class: "muted", text: reason }),
              ]),
            ),
          )
        : null,
    ),
  );
}

function storageCard(storage, onRefresh) {
  const categories = Object.entries(storage.categories || {});
  return h(
    "div",
    { class: "card" },
    h(
      "div",
      { class: "card-head" },
      h("div", { class: "card-title", text: "Storage" }),
      h(
        "button",
        { class: "btn btn-sm", type: "button", onClick: () => onRefresh() },
        icon("refresh"),
        "Refresh",
      ),
    ),
    h(
      "div",
      { class: "card-body" },
      h(
        "div",
        { class: "grid grid-3" },
        stat("Data root", fmtBytes(storage.total_bytes), storage.data_root),
        stat(
          "Filesystem free",
          fmtBytes(storage.filesystem_free_bytes),
          `${fmtBytes(storage.filesystem_used_bytes)} used of ${fmtBytes(storage.filesystem_total_bytes)}`,
        ),
        stat("Collected", fmtRelative(storage.collected_at), fmtDate(storage.collected_at)),
      ),
      webkitBar(storage),
      categories.length
        ? h(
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
                  h("th", { text: "Category" }),
                  h("th", { text: "Size" }),
                  h("th", { text: "Files" }),
                  h("th", { text: "Entries" }),
                  h("th", { text: "Oldest" }),
                  h("th", { text: "Newest" }),
                ),
              ),
              h(
                "tbody",
                {},
                categories.map(([name, usage]) =>
                  h(
                    "tr",
                    {},
                    h("td", { class: "mono small", text: name }),
                    h("td", { text: fmtBytes(usage.bytes) }),
                    h("td", { class: "muted small", text: fmtNumber(usage.files) }),
                    h("td", { class: "muted small", text: fmtNumber(usage.entries) }),
                    h("td", { class: "muted small nowrap", text: usage.oldest_mtime ? fmtRelative(usage.oldest_mtime) : "—" }),
                    h("td", { class: "muted small nowrap", text: usage.newest_mtime ? fmtRelative(usage.newest_mtime) : "—" }),
                  ),
                ),
              ),
            ),
          )
        : h("div", { class: "hint", text: "No data-root categories were found." }),
    ),
  );
}

function webkitBar(storage) {
  const total = storage.filesystem_total_bytes || 0;
  if (!total) return null;
  const used = Math.min(100, Math.max(0, (storage.filesystem_used_bytes / total) * 100));
  return h("progress", {
    class: "storage-bar",
    max: 100,
    value: used.toFixed(1),
    title: `${used.toFixed(1)}% of the filesystem is used`,
  });
}

function gcResultModal(report, title) {
  openModal({
    title,
    body: h(
      "div",
      { class: "grid" },
      h(
        "dl",
        { class: "kv" },
        h("dt", { text: "Mode" }),
        h("dd", { text: report.dry_run ? "Preview (no changes)" : "Applied" }),
        h("dt", { text: "Paths" }),
        h("dd", { text: fmtNumber(report.removed_paths.length) }),
        h("dt", { text: "Reclaimed" }),
        h("dd", { text: fmtBytes(report.bytes_reclaimed) }),
        h("dt", { text: "Skipped active" }),
        h("dd", { text: fmtNumber(report.skipped_active) }),
      ),
      report.removed_paths.length
        ? h(
            "details",
            { class: "timeline-body" },
            h("summary", { text: "Paths" }),
            h("pre", { class: "json", text: report.removed_paths.join("\n") }),
          )
        : null,
      report.errors.length
        ? h(
            "div",
            { class: "error-panel" },
            h("div", { class: "error-title", text: `${report.errors.length} error(s)` }),
            h("pre", { class: "json", text: report.errors.join("\n") }),
          )
        : null,
    ),
    actions: [{ label: "Close" }],
  });
}

async function runGc(button, dryRun, reload) {
  button.classList.add("is-busy");
  try {
    const report = await api("/system/gc", {
      method: "POST",
      query: { dry_run: dryRun ? "true" : "false" },
    });
    gcResultModal(report, dryRun ? "Cleanup preview" : "Garbage collection complete");
    if (!dryRun) {
      toast(
        `Reclaimed ${fmtBytes(report.bytes_reclaimed)} across ${report.removed_paths.length} path(s)`,
        "ok",
      );
      reload();
    }
  } catch (error) {
    toastError(error);
  } finally {
    button.classList.remove("is-busy");
  }
}

export function renderSystemPage() {
  const container = h("div", { class: "grid" }, loadingBlock("Loading system status…"));
  let storage = null;
  let status = null;

  const preview = h(
    "button",
    { class: "btn btn-sm", type: "button", disabled: true },
    icon("list"),
    "Preview cleanup",
  );
  const collect = h(
    "button",
    { class: "btn btn-sm btn-danger", type: "button", disabled: true },
    icon("trash"),
    "Run GC",
  );
  preview.addEventListener("click", () => runGc(preview, true, refreshAll));
  collect.addEventListener("click", async () => {
    const confirmed = await confirmDialog({
      title: "Run garbage collection?",
      message:
        "Retention rules delete expired logs, workspaces, artifacts, and caches under the data root. Active attempts are skipped. Run a preview first if you are unsure.",
      confirmLabel: "Run GC",
      danger: true,
    });
    if (confirmed) await runGc(collect, false, refreshAll);
  });

  async function loadStatus() {
    try {
      status = await api("/system/status");
    } catch (error) {
      replace(container, errorPanel(error, { retry: refreshAll }));
      return false;
    }
    return true;
  }

  async function loadStorage() {
    try {
      storage = await api("/system/storage");
    } catch (error) {
      replace(container, errorPanel(error, { retry: refreshAll }));
      return false;
    }
    return true;
  }

  async function refreshAll() {
    const ok = await Promise.all([loadStatus(), loadStorage()]);
    if (!ok.every(Boolean) || !status || !storage) return;
    preview.disabled = false;
    collect.disabled = false;
    const previous = container.querySelector(".system-body");
    const body = h(
      "div",
      { class: "system-body grid" },
      h(
        "div",
        { class: "grid grid-4" },
        stat("Pressure", titleCase(status.pressure), "scheduler admission"),
        stat("Projects", fmtNumber(status.projects), "tracked in the database"),
        stat("Running", fmtNumber(status.engine.running.length), "active attempts"),
        stat("Ready", fmtNumber(status.engine.ready_queue.length), "queued tasks"),
      ),
      h(
        "div",
        { class: "grid grid-2" },
        statusCard(status),
        resourceCard(status.resources),
      ),
      storageCard(storage, refreshAll),
    );
    if (previous) previous.replaceWith(body);
    else replace(container, body);
  }

  void refreshAll().then(() => {
    startPolling(POLL_KEY, 5000, async () => {
      if (document.hidden) return;
      await refreshAll();
    });
  });

  const view = h(
    "div",
    { class: "page" },
    h(
      "div",
      { class: "page-head" },
      h(
        "div",
        {},
        h("h1", { class: "page-title", text: "System" }),
        h("p", {
          class: "page-sub",
          text: "Engine state, host resources, budgets, and data-root storage.",
        }),
      ),
      h(
        "div",
        { class: "page-actions" },
        h(
          "button",
          { class: "btn", type: "button", onClick: () => refreshAll() },
          icon("refresh"),
          "Refresh",
        ),
        preview,
        collect,
      ),
    ),
    container,
  );
  return view;
}
