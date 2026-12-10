/* Project events: the append-only audit trail with a live tail. */

import {
  api,
  emptyState,
  errorPanel,
  fmtDate,
  fmtRelative,
  h,
  loadingBlock,
  replace,
  startStream,
  statusTone,
  titleCase,
} from "../lib.mjs";

const STREAM_KEY = "project-events";

function eventItem(event) {
  const transition =
    event.from_state || event.to_state
      ? `${event.from_state ? titleCase(event.from_state) : "—"} → ${
          event.to_state ? titleCase(event.to_state) : "—"
        }`
      : null;
  return h(
    "li",
    { class: "timeline-item", "data-type": event.type },
    h("span", { class: `timeline-dot ${statusTone(event.to_state) || "muted"}` }),
    h(
      "div",
      {},
      h(
        "div",
        { class: "timeline-head" },
        h("span", { class: "timeline-title mono", text: event.type }),
        transition ? h("span", { class: "timeline-meta", text: transition }) : null,
        event.task_id
          ? h("span", { class: "timeline-meta mono", text: event.task_id.slice(0, 10) })
          : null,
        h("span", { class: "timeline-meta", text: fmtRelative(event.at) }),
        h("span", { class: "timeline-meta", text: fmtDate(event.at) }),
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

export function renderEventsTab(project) {
  const byId = new Map();
  const search = h("input", {
    class: "input",
    type: "search",
    placeholder: "Filter events by type, state, or payload…",
    "aria-label": "Filter events",
  });
  const list = h("ul", { class: "timeline" });
  const empty = h("div", {});
  const count = h("span", { class: "hint", text: "0 events" });
  const live = h("span", { class: "badge tone-muted", text: "Connecting" });
  const container = h(
    "div",
    { class: "card" },
    h(
      "div",
      { class: "card-head" },
      h("div", { class: "field events-filter" }, search),
      h("div", { class: "page-actions" }, count, live),
    ),
    h("div", { class: "card-body" }, loadingBlock("Loading events…")),
  );

  const body = container.querySelector(".card-body");

  function setLive(kind, text) {
    live.className = `badge tone-${kind}`;
    replace(live, kind === "run" ? h("span", { class: "pulse" }) : null, text);
  }

  function render() {
    const query = search.value.trim().toLowerCase();
    const events = [...byId.values()]
      .filter((event) => {
        if (!query) return true;
        return `${event.type} ${event.from_state || ""} ${event.to_state || ""} ${
          event.task_id || ""
        } ${JSON.stringify(event.payload || {})}`
          .toLowerCase()
          .includes(query);
      })
      .sort((a, b) => {
        const left = `${a.at}|${a.id}`;
        const right = `${b.at}|${b.id}`;
        return right.localeCompare(left);
      });
    count.textContent = `${events.length} of ${byId.size} events`;
    if (!events.length) {
      replace(
        body,
        emptyState(
          byId.size ? "No events match this filter" : "No events yet",
          byId.size ? "Clear the search box." : "Audit events appear as the project moves.",
        ),
      );
      return;
    }
    replace(body, list);
    replace(list, events.map(eventItem));
  }

  search.addEventListener("input", render);

  async function load() {
    try {
      const events = await api(`/projects/${project.id}/events`, { query: { limit: 500 } });
      byId.clear();
      for (const event of events) byId.set(event.id, event);
      render();
      return events;
    } catch (error) {
      replace(body, errorPanel(error, { retry: load }));
      return null;
    }
  }

  void load().then((events) => {
    if (!events) return;
    const last = events[events.length - 1];
    setLive("run", "Live");
    startStream(
      STREAM_KEY,
      () =>
        `/projects/${project.id}/events/stream?poll_seconds=1` +
        (last ? `&since=${encodeURIComponent(last.id)}` : ""),
      {
        onOpen: () => setLive("run", "Live"),
        onError: () => setLive("warn", "Reconnecting"),
        onFrame: (frame) => {
          if (!frame.data || !frame.data.id) return;
          byId.set(frame.data.id, frame.data);
          render();
        },
      },
    );
  });

  return container;
}
