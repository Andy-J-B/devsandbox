/* DevSandbox web UI entry point: session handling, app shell, and routing. */

import {
  api,
  clearToken,
  getToken,
  h,
  icon,
  replace,
  setToken,
  stopBackground,
} from "./lib.mjs";

const root = document.getElementById("app");

const state = {
  route: null,
  nav: null,
  pageHost: null,
};

/* --------------------------------- session -------------------------------- */

function signOut(message) {
  stopBackground();
  clearToken();
  renderLogin(message);
}

function loginView(message) {
  const tokenInput = h("input", {
    class: "input",
    type: "password",
    name: "token",
    autocomplete: "off",
    spellcheck: "false",
    placeholder: "DEVSANDBOX_API_TOKEN",
    required: true,
  });
  const remember = h("input", { type: "checkbox", name: "remember" });
  const errorSlot = h("div", {});
  const submit = h(
    "button",
    { class: "btn btn-primary", type: "submit" },
    icon("shield"),
    "Sign in",
  );

  const form = h(
    "form",
    {
      onSubmit: async (event) => {
        event.preventDefault();
        const token = tokenInput.value.trim();
        if (!token) {
          replace(errorSlot, h("div", { class: "form-error", text: "Enter an API token." }));
          return;
        }
        submit.classList.add("is-busy");
        submit.disabled = true;
        replace(errorSlot);
        const previous = getToken();
        setToken(token, remember.checked);
        try {
          await api("/projects");
          if (location.hash && location.hash !== "#/") location.hash = "#/";
          renderShell();
        } catch (error) {
          if (previous) setToken(previous, false);
          else clearToken();
          replace(
            errorSlot,
            h("div", {
              class: "form-error",
              text:
                error.status === 401
                  ? "That token was rejected by the API."
                  : error.message || "Could not reach the API.",
            }),
          );
        } finally {
          submit.classList.remove("is-busy");
          submit.disabled = false;
        }
      },
    },
    h(
      "label",
      { class: "field" },
      h("span", { class: "label" }, "API token", h("span", { class: "req", text: "*" })),
      tokenInput,
      h("span", {
        class: "hint",
        text: "The same bearer token you pass to the CLI and curl (DEVSANDBOX_API_TOKEN).",
      }),
    ),
    errorSlot,
    h(
      "label",
      { class: "checkbox" },
      remember,
      h("span", {}, "Keep me signed in on this browser"),
    ),
    h("div", { class: "divider" }),
    submit,
  );

  return h(
    "div",
    { class: "login" },
    h(
      "div",
      { class: "login-card" },
      h(
        "div",
        { class: "login-head" },
        h("span", { class: "brand-mark", text: "DS" }),
        h(
          "div",
          {},
          h("div", { class: "login-title", text: "DevSandbox" }),
          h("div", { class: "login-sub", text: "Sandboxed coding-agent control plane" }),
        ),
      ),
      message ? h("div", { class: "form-error", text: message }) : null,
      form,
      h("p", {
        class: "login-note",
        text:
          "The token is kept in this browser only (session storage by default, local " +
          "storage if you choose to stay signed in). It is sent as an Authorization " +
          "header to this origin and never placed in a URL.",
      }),
    ),
  );
}

function renderLogin(message) {
  state.route = null;
  replace(root, loginView(message));
}

/* ---------------------------------- shell --------------------------------- */

const NAV = [
  { key: "projects", label: "Projects", href: "#/", icon: "projects" },
  { key: "system", label: "System", href: "#/system", icon: "system" },
];

function shellView() {
  const navLinks = new Map();
  const nav = h(
    "nav",
    { class: "nav", "aria-label": "Primary" },
    h("div", { class: "nav-section", text: "Control plane" }),
    NAV.map((item) => {
      const link = h(
        "a",
        { class: "nav-link", href: item.href, dataset: { nav: item.key } },
        icon(item.icon),
        item.label,
      );
      navLinks.set(item.key, link);
      return link;
    }),
  );
  const pageHost = h("main", { class: "main", id: "main" });
  const shell = h(
    "div",
    { class: "shell" },
    h(
      "aside",
      { class: "sidebar" },
      h(
        "a",
        { class: "brand", href: "#/" },
        h("span", { class: "brand-mark", text: "DS" }),
        h(
          "span",
          { class: "brand-text" },
          h("span", { class: "brand-name", text: "DevSandbox" }),
          h("span", { class: "brand-sub", text: "Control plane" }),
        ),
      ),
      nav,
      h("div", { class: "sidebar-spacer" }),
      h(
        "div",
        { class: "sidebar-foot" },
        h(
          "div",
          { class: "connection" },
          h("span", { class: "dot ok" }),
          h("span", { text: "API session active" }),
        ),
        h(
          "button",
          {
            class: "btn btn-sm btn-ghost",
            type: "button",
            onClick: () => signOut(),
          },
          "Sign out",
        ),
      ),
    ),
    pageHost,
  );
  return { shell, pageHost, navLinks };
}

function renderShell() {
  const view = shellView();
  state.nav = view.navLinks;
  replace(root, view.shell);
  state.pageHost = view.pageHost;
  route();
}

/* --------------------------------- routing -------------------------------- */

function parseRoute() {
  const raw = location.hash.replace(/^#/, "") || "/";
  const parts = raw.split("/").filter(Boolean);
  if (parts[0] === "system") return { name: "system" };
  if (parts[0] === "plans" && parts[1]) return { name: "plan", id: parts[1] };
  if (parts[0] === "projects" && parts[1]) {
    return { name: "project", id: parts[1], tab: parts[2] || "overview" };
  }
  return { name: "projects" };
}

function setActiveNav(key) {
  for (const [name, link] of state.nav || []) {
    link.classList.toggle("active", name === key);
  }
}

async function renderProjectsPage() {
  replace(
    state.pageHost,
    h(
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
            text: "Read-only overview of the projects this DevSandbox instance is tracking.",
          }),
        ),
      ),
      h(
        "div",
        { class: "card" },
        h(
          "div",
          { class: "empty" },
          h("div", { class: "empty-title", text: "Dashboard coming up" }),
          h("div", {
            class: "empty-hint",
            text: "Sign-in works. The project dashboard is the next piece of this change.",
          }),
        ),
      ),
    ),
  );
}

function renderSystemPage() {
  replace(
    state.pageHost,
    h(
      "div",
      { class: "page" },
      h(
        "div",
        { class: "page-head" },
        h(
          "div",
          {},
          h("h1", { class: "page-title", text: "System" }),
          h("p", { class: "page-sub", text: "Engine, host resources, and storage." }),
        ),
      ),
      h(
        "div",
        { class: "card" },
        h("div", { class: "empty" }, h("div", { class: "empty-title", text: "Coming up" })),
      ),
    ),
  );
}

function route() {
  if (!getToken()) {
    renderLogin();
    return;
  }
  if (!state.pageHost) {
    renderShell();
    return;
  }
  stopBackground();
  const next = parseRoute();
  state.route = next;
  if (next.name === "system") {
    setActiveNav("system");
    renderSystemPage();
  } else {
    setActiveNav("projects");
    renderProjectsPage();
  }
  window.scrollTo({ top: 0 });
}

/* ----------------------------------- boot --------------------------------- */

window.addEventListener("hashchange", route);
window.addEventListener("ds:unauthorized", (event) => {
  stopBackground();
  clearToken();
  renderLogin((event.detail && event.detail.message) || "Sign in again.");
});

if (getToken()) renderShell();
else renderLogin();

// Exported for views added in later modules; keeps the router in one place.
export { route, renderShell };
