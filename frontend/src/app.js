const form = document.querySelector("#snapshot-form");
const tokenInput = document.querySelector("#api-token");
const snapshotInput = document.querySelector("#snapshot-id");
const requestInput = document.querySelector("#request-id");
const orderInput = document.querySelector("#item-order");
const loadButton = document.querySelector("#load-button");
const resetButton = document.querySelector("#reset-button");
const liveStatus = document.querySelector("#live-status");
const statusPill = document.querySelector("#snapshot-status");
const summaryRoot = document.querySelector("#summary");
const cellsRoot = document.querySelector("#cells");
const evidenceRoot = document.querySelector("#evidence");

let currentController;
let generation = 0;
let currentSnapshot;

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = String(text);
  return node;
}

function setStatus(message, kind = "info") {
  liveStatus.textContent = message;
  liveStatus.dataset.kind = kind;
}

function clearResults() {
  currentSnapshot = undefined;
  summaryRoot.replaceChildren();
  summaryRoot.hidden = true;
  cellsRoot.replaceChildren();
  evidenceRoot.replaceChildren();
  statusPill.textContent = "Not loaded";
  statusPill.className = "pill pill-muted";
}

function safeCount(value) {
  return Number.isInteger(value) && value >= 0 ? value.toLocaleString() : "Unavailable";
}

function makeMetric(label, value, wide = false) {
  const metric = element("div", `metric${wide ? " metric-wide" : ""}`);
  const term = element("dt", "", label);
  const description = element("dd", "", value);
  metric.append(term, description);
  return metric;
}

function renderSummary(snapshot) {
  summaryRoot.replaceChildren();
  summaryRoot.append(
    makeMetric("Snapshot state", snapshot.status),
    makeMetric("Mapped active cells", safeCount(snapshot.active_cell_count)),
    makeMetric("Unknown-time observations", `${safeCount(snapshot.unknown_time_observation_count)} · outside the dated interval`),
    makeMetric("Unassigned observations", safeCount(snapshot.unassigned_count)),
    makeMetric("Timezone", snapshot.timezone_name || "Unavailable"),
    makeMetric("Date window · half-open", `${snapshot.start_utc || "Unavailable"} → ${snapshot.end_utc || "Unavailable"}`, true),
  );
  summaryRoot.hidden = false;
}

function formatNumber(value, digits = 3) {
  return typeof value === "number" && Number.isFinite(value) ? value.toFixed(digits) : "Unavailable";
}

function evidenceButton(cell, snapshot, request, order, token, requestGeneration) {
  const button = element("button", "button button-secondary", "Request evidence");
  button.type = "button";
  button.setAttribute("aria-label", `Request source evidence for ${cell.slot_id}`);
  button.addEventListener("click", async () => {
    if (requestGeneration !== generation) return;
    currentController?.abort();
    const controller = new AbortController();
    currentController = controller;
    evidenceRoot.replaceChildren();
    setStatus(`Requesting evidence for ${cell.slot_id}…`);
    button.disabled = true;
    try {
      const url = `/v1/snapshots/${encodeURIComponent(snapshot.stored_snapshot_id)}/cells/${encodeURIComponent(cell.slot_id)}/evidence?${new URLSearchParams({ request_id: request, item_order: order })}`;
      const response = await fetch(url, {
        method: "GET",
        headers: { Authorization: `Bearer ${token}`, Accept: "application/json" },
        cache: "no-store",
        credentials: "same-origin",
        signal: controller.signal,
      });
      if (!response.ok) throw Object.assign(new Error("evidence"), { status: response.status });
      const result = await response.json();
      if (requestGeneration !== generation) return;
      renderEvidence(result, cell.slot_id);
      setStatus(result.status === "unobserved" ? "No source evidence is available for this cell." : "Evidence disclosed for the selected cell.", "success");
    } catch (error) {
      if (error.name === "AbortError") return;
      if (requestGeneration !== generation) return;
      evidenceRoot.replaceChildren();
      setStatus(error.status === 404 ? "This snapshot or cell is no longer available. Reload the snapshot to refresh." : friendlyError(error.status), "error");
    } finally {
      if (requestGeneration === generation) button.disabled = false;
    }
  });
  return button;
}

function renderCells(cells, snapshot, request, order, token, requestGeneration) {
  cellsRoot.replaceChildren();
  if (!Array.isArray(cells) || cells.length === 0) {
    cellsRoot.append(element("p", "empty-state", "This snapshot has no active cells."));
    return;
  }
  for (const cell of cells) {
    const card = element("article", "cell-card");
    const heading = element("div", "cell-top");
    const label = element("div");
    label.append(element("h3", "", "Active cell"), element("p", "slot-id", cell.slot_id));
    const count = element("span", "pill", `${safeCount(cell.observation_count)} observations`);
    heading.append(label, count);

    const values = element("div", "cell-values");
    const coords = Array.isArray(cell.coordinates) ? cell.coordinates : [];
    for (const [labelText, value] of [
      ["X coordinate", coords[0]], ["Y coordinate", coords[1]], ["Z coordinate", coords[2]],
      ["Brightness", cell.brightness], ["Frequency", cell.frequency],
    ]) {
      const item = element("div", "cell-value");
      item.append(element("span", "", labelText), element("strong", "", formatNumber(value, labelText === "Brightness" || labelText === "Frequency" ? 4 : 3)));
      values.append(item);
    }
    const controls = element("div", "actions");
    controls.append(evidenceButton(cell, snapshot, request, order, token, requestGeneration));
    card.append(heading, values, controls);
    cellsRoot.append(card);
  }
}

function renderEvidence(result, slotId) {
  evidenceRoot.replaceChildren();
  const panel = element("section", "evidence-panel");
  panel.setAttribute("aria-label", `Evidence for ${slotId}`);
  panel.append(element("h3", "", result.status === "unobserved" ? "No evidence for this cell" : `Evidence for ${slotId}`));
  if (result.status === "observed" && Array.isArray(result.evidence)) {
    const list = element("div", "evidence-list");
    for (const span of result.evidence) {
      const item = element("article", "evidence-item");
      const metadata = element("p", "evidence-meta", `Evidence ${span.evidence_id} · offsets [${span.start_offset}, ${span.end_offset}) · SHA-256 ${span.text_sha256}`);
      const quote = element("blockquote", "evidence-quote", span.exact_text);
      item.append(metadata, quote);
      list.append(item);
    }
    panel.append(list);
  }
  evidenceRoot.append(panel);
}

function friendlyError(status) {
  if (status === 401 || status === 403) return "Access was not authorized. Check the bearer token and try again.";
  if (status === 404) return "This snapshot is missing or stale. Check its IDs or reload the latest stored snapshot.";
  if (status === 422) return "One or more snapshot details are invalid. Check the request ID and item order.";
  if (status) return `The read request failed (HTTP ${status}). Try again or check with the service owner.`;
  return "The API could not be reached. Confirm that the local EIDOS service is running.";
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  currentController?.abort();
  const controller = new AbortController();
  currentController = controller;
  const requestGeneration = ++generation;
  clearResults();
  const token = tokenInput.value;
  const storedSnapshotId = snapshotInput.value.trim();
  const requestId = requestInput.value.trim();
  const itemOrder = orderInput.value;
  if (!token || !storedSnapshotId || !requestId || !/^\d+$/.test(itemOrder)) {
    setStatus("Enter a token, snapshot ID, request ID, and non-negative item order.", "error");
    return;
  }
  loadButton.disabled = true;
  setStatus("Loading the stored snapshot…");
  try {
    const query = new URLSearchParams({ request_id: requestId, item_order: itemOrder });
    const response = await fetch(`/v1/snapshots/${encodeURIComponent(storedSnapshotId)}?${query}`, {
      method: "GET",
      headers: { Authorization: `Bearer ${token}`, Accept: "application/json" },
      cache: "no-store",
      credentials: "same-origin",
      signal: controller.signal,
    });
    if (!response.ok) throw Object.assign(new Error("snapshot"), { status: response.status });
    const snapshot = await response.json();
    if (requestGeneration !== generation) return;
    currentSnapshot = snapshot;
    statusPill.textContent = snapshot.status === "empty" ? "Empty snapshot" : "Snapshot ready";
    statusPill.className = "pill";
    renderSummary(snapshot);
    renderCells(snapshot.cell_states, snapshot, requestId, itemOrder, token, requestGeneration);
    setStatus("Snapshot loaded. Exact source text has not been requested.", "success");
  } catch (error) {
    if (error.name === "AbortError") return;
    if (requestGeneration !== generation) return;
    setStatus(friendlyError(error.status), "error");
  } finally {
    if (requestGeneration === generation) {
      loadButton.disabled = false;
      resetButton.disabled = false;
    }
  }
});

form.addEventListener("reset", () => {
  generation += 1;
  currentController?.abort();
  currentController = undefined;
  clearResults();
  queueMicrotask(() => {
    tokenInput.value = "";
    snapshotInput.value = "";
    requestInput.value = "";
    orderInput.value = "0";
    loadButton.disabled = false;
    resetButton.disabled = false;
    setStatus("Form and evidence cleared. Enter new snapshot details when ready.");
  });
});

form.addEventListener("input", () => {
  if (!currentSnapshot) return;
  generation += 1;
  currentController?.abort();
  currentController = undefined;
  clearResults();
  setStatus("Snapshot inputs changed. Load them to see the matching snapshot.");
});
