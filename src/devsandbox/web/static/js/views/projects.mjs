/* Projects dashboard and project submission flow. */

import {
  api,
  emptyState,
  errorPanel,
  fmtRelative,
  h,
  icon,
  loadingBlock,
  navigate,
  openModal,
  replace,
  shortId,
  statusBadge,
  titleCase,
  toast,
  upper,
} from "../lib.mjs";

const SPEC_TEMPLATE = `name: my-project
mode: supervised
repo:
  path: /absolute/path/to/your/repo
  ref: main
goals:
  - Describe the outcome you want the agent to build
requirements:
  - Keep existing behaviour and tests passing
validation:
  commands:
    - name: tests
      run: pytest -q
      required: true
`;

const STATUS_FILTERS = [
  "all",
  "executing",
  "awaiting_approval",
  "paused",
  "completed",
  "failed",
  "cancelled",
  "loaded",
];

function repoLabel(project) {
  return project.repo_source || project.repo_path || "—";
}

function progressCell(counts) {
  const total = Number(counts?.total || 0);
  const completed = Number(counts?.completed || 0);
  const failed = Number(counts?.failed || 0);
  return h(
    "div",
    { class: "cell-title" },
    h(
      "div",
      { class: "t" },
      h("progress", {
        class: "progress",
        max: Math.max(total, 1),
        value: completed,
        title: `${completed} of ${total} tasks completed`,
      }),
    ),
    h("div", {
      class: "k",
      text: `${completed}/${total} completed${failed ? ` · ${failed} failed` : ""}`,
    }),
  );
}

function projectRow(project) {
  const modeTone = project.mode === "autonomous" ? "tone-purple" : "tone-muted";
  return h(
    "tr",
    {
      class: "row-click",
      tabindex: "0",
      role: "link",
      "aria-label": `Open project ${project.name}`,
      onClick: () => navigate(`/projects/${project.id}`),
      onKeydown: (event) => {
        if (event.key === "Enter") navigate(`/projects/${project.id}`);
      },
    },
    h(
      "td",
      {},
      h(
        "div",
        { class: "cell-title" },
        h("span", { class: "t", text: project.name }),
        h("span", { class: "k", text: shortId(project.id, 10) }),
      ),
    ),
    h("td", {}, statusBadge(project.status)),
    h("td", {}, h("span", { class: `badge ${modeTone}`, text: titleCase(project.mode) })),
    h("td", {}, progressCell(project.counts)),
    h(
      "td",
      { class: "muted small truncate", title: repoLabel(project) },
      repoLabel(project),
    ),
    h("td", { class: "muted small nowrap", text: fmtRelative(project.updated_at) }),
    h("td", { class: "right" }, h("span", { class: "faint", text: "›" })),
  );
}

export function openNewProjectDialog() {
  const specInput = h("textarea", {
    class: "textarea",
    name: "spec_yaml",
    rows: "16",
    spellcheck: "false",
    value: SPEC_TEMPLATE,
  });
  const repoInput = h("input", {
    class: "input",
    type: "text",
    name: "repo",
    placeholder: "/path/to/repo or https://host/org/repo.git (optional)",
  });
  const errorSlot = h("div", {});
  const submit = h("button", { class: "btn btn-primary", type: "submit" }, icon("plus"), "Create project");

  const form = h(
    "form",
    {
      onSubmit: async (event) => {
        event.preventDefault();
        const specYaml = specInput.value.trim();
        if (!specYaml) {
          replace(errorSlot, h("div", { class: "form-error", text: "The spec must not be empty." }));
          return;
        }
        submit.classList.add("is-busy");
        submit.disabled = true;
        replace(errorSlot);
        const payload = { spec_yaml: specYaml };
        const repo = repoInput.value.trim();
        if (repo) payload.repo = repo;
        try {
          const project = await api("/projects", { method: "POST", body: payload });
          dialog.close();
          toast(`Project “${project.name}” created`, "ok");
          navigate(`/projects/${project.id}`);
        } catch (error) {
          replace(errorSlot, errorPanel(error));
        } finally {
          submit.classList.remove("is-busy");
          submit.disabled = false;
        }
      },
    },
    h(
      "div",
      { class: "grid grid-2" },
      h(
        "div",
        {},
        h(
          "label",
          { class: "field" },
          h("span", { class: "label" }, "Project spec", h("span", { class: "req", text: "*" })),
          specInput,
          h("span", {
            class: "hint",
            text: "YAML is validated by the server. Limits may only narrow instance policy.",
          }),
        ),
      ),
      h(
        "div",
        {},
        h(
          "label",
          { class: "field" },
          h("span", { class: "label", text: "Repository override" }),
          repoInput,
          h("span", {
            class: "hint",
            text: "Optional. A local path or Git URL; overrides repo in the spec for this submission.",
          }),
        ),
        h("div", { class: "hint" }, "See docs/spec.md for the full schema."),
      ),
    ),
    errorSlot,
    h("div", { class: "divider" }),
    h("div", { class: "inline-form" }, submit),
  );

  const dialog = openModal({
    title: "New project",
    wide: true,
    body: form,
  });
  return dialog;
}

export async function renderProjectsPage(host) {
  replace(host, h("div", { class: "page" }, loadingBlock("Loading projects…")));

  let projects;
  try {
    projects = await api("/projects");
  } catch (error) {
    replace(
      host,
      h(
        "div",
        { class: "page" },
        h("div", { class: "page-head" }, h("h1", { class: "page-title", text: "Projects" })),
        errorPanel(error, { retry: () => renderProjectsPage(host) }),
      ),
    );
    return;
  }

  document.title = "Projects · DevSandbox";

  const search = h("input", {
    class: "input",
    type: "search",
    placeholder: "Filter by name, id, or repository…",
    "aria-label": "Filter projects",
  });
  const statusFilter = h(
    "select",
    { class: "select", "aria-label": "Filter by status" },
    STATUS_FILTERS.map((value) =>
      h("option", { value, text: value === "all" ? "All statuses" : titleCase(value) }),
    ),
  );
  const tableBody = h("tbody", {});
  const tableWrap = h(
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
          h("th", { text: "Project" }),
          h("th", { text: "Status" }),
          h("th", { text: "Mode" }),
          h("th", { text: "Tasks" }),
          h("th", { text: "Repository" }),
          h("th", { text: "Updated" }),
          h("th", { text: "" }),
        ),
      ),
      tableBody,
    ),
  );
  const resultsLine = h("div", { class: "hint" });

  const applyFilter = () => {
    const query = search.value.trim().toLowerCase();
    const status = statusFilter.value;
    const rows = projects.filter((project) => {
      if (status !== "all" && String(project.status).toLowerCase() !== status) return false;
      if (!query) return true;
      const haystack = `${project.name} ${project.id} ${repoLabel(project)}`.toLowerCase();
      return haystack.includes(query);
    });
    replace(tableBody, rows.map(projectRow));
    if (!rows.length) {
      const tr = h(
        "tr",
        {},
        h(
          "td",
          { colspan: "7" },
          emptyState(
            projects.length ? "No projects match this filter" : "No projects yet",
            projects.length
              ? "Clear the search or status filter."
              : "Submit a spec to create your first project.",
          ),
        ),
      );
      tableBody.append(tr);
    }
    resultsLine.textContent = `${rows.length} of ${projects.length} project${
      projects.length === 1 ? "" : "s"
    }`;
  };

  search.addEventListener("input", applyFilter);
  statusFilter.addEventListener("change", applyFilter);

  const counts = projects.reduce(
    (acc, project) => {
      acc.total += 1;
      const status = upper(project.status);
      if (status === "EXECUTING") acc.executing += 1;
      if (status === "AWAITING_APPROVAL") acc.awaiting += 1;
      if (["FAILED", "CANCELLED"].includes(status)) acc.problem += 1;
      return acc;
    },
    { total: 0, executing: 0, awaiting: 0, problem: 0 },
  );

  const page = h(
    "div",
    { class: "page" },
    h(
      "div",
      { class: "page-head" },
      h(
        "div",
        {},
        h("h1", { class: "page-title", text: "Projects" }),
        h("p", {
          class: "page-sub",
          text:
            `${counts.total} total · ${counts.executing} executing · ` +
            `${counts.awaiting} awaiting approval` +
            (counts.problem ? ` · ${counts.problem} failed/cancelled` : ""),
        }),
      ),
      h(
        "div",
        { class: "page-actions" },
        h(
          "button",
          {
            class: "btn",
            type: "button",
            onClick: () => renderProjectsPage(host),
          },
          icon("refresh"),
          "Refresh",
        ),
        h(
          "button",
          { class: "btn btn-primary", type: "button", onClick: () => openNewProjectDialog() },
          icon("plus"),
          "New project",
        ),
      ),
    ),
    h(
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
        resultsLine,
      ),
      projects.length
        ? tableWrap
        : h(
            "div",
            {},
            emptyState(
              "No projects yet",
              "Submit a project spec pointing at a Git repository (or a plain directory to import) to get started.",
              h(
                "button",
                {
                  class: "btn btn-primary",
                  type: "button",
                  onClick: () => openNewProjectDialog(),
                },
                icon("plus"),
                "Create your first project",
              ),
            ),
          ),
    ),
  );

  if (projects.length) applyFilter();
  replace(host, page);
}
