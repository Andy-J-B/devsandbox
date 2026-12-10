/* Shared DOM, API, formatting, and dialog helpers for the DevSandbox web UI.
   Pure browser code: no build step, no third-party dependencies. */

const API_PREFIX = "/v1";
const TOKEN_SESSION_KEY = "devsandbox.api_token";
const TOKEN_LOCAL_KEY = "devsandbox.api_token.remembered";

/* ------------------------------- DOM helpers ------------------------------ */

/**
 * Build an element. Only text is ever assigned from API data; `html` is
 * reserved for the static icon markup defined in this module.
 */
export function h(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = String(value);
    else if (key === "html") node.innerHTML = String(value);
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key === "value") node.value = value;
    else if (key === "checked") node.checked = Boolean(value);
    else if (key === "disabled") node.disabled = Boolean(value);
    else if (key.startsWith("on") && typeof value === "function") {
      node.addEventListener(key.slice(2).toLowerCase(), value);
    } else node.setAttribute(key, String(value));
  }
  append(node, children);
  return node;
}

function append(node, children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
}

export function clear(node) {
  node.replaceChildren();
  return node;
}

export function replace(node, ...children) {
  clear(node);
  append(node, children);
  return node;
}

const ICONS = {
  projects:
    '<path d="M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z" />',
  system:
    '<rect x="3" y="4" width="18" height="6" rx="1.5" /><rect x="3" y="14" width="18" height="6" rx="1.5" /><path d="M7 7h.01M7 17h.01" />',
  plus: '<path d="M12 5v14M5 12h14" />',
  refresh:
    '<path d="M20 11a8 8 0 1 0-2.3 6.3M20 4v7h-7" />',
  play: '<path d="m8 5 11 7-11 7z" />',
  pause: '<path d="M9 5v14M15 5v14" />',
  stop: '<rect x="6" y="6" width="12" height="12" rx="1.5" />',
  back: '<path d="M19 12H5m6-6-6 6 6 6" />',
  chevron: '<path d="m9 6 6 6-6 6" />',
  copy: '<rect x="9" y="9" width="11" height="11" rx="2" /><path d="M5 15V5a2 2 0 0 1 2-2h8" />',
  download: '<path d="M12 3v12m0 0 4-4m-4 4-4-4M4 19h16" />',
  close: '<path d="M6 6l12 12M18 6 6 18" />',
  check: '<path d="m4 12 5 5L20 6" />',
  alert: '<path d="M12 3 2 20h20L12 3Z" /><path d="M12 9v5m0 3h.01" />',
  clock: '<circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 2" />',
  list: '<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01" />',
  shield: '<path d="M12 3 5 6v6c0 4 3 7 7 9 4-2 7-5 7-9V6l-7-3Z" />',
  layers: '<path d="m12 3 9 5-9 5-9-5 9-5Z" /><path d="m3 13 9 5 9-5" />',
  file: '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8l-5-5Z" /><path d="M14 3v5h5" />',
  terminal: '<rect x="3" y="4" width="18" height="16" rx="2" /><path d="m7 9 3 3-3 3M13 15h4" />',
  branch: '<circle cx="6" cy="6" r="2.5" /><circle cx="6" cy="18" r="2.5" /><circle cx="18" cy="8" r="2.5" /><path d="M6 8.5v7M18 10.5c0 3-3 3.5-6 4.5" />',
  bolt: '<path d="M13 2 4 14h6l-1 8 9-12h-6l1-8Z" />',
  trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 14h10l1-14" />',
  activity: '<path d="M3 12h4l2-7 4 14 2-7h6" />',
  users: '<circle cx="9" cy="8" r="3.5" /><path d="M2.5 20c.7-3.3 3.3-5 6.5-5s5.8 1.7 6.5 5" /><path d="M17 5.5a3.5 3.5 0 0 1 0 7M18.5 15c2 .8 3.2 2.5 3.5 5" />',
  dot: '<circle cx="12" cy="12" r="4" />',
};

export function icon(name, size = 16) {
  const span = document.createElement("span");
  span.className = "icon";
  span.setAttribute("aria-hidden", "true");
  span.innerHTML =
    `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" ` +
    `stroke="currentColor" stroke-width="1.8" stroke-linecap="round" ` +
    `stroke-linejoin="round">${ICONS[name] || ICONS.dot}</svg>`;
  return span;
}

/* ------------------------------- formatting ------------------------------- */

export function titleCase(value) {
  return String(value ?? "")
    .toLowerCase()
    .replace(/_/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

export function upper(value) {
  return String(value ?? "").toUpperCase();
}

export function shortId(id, length = 8) {
  const value = String(id ?? "");
  return value.length > length ? value.slice(0, length) : value;
}

export function navigate(path) {
  const target = path.startsWith("#") ? path : `#${path}`;
  if (location.hash === target) window.dispatchEvent(new HashChangeEvent("hashchange"));
  else location.hash = target;
}

export function projectName(project) {
  return project && project.name ? project.name : "Project";
}

export function fmtDate(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function fmtRelative(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  const delta = (Date.now() - date.getTime()) / 1000;
  if (delta < 5) return "just now";
  if (delta < 60) return `${Math.floor(delta)}s ago`;
  if (delta < 3600) return `${Math.floor(delta / 60)}m ago`;
  if (delta < 86400) return `${Math.floor(delta / 3600)}h ago`;
  if (delta < 7 * 86400) return `${Math.floor(delta / 86400)}d ago`;
  return fmtDate(value);
}

export function fmtDuration(seconds) {
  const total = Math.max(0, Math.round(Number(seconds) || 0));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (hours > 0) return `${hours}h ${minutes}m`;
  if (minutes > 0) return `${minutes}m ${secs}s`;
  return `${secs}s`;
}

export function fmtBytes(value) {
  const bytes = Number(value) || 0;
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KiB", "MiB", "GiB", "TiB"];
  let amount = bytes / 1024;
  let index = 0;
  while (amount >= 1024 && index < units.length - 1) {
    amount /= 1024;
    index += 1;
  }
  return `${amount.toFixed(1)} ${units[index]}`;
}

export function fmtMoney(value) {
  const amount = Number(value) || 0;
  if (amount === 0) return "$0.00";
  if (amount < 0.01) return `$${amount.toFixed(6)}`;
  if (amount < 1) return `$${amount.toFixed(4)}`;
  return `$${amount.toFixed(2)}`;
}

export function fmtNumber(value) {
  return Number(value || 0).toLocaleString();
}

const TONES = {
  ok: new Set(["COMPLETED", "VALIDATED", "APPROVED", "ACTIVE", "SUCCEEDED", "PASSED"]),
  run: new Set([
    "EXECUTING",
    "RUNNING",
    "VALIDATING",
    "INTEGRATING",
    "SCHEDULED",
    "ANALYZING",
    "PLANNING",
    "READY",
  ]),
  warn: new Set([
    "AWAITING_APPROVAL",
    "PROPOSED",
    "PAUSED",
    "RETRY_WAIT",
    "BLOCKED",
    "WARNING",
  ]),
  bad: new Set(["FAILED", "REJECTED", "ERROR"]),
  muted: new Set(["PENDING", "LOADED", "CANCELLED", "SUPERSEDED"]),
};

export function statusTone(status) {
  const value = String(status || "").toUpperCase();
  for (const [tone, values] of Object.entries(TONES)) {
    if (values.has(value)) return tone;
  }
  return "muted";
}

export function statusBadge(status) {
  const tone = statusTone(status);
  const live = tone === "run";
  return h(
    "span",
    { class: `badge tone-${tone}` },
    live ? h("span", { class: "pulse" }) : null,
    titleCase(status),
  );
}

export function statCard(label, value, hint) {
  return h(
    "div",
    { class: "stat" },
    h("div", { class: "stat-label", text: label }),
    h("div", { class: "stat-value", text: value }),
    hint ? h("div", { class: "stat-hint", text: hint }) : null,
  );
}

export function loadingBlock(message = "Loading…") {
  return h("div", { class: "loading-row" }, h("span", { class: "spinner" }), message);
}

export function emptyState(title, hint, action) {
  return h(
    "div",
    { class: "empty" },
    h("div", { class: "empty-title", text: title }),
    hint ? h("div", { class: "empty-hint", text: hint }) : null,
    action || null,
  );
}

export class ApiError extends Error {
  constructor(status, code, message, details, requestId) {
    super(message || `Request failed (${status})`);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
    this.requestId = requestId;
  }
}

export function errorPanel(error, options = {}) {
  const message = error instanceof Error ? error.message : String(error);
  const code = error && error.code ? `${error.code} · HTTP ${error.status}` : "";
  return h(
    "div",
    { class: "error-panel" },
    h("div", { class: "error-title", text: message }),
    code ? h("div", { class: "small muted", text: code }) : null,
    error && error.details
      ? h(
          "details",
          {},
          h("summary", { text: "Details" }),
          h("pre", { class: "json", text: JSON.stringify(error.details, null, 2) }),
        )
      : null,
    options.retry
      ? h(
          "div",
          {},
          h("button", { class: "btn btn-sm", type: "button", onClick: options.retry }, "Retry"),
        )
      : null,
  );
}

/* --------------------------------- session -------------------------------- */

export function getToken() {
  return (
    window.sessionStorage.getItem(TOKEN_SESSION_KEY) ||
    window.localStorage.getItem(TOKEN_LOCAL_KEY) ||
    ""
  );
}

export function setToken(token, remember) {
  clearToken();
  if (remember) window.localStorage.setItem(TOKEN_LOCAL_KEY, token);
  else window.sessionStorage.setItem(TOKEN_SESSION_KEY, token);
}

export function clearToken() {
  window.sessionStorage.removeItem(TOKEN_SESSION_KEY);
  window.localStorage.removeItem(TOKEN_LOCAL_KEY);
}

/* ----------------------------------- API ---------------------------------- */

export function qs(params = {}) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === null || value === undefined || value === "") continue;
    search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

function authHeaders(extra = {}) {
  const token = getToken();
  return token ? { Authorization: `Bearer ${token}`, ...extra } : { ...extra };
}

async function readError(response) {
  let payload = null;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }
  const envelope = payload && typeof payload === "object" ? payload.error : null;
  const code = envelope && envelope.code ? String(envelope.code) : "request_failed";
  const message =
    envelope && envelope.message
      ? String(envelope.message)
      : `${response.status} ${response.statusText || "request failed"}`;
  return new ApiError(
    response.status,
    code,
    message,
    envelope ? envelope.details : null,
    payload && payload.request_id ? String(payload.request_id) : null,
  );
}

function handleUnauthorized(error) {
  if (error instanceof ApiError && error.status === 401 && getToken()) {
    window.dispatchEvent(
      new CustomEvent("ds:unauthorized", {
        detail: { message: "Your API token was rejected. Sign in again." },
      }),
    );
  }
}

export async function api(path, options = {}) {
  const { method = "GET", body, query, signal, headers } = options;
  const url = `${API_PREFIX}${path}${query ? qs(query) : ""}`;
  const init = { method, signal, headers: authHeaders({ Accept: "application/json", ...headers }) };
  if (body !== undefined) {
    init.body = JSON.stringify(body);
    init.headers["Content-Type"] = "application/json";
  }
  let response;
  try {
    response = await fetch(url, init);
  } catch (cause) {
    if (cause && cause.name === "AbortError") throw cause;
    throw new ApiError(0, "network_error", "Cannot reach the DevSandbox API", String(cause));
  }
  if (!response.ok) {
    const error = await readError(response);
    handleUnauthorized(error);
    throw error;
  }
  if (response.status === 204) return null;
  const text = await response.text();
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

export async function apiText(path, options = {}) {
  const { query, signal } = options;
  const url = `${API_PREFIX}${path}${query ? qs(query) : ""}`;
  const response = await fetch(url, {
    signal,
    headers: authHeaders({ Accept: "text/plain" }),
  });
  if (!response.ok) {
    const error = await readError(response);
    handleUnauthorized(error);
    throw error;
  }
  return response.text();
}

export async function apiDownload(path, options = {}) {
  const { query, signal } = options;
  const url = `${API_PREFIX}${path}${query ? qs(query) : ""}`;
  const response = await fetch(url, { signal, headers: authHeaders() });
  if (!response.ok) {
    const error = await readError(response);
    handleUnauthorized(error);
    throw error;
  }
  return response.blob();
}

export function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const anchor = h("a", { href: url, download: filename });
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 2000);
}

/* --------------------------------- streaming ------------------------------ */

function parseFrame(block) {
  const frame = { event: "message", data: "", id: null };
  for (const line of block.split("\n")) {
    if (!line || line.startsWith(":")) continue;
    const index = line.indexOf(":");
    const field = index === -1 ? line : line.slice(0, index);
    let value = index === -1 ? "" : line.slice(index + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "event") frame.event = value || "message";
    else if (field === "id") frame.id = value;
    else if (field === "data") frame.data = frame.data ? `${frame.data}\n${value}` : value;
  }
  let parsed = frame.data;
  try {
    parsed = frame.data ? JSON.parse(frame.data) : null;
  } catch {
    parsed = frame.data;
  }
  return { event: frame.event, id: frame.id, data: parsed };
}

async function followOnce(path, { onFrame, onOpen, signal }) {
  const response = await fetch(`${API_PREFIX}${path}`, {
    signal,
    headers: authHeaders({ Accept: "text/event-stream" }),
  });
  if (!response.ok) {
    const error = await readError(response);
    handleUnauthorized(error);
    throw error;
  }
  if (!response.body) throw new ApiError(0, "stream_failed", "The API did not return a stream");
  onOpen?.();
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
    let boundary = buffer.indexOf("\n\n");
    while (boundary !== -1) {
      const block = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      if (block.trim()) onFrame(parseFrame(block));
      boundary = buffer.indexOf("\n\n");
    }
  }
}

const streams = new Map();

/**
 * Follow a server-sent event stream and reconnect with backoff.
 *
 * `pathOrFactory` is either a path (including its query string) or a function
 * that returns one per connection, which lets resumable streams (attempt logs)
 * pass the last byte offset after a drop.
 */
export function startStream(key, pathOrFactory, handlers = {}) {
  stopStream(key);
  const controller = new AbortController();
  streams.set(key, controller);
  const { onFrame, onOpen, onError } = handlers;
  (async () => {
    let delay = 1000;
    while (!controller.signal.aborted) {
      const path = typeof pathOrFactory === "function" ? pathOrFactory() : pathOrFactory;
      try {
        await followOnce(path, {
          signal: controller.signal,
          onOpen,
          onFrame: (frame) => onFrame?.(frame),
        });
      } catch (error) {
        if (controller.signal.aborted) return;
        if (error instanceof ApiError && error.status === 401) return;
        onError?.(error);
      }
      if (controller.signal.aborted) return;
      await new Promise((resolve) => window.setTimeout(resolve, delay));
      delay = Math.min(delay * 2, 15000);
    }
  })();
  return controller;
}

export function stopStream(key) {
  const controller = streams.get(key);
  if (controller) {
    controller.abort();
    streams.delete(key);
  }
}

const timers = new Map();

/** Run `fn` immediately and then every `ms`; async calls never overlap. */
export function startPolling(key, ms, fn) {
  stopPolling(key);
  const entry = { stopped: false, timer: null };
  timers.set(key, entry);
  const run = async () => {
    if (entry.stopped) return;
    try {
      await fn();
    } catch {
      /* Views report their own errors; polling keeps going. */
    }
    if (entry.stopped) return;
    entry.timer = window.setTimeout(run, ms);
  };
  void run();
  return entry;
}

export function stopPolling(key) {
  const entry = timers.get(key);
  if (entry) {
    entry.stopped = true;
    if (entry.timer) window.clearTimeout(entry.timer);
    timers.delete(key);
  }
}

/** Stop every stream, timer, and modal opened by the previous view. */
export function stopBackground() {
  for (const key of [...streams.keys()]) stopStream(key);
  for (const key of [...timers.keys()]) stopPolling(key);
  window.dispatchEvent(new CustomEvent("ds:teardown"));
  for (const node of document.querySelectorAll(".modal-overlay, .drawer-overlay")) node.remove();
}

/* --------------------------------- toasts --------------------------------- */

function toastRoot() {
  let root = document.querySelector(".toasts");
  if (!root) {
    root = h("div", { class: "toasts", role: "status", "aria-live": "polite" });
    document.body.append(root);
  }
  return root;
}

export function toast(message, tone = "info", ttl = 5000) {
  const node = h("div", { class: `toast ${tone}`, text: message });
  toastRoot().append(node);
  window.setTimeout(() => node.remove(), ttl);
  return node;
}

export function toastError(error, fallback = "Request failed") {
  toast(error instanceof Error ? error.message : fallback, "bad", 7000);
}

/* --------------------------------- dialogs -------------------------------- */

export function openModal({ title, body, actions = [], wide = false, onClose }) {
  const overlay = h("div", { class: "modal-overlay" });
  const close = () => {
    overlay.remove();
    document.removeEventListener("keydown", onKey);
    onClose?.();
  };
  const onKey = (event) => {
    if (event.key === "Escape") close();
  };
  document.addEventListener("keydown", onKey);
  overlay.addEventListener("click", (event) => {
    if (event.target === overlay) close();
  });
  const footer = h("div", { class: "modal-foot" });
  for (const action of actions) {
    const button = h(
      "button",
      {
        class: `btn ${action.kind ? `btn-${action.kind}` : ""}`,
        type: "button",
        onClick: async (event) => {
          if (!action.onClick) {
            close();
            return;
          }
          const target = event.currentTarget;
          target.classList.add("is-busy");
          try {
            const result = await action.onClick({ close });
            if (result !== false) close();
          } finally {
            target.classList.remove("is-busy");
          }
        },
      },
      action.label,
    );
    footer.append(button);
  }
  const card = h(
    "div",
    { class: `modal${wide ? " wide" : ""}`, role: "dialog", "aria-modal": "true" },
    h(
      "div",
      { class: "modal-head" },
      h("div", { class: "modal-title", text: title }),
      h(
        "button",
        { class: "modal-close", type: "button", "aria-label": "Close", onClick: close },
        icon("close"),
      ),
    ),
    h("div", { class: "modal-body" }, typeof body === "function" ? body() : body),
    actions.length ? footer : null,
  );
  overlay.append(card);
  document.body.append(overlay);
  const focusable = card.querySelector("input, textarea, select, button.btn-primary");
  focusable?.focus();
  return { close, card, overlay };
}

export function confirmDialog({
  title = "Are you sure?",
  message,
  confirmLabel = "Confirm",
  danger = false,
}) {
  return new Promise((resolve) => {
    let settled = false;
    const done = (value) => {
      if (settled) return;
      settled = true;
      resolve(value);
    };
    const dialog = openModal({
      title,
      body: h("p", { class: "muted", text: message }),
      onClose: () => done(false),
      actions: [
        { label: "Cancel", onClick: () => done(false) },
        {
          label: confirmLabel,
          kind: danger ? "danger" : "primary",
          onClick: () => done(true),
        },
      ],
    });
    dialog.overlay.addEventListener("click", (event) => {
      if (event.target === dialog.overlay) done(false);
    });
  });
}

export function promptDialog({
  title,
  label,
  placeholder = "",
  value = "",
  confirmLabel = "Save",
  hint,
  optional = false,
}) {
  return new Promise((resolve) => {
    let settled = false;
    const done = (result) => {
      if (settled) return;
      settled = true;
      resolve(result);
    };
    const input = h(optional ? "textarea" : "textarea", {
      class: optional ? "textarea short" : "textarea",
      placeholder,
      value,
    });
    const dialog = openModal({
      title,
      onClose: () => done(null),
      body: h(
        "div",
        {},
        h("label", { class: "field" }, h("span", { class: "label", text: label }), input),
        hint ? h("div", { class: "hint", text: hint }) : null,
      ),
      actions: [
        { label: "Cancel", onClick: () => done(null) },
        { label: confirmLabel, kind: "primary", onClick: () => done(input.value.trim()) },
      ],
    });
    dialog.overlay.addEventListener("click", (event) => {
      if (event.target === dialog.overlay) done(null);
    });
  });
}

/** Run an async action from a button with a busy state and toast on failure. */
export async function withBusy(event, action) {
  const button = event?.currentTarget || event;
  if (button?.classList) button.classList.add("is-busy");
  try {
    return await action();
  } catch (error) {
    toastError(error);
    return null;
  } finally {
    if (button?.classList) button.classList.remove("is-busy");
  }
}

export function copyText(text, label = "Copied") {
  if (!navigator.clipboard) {
    toast("Clipboard is not available in this browser", "bad");
    return;
  }
  navigator.clipboard
    .writeText(text)
    .then(() => toast(label, "ok", 2500))
    .catch(() => toast("Could not copy to clipboard", "bad"));
}
