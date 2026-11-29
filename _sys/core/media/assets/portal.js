"use strict";

function activateFilters(panel) {
  const filters = panel.querySelector(".filters");
  const query = panel.querySelector("[data-query]");
  const selects = Array.from(panel.querySelectorAll("[data-field]"));
  const count = panel.querySelector("[data-count]");
  const empty = panel.querySelector("[data-empty]");
  let rows;
  let defaultMessage = empty.textContent;

  function update() {
    const term = query.value.trim().normalize("NFC").toLowerCase();
    let visible = 0;
    for (const { element, text } of rows) {
      const matches = selects.every((select) => !select.value || element.dataset[select.dataset.field] === select.value);
      element.hidden = !matches || !text.includes(term);
      if (!element.hidden) visible += 1;
    }
    count.textContent = `${visible} of ${rows.length} shown`;
    empty.textContent = rows.length ? "No results match these filters." : defaultMessage;
    empty.hidden = visible > 0;
  }

  function refreshRows(message) {
    defaultMessage = message;
    rows = Array.from(panel.querySelectorAll(".row"), (element) => ({
      element,
      text: element.textContent.normalize("NFC").toLowerCase(),
    }));
    count.hidden = !rows.length;
    filters.hidden = !rows.length;
    update();
  }

  query.addEventListener("input", update);
  for (const select of selects) select.addEventListener("change", update);
  refreshRows(defaultMessage);
  return refreshRows;
}

const filters = new Map();
for (const panel of document.querySelectorAll("[data-filter-section]")) {
  filters.set(panel.id, activateFilters(panel));
}

if (document.body.hasAttribute("data-live")) {
  let tag = null;
  const message = document.getElementById("watch-status");
  const outcomesLink = document.getElementById("outcomes-link");
  const refreshPanels = ["findings", "outcomes"].map((id) => {
    const panel = document.getElementById(id);
    const rows = panel.querySelector(".rows");
    let previousMarkup;
    return (snapshot) => {
      const updated = snapshot.querySelector(`#${id}`);
      const newRows = updated.querySelector(".rows");
      const markup = newRows.innerHTML;
      let restoreFocus = null;
      if (markup !== previousMarkup) {
        const open = new Set(Array.from(rows.querySelectorAll("details[open]"), row => row.dataset.key));
        const focused = rows.contains(document.activeElement) ? document.activeElement.closest("details") : null;
        rows.replaceChildren(...newRows.childNodes);
        let equivalent = null;
        for (const row of rows.querySelectorAll("details")) {
          row.open = open.has(row.dataset.key);
          if (row.dataset.key === focused?.dataset.key) equivalent = row.querySelector("summary");
        }
        if (focused) restoreFocus = equivalent || document.getElementById(`${id}-title`);
        previousMarkup = markup;
      }
      panel.hidden = updated.hidden;
      filters.get(id)(updated.querySelector("[data-empty]").textContent);
      if (restoreFocus) restoreFocus.focus();
    };
  });

  async function refresh() {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 4000);
    try {
      const headers = tag ? { "If-None-Match": tag } : {};
      const response = await fetch(location.pathname, { headers, cache: "no-store", mode: "same-origin",
        redirect: "error", signal: controller.signal });
      if (response.status === 304) return;
      if (!response.ok) throw new Error("Refresh failed");
      const update = document.createElement("template");
      update.innerHTML = await response.text();
      for (const refreshPanel of refreshPanels) refreshPanel(update.content);
      outcomesLink.hidden = update.content.querySelector("#outcomes-link").hidden;
      for (const id of ["finding-total", "finding-summary", "watch-status", "outcomes-summary"]) {
        const element = document.getElementById(id);
        const content = update.content.querySelector(`#${id}`).textContent;
        if (element.textContent !== content) element.textContent = content;
      }
      tag = response.headers.get("ETag");
    } catch {
      tag = null;
      const text = "Live refresh unavailable. Keeping the last displayed results.";
      if (message.textContent !== text) message.textContent = text;
    } finally {
      clearTimeout(timeout);
      setTimeout(refresh, 2000);
    }
  }

  setTimeout(refresh, 2000);
}
