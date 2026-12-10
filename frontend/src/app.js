const form = document.querySelector("#snapshot-form");
const tokenInput = document.querySelector("#api-token");
const requestInput = document.querySelector("#request-id");
const orderInput = document.querySelector("#item-order");
const startInput = document.querySelector("#start-date");
const endInput = document.querySelector("#end-date");
const timezoneInput = document.querySelector("#timezone-name");
const projectButton = document.querySelector("#project-button");
const resetButton = document.querySelector("#reset-button");
const liveStatus = document.querySelector("#live-status");
const statusPill = document.querySelector("#snapshot-status");
const summaryRoot = document.querySelector("#summary");
const sphereSlotsRoot = document.querySelector("#sphere-slots");
const sphereStatus = document.querySelector("#sphere-status");
const cellsRoot = document.querySelector("#cells");
const evidenceRoot = document.querySelector("#evidence");
const evidenceSearchForm = document.querySelector("#evidence-search-form");
const sourceIdInput = document.querySelector("#source-id");
const sourceRevisionInput = document.querySelector("#source-revision");
const sourceSha256Input = document.querySelector("#source-sha256");
const searchStartInput = document.querySelector("#search-start-utc");
const searchEndInput = document.querySelector("#search-end-utc");
const searchButton = document.querySelector("#search-button");

let currentController;
let currentOperation;
let generation = 0;
let currentSnapshot;
let projectionPending = false;
let currentGeometryVersion;
let currentSourceKey;
const knownSlots = new Map();
let searchController;
let searchGeneration = 0;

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

function clearGeometry() {
  knownSlots.clear();
  currentGeometryVersion = undefined;
  currentSourceKey = undefined;
}

function clearEvidenceSearch() {
  searchGeneration += 1;
  searchController?.abort();
  searchController = undefined;
  evidenceRoot.replaceChildren();
  searchButton.disabled = false;
}

function clearResults({ forgetGeometry = false } = {}) {
  currentSnapshot = undefined;
  summaryRoot.replaceChildren();
  summaryRoot.hidden = true;
  cellsRoot.replaceChildren();
  clearEvidenceSearch();
  if (forgetGeometry) clearGeometry();
  renderSphere([], "Projection cleared. Project dates to show authorized fixed slots.");
  statusPill.textContent = "Not projected";
  statusPill.className = "pill pill-muted";
}

function safeCount(value) {
  return Number.isInteger(value) && value >= 0 ? value.toLocaleString() : "Unavailable";
}

function makeMetric(label, value, wide = false) {
  const metric = element("div", `metric${wide ? " metric-wide" : ""}`);
  metric.append(element("dt", "", label), element("dd", "", value));
  return metric;
}

function renderSummary(snapshot) {
  summaryRoot.replaceChildren(
    makeMetric("Stored snapshot ID", snapshot.stored_snapshot_id, true),
    makeMetric("Snapshot state", snapshot.status),
    makeMetric("Mapped active cells", safeCount(snapshot.active_cell_count)),
    makeMetric("Unknown-time observations", `${safeCount(snapshot.unknown_time_observation_count)} · outside the dated interval`),
    makeMetric("Unassigned observations", safeCount(snapshot.unassigned_count)),
    makeMetric("Timezone", snapshot.timezone_name || "Unavailable"),
    makeMetric("Date window · half-open UTC", `${snapshot.start_utc || "Unavailable"} → ${snapshot.end_utc || "Unavailable"}`, true),
  );
  summaryRoot.hidden = false;
}

function formatNumber(value, digits = 3) {
  return typeof value === "number" && Number.isFinite(value) ? value.toFixed(digits) : "Unavailable";
}

function svgElement(tag, attributes = {}) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, String(value));
  return node;
}

function rememberSlotCoordinates(snapshot) {
  if (currentGeometryVersion && currentGeometryVersion !== snapshot.geometry_version) knownSlots.clear();
  currentGeometryVersion = snapshot.geometry_version;
  for (const cell of snapshot.cell_states || []) {
    if (
      typeof cell.slot_id === "string"
      && Array.isArray(cell.coordinates)
      && cell.coordinates.length === 3
      && cell.coordinates.every((coordinate) => typeof coordinate === "number" && Number.isFinite(coordinate))
    ) {
      knownSlots.set(cell.slot_id, [...cell.coordinates]);
    }
  }
}

function spherePosition(coordinates) {
  const [x, y, z] = coordinates;
  // A fixed orthographic view along the cube diagonal uses every API axis.
  const horizontal = (x - y) / Math.SQRT2;
  const vertical = (x + y - 2 * z) / Math.sqrt(6);
  return { cx: 140 + horizontal * 104, cy: 140 - vertical * 104 };
}

function renderSphere(activeCells, message) {
  sphereSlotsRoot.replaceChildren();
  const activeById = new Map((Array.isArray(activeCells) ? activeCells : []).map((cell) => [cell.slot_id, cell]));
  for (const [slotId, coordinates] of knownSlots) {
    const active = activeById.get(slotId);
    const { cx, cy } = spherePosition(coordinates);
    const marker = svgElement("circle", {
      class: active ? "sphere-slot" : "sphere-slot sphere-slot-inactive",
      cx: cx.toFixed(2),
      cy: cy.toFixed(2),
      r: active ? (5 + 9 * active.brightness).toFixed(2) : 5,
      "data-slot-id": slotId,
      "data-cx": cx.toFixed(2),
      "data-cy": cy.toFixed(2),
      "data-brightness": active ? active.brightness : "",
      "data-coordinates": coordinates.join(","),
      "fill-opacity": active ? (0.28 + 0.72 * active.brightness).toFixed(3) : "0.5",
    });
    const title = svgElement("title");
    title.textContent = active
      ? `${slotId}; brightness ${formatNumber(active.brightness, 4)}`
      : `${slotId}; no active observations in this date range`;
    marker.append(title);
    sphereSlotsRoot.append(marker);
  }
  if (message) {
    sphereStatus.textContent = message;
  } else if (activeById.size) {
    sphereStatus.textContent = "Marker position uses fixed API coordinates. Marker size and opacity show brightness; muted slots have no observations in this range.";
  } else if (knownSlots.size) {
    sphereStatus.textContent = "No active cells in this range. Previously returned slots are shown muted at their fixed positions.";
  } else {
    sphereStatus.textContent = "No active cells or API coordinates were returned for this range.";
  }
}

function evidenceButton(cell, snapshot, request, order, token, requestGeneration) {
  const button = element("button", "button button-secondary", "Request evidence");
  button.type = "button";
  button.setAttribute("aria-label", `Request source evidence for ${cell.slot_id}`);
  button.addEventListener("click", async () => {
    if (requestGeneration !== generation) return;
    clearEvidenceSearch();
    currentController?.abort();
    const controller = new AbortController();
    currentController = controller;
    currentOperation = "cell-evidence";
    evidenceRoot.replaceChildren();
    setStatus(`Requesting evidence for ${cell.slot_id}…`);
    button.disabled = true;
    try {
      const query = new URLSearchParams({ request_id: request, item_order: order });
      const url = `/v1/snapshots/${encodeURIComponent(snapshot.stored_snapshot_id)}/cells/${encodeURIComponent(cell.slot_id)}/evidence?${query}`;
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
      if (error.name === "AbortError" || requestGeneration !== generation) return;
      if (error.status === 404) {
        clearResults({ forgetGeometry: true });
        setStatus("This projection or cell is no longer available. Select the date range again.", "error");
      } else {
        evidenceRoot.replaceChildren();
        setStatus(friendlyError(error.status), "error");
      }
    } finally {
      if (requestGeneration === generation) button.disabled = false;
      if (currentController === controller) {
        currentController = undefined;
        currentOperation = undefined;
      }
    }
  });
  return button;
}

function renderCells(cells, snapshot, request, order, token, requestGeneration) {
  cellsRoot.replaceChildren();
  const activeCells = Array.isArray(cells) ? cells : [];
  if (activeCells.length === 0) cellsRoot.append(element("p", "empty-state", "This date range has no active cells."));
  for (const cell of activeCells) {
    const card = element("article", "cell-card");
    const heading = element("div", "cell-top");
    const label = element("div");
    label.append(element("h3", "", "Active cell"), element("p", "slot-id", cell.slot_id));
    heading.append(label, element("span", "pill", `${safeCount(cell.observation_count)} observations`));

    const values = element("div", "cell-values");
    const coordinates = Array.isArray(cell.coordinates) ? cell.coordinates : [];
    for (const [name, value] of [
      ["X coordinate", coordinates[0]], ["Y coordinate", coordinates[1]], ["Z coordinate", coordinates[2]],
      ["Brightness", cell.brightness], ["Frequency", cell.frequency],
    ]) {
      const item = element("div", "cell-value");
      item.append(element("span", "", name), element("strong", "", formatNumber(value, name === "Brightness" || name === "Frequency" ? 4 : 3)));
      values.append(item);
    }
    const controls = element("div", "actions");
    controls.append(evidenceButton(cell, snapshot, request, order, token, requestGeneration));
    card.append(heading, values, controls);
    cellsRoot.append(card);
  }
  const activeIds = new Set(activeCells.map((cell) => cell.slot_id));
  for (const [slotId, coordinates] of knownSlots) {
    if (activeIds.has(slotId)) continue;
    const card = element("article", "cell-card cell-card-inactive");
    card.append(
      element("h3", "", "Known slot · no active observations"),
      element("p", "slot-id", slotId),
      element("p", "inactive-note", `No observations in this date range. Fixed coordinates: ${coordinates.map((value) => formatNumber(value, 6)).join(", ")}.`),
    );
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
      item.append(metadata, element("blockquote", "evidence-quote", span.exact_text));
      list.append(item);
    }
    panel.append(list);
  }
  evidenceRoot.append(panel);
}

function renderSearchSpan(span, unknownTime, requestGeneration) {
  const item = element("article", "evidence-item");
  const sourceTime = span.source_time_state === "unknown"
    ? "Unknown · not assigned to a dated interval"
    : `Known · ${span.source_time_utc || "UTC time unavailable"}`;
  item.append(
    element("h4", "", `${unknownTime ? "Unknown-time evidence" : "Evidence"} ${span.evidence_id}`),
    element("p", "evidence-meta", `Source ${span.source_id}@${span.source_revision} · observation ${span.observation_id}`),
    element("p", "evidence-meta", `Message ${span.source_message_id} · part ${span.content_part_id} · offsets [${span.start_offset}, ${span.end_offset})`),
    element("p", "evidence-meta", `SHA-256 ${span.text_sha256} · source time ${sourceTime}`),
  );
  const reveal = element("button", "button button-secondary", "Reveal exact text");
  reveal.type = "button";
  reveal.setAttribute("aria-expanded", "false");
  let quote;
  reveal.addEventListener("click", () => {
    if (requestGeneration !== searchGeneration) return;
    if (quote) {
      quote.remove();
      quote = undefined;
      reveal.textContent = "Reveal exact text";
      reveal.setAttribute("aria-expanded", "false");
      return;
    }
    quote = element("blockquote", "evidence-quote", span.exact_text);
    reveal.after(quote);
    reveal.textContent = "Hide exact text";
    reveal.setAttribute("aria-expanded", "true");
  });
  item.append(reveal);
  return item;
}

function renderEvidenceSearch(result, requestGeneration) {
  evidenceRoot.replaceChildren();
  const panel = element("section", "evidence-panel search-result-panel");
  panel.setAttribute("aria-label", "Fixed evidence search result");
  const supported = result.decision === "supported";
  panel.append(element("h3", "", supported ? "Supported claim" : "No supported claim"));
  if (supported && typeof result.claim === "string") {
    panel.append(element("p", "search-claim", result.claim));
  } else if (result.reason) {
    panel.append(element("p", "search-reason", `Abstained · ${result.reason.replaceAll("_", " ")}.`));
  }

  const dated = Array.isArray(result.evidence) ? result.evidence : [];
  const datedSection = element("section", "search-evidence-section");
  datedSection.append(element("h4", "", "Dated evidence"));
  if (dated.length) {
    const list = element("div", "evidence-list");
    for (const span of dated) list.append(renderSearchSpan(span, false, requestGeneration));
    datedSection.append(list);
  } else {
    datedSection.append(element("p", "empty-state", "No dated evidence supports this result."));
  }
  panel.append(datedSection);

  const unknown = Array.isArray(result.unknown_time_evidence) ? result.unknown_time_evidence : [];
  const unknownSection = element("section", "search-evidence-section unknown-time-section");
  unknownSection.append(
    element("h4", "", "Unknown-time evidence"),
    element("p", "evidence-meta", "Unknown-time evidence may support an unbounded claim; it is excluded from date-bounded matches."),
  );
  if (unknown.length) {
    const list = element("div", "evidence-list");
    for (const span of unknown) list.append(renderSearchSpan(span, true, requestGeneration));
    unknownSection.append(list);
  } else {
    unknownSection.append(element("p", "empty-state", "No unknown-time evidence."));
  }
  panel.append(unknownSection);
  evidenceRoot.append(panel);
}

function friendlyError(status) {
  if (status === 401 || status === 403) return "Access was not authorized. Check the bearer token and try again.";
  if (status === 404) return "The selected request or source is unavailable. Check the request ID and item order.";
  if (status === 422) return "The date range or IANA timezone is invalid. Check both dates and the timezone name.";
  if (status) return `The projection request failed (HTTP ${status}). Try again or check with the service owner.`;
  return "The API could not be reached. Confirm that the local EIDOS service is running.";
}

function utcQueryBound(value) {
  if (!value) return undefined;
  const normalized = value.length === 16 ? `${value}:00` : value;
  return `${normalized}Z`;
}

evidenceSearchForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  currentController?.abort();
  currentController = undefined;
  currentOperation = undefined;
  projectionPending = false;
  projectButton.disabled = false;
  resetButton.disabled = false;
  clearEvidenceSearch();
  const requestGeneration = ++searchGeneration;
  const token = tokenInput.value;
  const requestId = requestInput.value.trim();
  const itemOrder = orderInput.value;
  const sourceId = sourceIdInput.value.trim();
  const sourceRevision = sourceRevisionInput.value.trim();
  const sourceSha256 = sourceSha256Input.value.trim();
  const startValue = searchStartInput.value;
  const endValue = searchEndInput.value;
  if (!token || !requestId || !/^\d+$/.test(itemOrder) || !Number.isSafeInteger(Number(itemOrder)) || !sourceId || !sourceRevision || !/^[0-9a-f]{64}$/.test(sourceSha256)) {
    setStatus("Enter a bearer token, request/item selection, and exact source identity before searching.", "error");
    return;
  }
  if (Boolean(startValue) !== Boolean(endValue)) {
    setStatus("Enter both optional UTC bounds, or leave both empty.", "error");
    return;
  }
  const controller = new AbortController();
  searchController = controller;
  searchButton.disabled = true;
  setStatus("Searching the selected source evidence…");
  try {
    const query = new URLSearchParams({
      request_id: requestId,
      item_order: itemOrder,
      source_id: sourceId,
      source_revision: sourceRevision,
      source_sha256: sourceSha256,
    });
    if (startValue && endValue) {
      query.set("start_utc", utcQueryBound(startValue));
      query.set("end_utc", utcQueryBound(endValue));
    }
    const response = await fetch(`/v1/evidence/music-preference?${query}`, {
      method: "GET",
      headers: { Authorization: `Bearer ${token}`, Accept: "application/json" },
      cache: "no-store",
      credentials: "same-origin",
      signal: controller.signal,
    });
    if (!response.ok) throw Object.assign(new Error("evidence search"), { status: response.status });
    const result = await response.json();
    if (requestGeneration !== searchGeneration) return;
    renderEvidenceSearch(result, requestGeneration);
    setStatus(result.decision === "supported"
      ? "Evidence search completed. Exact text stays hidden until you reveal a span."
      : "Evidence search abstained. Exact text stays hidden until you reveal a span.", "success");
  } catch (error) {
    if (error.name === "AbortError" || requestGeneration !== searchGeneration) return;
    if (error.status === 401 || error.status === 403) {
      tokenInput.value = "";
      clearResults({ forgetGeometry: true });
      setStatus("Access was not authorized. Check the bearer token and try again.", "error");
    } else if (error.status === 404) {
      clearResults({ forgetGeometry: true });
      setStatus("The selected request or source is no longer available.", "error");
    } else if (error.status === 422) {
      clearEvidenceSearch();
      setStatus("The search source identity or paired UTC bounds are invalid.", "error");
    } else {
      clearEvidenceSearch();
      setStatus(error.status
        ? `Evidence search failed (HTTP ${error.status}). Check the service and try again.`
        : "The API could not be reached. Confirm that the local EIDOS service is running.", "error");
    }
  } finally {
    if (requestGeneration === searchGeneration) searchButton.disabled = false;
  }
});

evidenceSearchForm.addEventListener("input", () => {
  const hadResults = evidenceRoot.childElementCount > 0 || Boolean(searchController);
  if (currentOperation === "cell-evidence") {
    currentController?.abort();
    currentController = undefined;
    currentOperation = undefined;
  }
  clearEvidenceSearch();
  if (hadResults) setStatus("Search inputs changed. Search again to refresh evidence.");
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  currentController?.abort();
  const controller = new AbortController();
  currentController = controller;
  currentOperation = "projection";
  const requestGeneration = ++generation;
  clearResults();
  const token = tokenInput.value;
  const requestId = requestInput.value.trim();
  const itemOrder = orderInput.value;
  const startDate = startInput.value;
  const endDate = endInput.value;
  const timezoneName = timezoneInput.value.trim();
  if (!token || !requestId || !/^\d+$/.test(itemOrder) || !startDate || !endDate || !timezoneName) {
    setStatus("Enter a bearer token, request ID, non-negative item order, date range, and IANA timezone.", "error");
    return;
  }
  const sourceKey = `${requestId}\u0000${itemOrder}`;
  if (currentSourceKey && currentSourceKey !== sourceKey) {
    clearGeometry();
    renderSphere([], "Source selection changed. Project again to load its fixed slots.");
  }
  currentSourceKey = sourceKey;
  projectButton.disabled = true;
  resetButton.disabled = true;
  projectionPending = true;
  setStatus("Projecting the selected dates from stored data…");
  try {
    const response = await fetch("/v1/snapshots/project", {
      method: "POST",
      headers: { Authorization: `Bearer ${token}`, Accept: "application/json", "Content-Type": "application/json" },
      body: JSON.stringify({
        request_id: requestId,
        item_order: Number(itemOrder),
        start_date: startDate,
        end_date: endDate,
        timezone_name: timezoneName,
      }),
      cache: "no-store",
      credentials: "same-origin",
      signal: controller.signal,
    });
    if (!response.ok) throw Object.assign(new Error("projection"), { status: response.status });
    const result = await response.json();
    if (requestGeneration !== generation) return;
    const snapshot = { ...result.summary, stored_snapshot_id: result.stored_snapshot_id };
    rememberSlotCoordinates(snapshot);
    currentSnapshot = snapshot;
    statusPill.textContent = snapshot.status === "empty" ? "Empty range" : "Projection ready";
    statusPill.className = "pill";
    renderSummary(snapshot);
    renderSphere(snapshot.cell_states);
    renderCells(snapshot.cell_states, snapshot, requestId, itemOrder, token, requestGeneration);
    setStatus("Date range projected. Exact source text has not been requested.", "success");
  } catch (error) {
    if (error.name === "AbortError" || requestGeneration !== generation) return;
    if (error.status === 404) clearResults({ forgetGeometry: true });
    setStatus(friendlyError(error.status), "error");
  } finally {
    if (requestGeneration === generation) {
      projectionPending = false;
      projectButton.disabled = false;
      resetButton.disabled = false;
    }
    if (currentController === controller) {
      currentController = undefined;
      currentOperation = undefined;
    }
  }
});

form.addEventListener("reset", () => {
  generation += 1;
  currentController?.abort();
  currentController = undefined;
  currentOperation = undefined;
  projectionPending = false;
  evidenceSearchForm.reset();
  clearResults({ forgetGeometry: true });
  queueMicrotask(() => {
    tokenInput.value = "";
    projectButton.disabled = false;
    resetButton.disabled = false;
    setStatus("Form and evidence cleared. Enter new projection details when ready.");
  });
});

form.addEventListener("input", (event) => {
  const hadResults = Boolean(currentSnapshot) || projectionPending;
  const hadSearchResults = evidenceRoot.childElementCount > 0 || Boolean(searchController);
  generation += 1;
  currentController?.abort();
  currentController = undefined;
  currentOperation = undefined;
  clearEvidenceSearch();
  projectionPending = false;
  const sourceChanged = event.target === tokenInput || event.target === requestInput || event.target === orderInput;
  if (sourceChanged) clearGeometry();
  if (hadResults) {
    clearResults();
    renderSphere([], "Projection inputs changed. Project again to show current fixed slots.");
    setStatus("Projection inputs changed. Select the date range again to see matching cells.");
  } else if (sourceChanged) {
    renderSphere([], "Access or source selection changed. Project again to load fixed slots.");
    if (hadSearchResults) setStatus("Source selection changed. Search results and evidence were cleared.");
  } else if (hadSearchResults) {
    setStatus("Projection inputs changed. Search results and evidence were cleared.");
  }
  projectButton.disabled = false;
  resetButton.disabled = false;
});
