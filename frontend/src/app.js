const form = document.querySelector("#snapshot-form");
const tokenInput = document.querySelector("#api-token");
const requestInput = document.querySelector("#request-id");
const orderInput = document.querySelector("#item-order");
const startInput = document.querySelector("#start-date");
const endInput = document.querySelector("#end-date");
const timezoneInput = document.querySelector("#timezone-name");
const projectButton = document.querySelector("#project-button");
const resetButton = document.querySelector("#reset-button");
const snapshotLoadForm = document.querySelector("#snapshot-load-form");
const storedSnapshotIdInput = document.querySelector("#stored-snapshot-id");
const snapshotLoadButton = document.querySelector("#snapshot-load-button");
const requestStatusButton = document.querySelector("#request-status-refresh");
const requestStatusRoot = document.querySelector("#request-status");
const liveStatus = document.querySelector("#live-status");
const statusPill = document.querySelector("#snapshot-status");
const summaryRoot = document.querySelector("#summary");
const sphereSlotsRoot = document.querySelector("#sphere-slots");
const sphereStatus = document.querySelector("#sphere-status");
const cellsRoot = document.querySelector("#cells");
const evidenceRoot = document.querySelector("#evidence");
const lineageRoot = document.querySelector("#lineage");
const evidenceSearchForm = document.querySelector("#evidence-search-form");
const sourceIdInput = document.querySelector("#source-id");
const sourceRevisionInput = document.querySelector("#source-revision");
const sourceSha256Input = document.querySelector("#source-sha256");
const searchStartInput = document.querySelector("#search-start-utc");
const searchEndInput = document.querySelector("#search-end-utc");
const searchButton = document.querySelector("#search-button");
const batchRefreshButton = document.querySelector("#batch-refresh");
const batchStatusRoot = document.querySelector("#batch-status");
const axisNav = document.querySelector("#axis-nav");
const axes = [
  ["interest_topics", "Interest topics"], ["inquiry_depth", "Inquiry depth"],
  ["preferences", "Preferences"], ["aesthetics_expression", "Aesthetics & expression"],
  ["core_values", "Core values"], ["decision_criteria", "Decision criteria"],
  ["goals_aspirations", "Goals & aspirations"], ["motivation_drivers", "Motivation"],
  ["thinking_style", "Thinking style"], ["emotional_responses", "Emotional responses"],
  ["behavior_patterns", "Behavior patterns"], ["relationship_style", "Relationships"],
];
let selectedAxis;
for (const [id, label] of axes) {
  const button = element("button", "axis-button", label);
  button.type = "button";
  button.dataset.axisId = id;
  button.setAttribute("aria-pressed", "false");
  button.addEventListener("click", () => {
    selectedAxis = id;
    for (const item of axisNav.querySelectorAll("button")) item.setAttribute("aria-pressed", String(item === button));
    if (currentOperation === "cell-evidence") {
      currentController?.abort();
      currentController = undefined;
      currentOperation = undefined;
    }
    clearEvidenceSearch();
    clearLineage();
    setStatus(`${label} selected. Request evidence for a cell to reveal it.`);
    if (!currentSnapshot) {
      renderSphere([], `${label}: Unknown until projected.`);
      cellsRoot.replaceChildren(element("p", "empty-state", `${label}: Unknown until projected.`));
      return;
    }
    renderAxisCells(currentSnapshot, requestInput.value, orderInput.value, tokenInput.value, generation);
  });
  axisNav.append(button);
}

let currentController;
let currentOperation;
let generation = 0;
let currentSnapshot;
let statusController;
let statusRequestGeneration = 0;
let currentSelectionGeneration;
let projectionPending = false;
let currentGeometryVersion;
let currentSourceKey;
const knownSlots = new Map();
let searchController;
let searchGeneration = 0;
let lineageController;
let lineageGeneration = 0;
let currentLineageKey;

function renderBatchStatus(status) {
  const field = (label, value) => {
    const row = element("div", "request-status-field");
    row.append(element("dt", "", label), element("dd", "", value));
    return row;
  };
  const known = (value, labels) => labels[value] || "Unknown";
  const phases = { queued: "Queued", running: "Running", success: "Succeeded", failed: "Failed" };
  const index = { available: "Available", unavailable: "Unavailable", unknown: "Unknown" };
  const rows = [
    field("Latest run", status.run_id || "Unavailable"),
    field("Run state", known(status.run_state, phases)),
    field("Stage state", known(status.task_state, phases)),
    field("Attempt", Number.isSafeInteger(status.attempt) ? status.attempt : "Unavailable"),
    field("Current publication", status.published === true ? `${status.published_run_id || "Published run"} · attempt ${status.published_attempt ?? "unknown"}` : status.published === false ? "None" : "Unknown"),
    field("SQL lineage index", known(status.lineage_index, index)),
  ];
  if (status.artifact_sha256) rows.push(field("Published artifact SHA-256", status.artifact_sha256));
  const actions = Array.isArray(status.actions) ? status.actions.filter((action) => action === "retry" || action === "rerun") : [];
  rows.push(field("Available actions", actions.length ? actions.join(" · ") : "None"));
  const unavailable = status.unavailable_action_reasons && typeof status.unavailable_action_reasons === "object"
    ? Object.entries(status.unavailable_action_reasons).filter(([action, reason]) => action !== "cancel" && typeof reason === "string")
    : [];
  if (unavailable.length) rows.push(field("Unavailable action guidance", unavailable.map(([action, reason]) => `${action}: ${reason}`).join(" · ")));
  if (status.unavailable_action_reasons?.cancel) rows.push(field("Cancel", status.unavailable_action_reasons.cancel));
  if (status.failed_task_id) rows.push(field("Failed stage", status.failed_task_id));
  if (status.reason) rows.push(field("Availability reason", status.reason));
  if (status.lineage_index_reason) rows.push(field("Index status", status.lineage_index_reason));
  batchStatusRoot.replaceChildren(...rows);
}

batchRefreshButton.addEventListener("click", async () => {
  const token = tokenInput.value;
  if (!token) { batchStatusRoot.replaceChildren(requestStatusMessage("Enter an authorized token first.")); return; }
  batchRefreshButton.disabled = true;
  batchStatusRoot.replaceChildren(requestStatusMessage("Loading batch status…"));
  try {
    const response = await fetch("/v1/batch/operations", { headers: { Authorization: `Bearer ${token}`, Accept: "application/json" }, cache: "no-store", credentials: "same-origin" });
    if (!response.ok) throw new Error(response.status === 401 || response.status === 403 ? "Batch status is not authorized." : "Batch status is unavailable.");
    renderBatchStatus(await response.json());
  } catch (error) {
    batchStatusRoot.replaceChildren(requestStatusMessage(error.message || "Batch status is unavailable."));
  } finally { batchRefreshButton.disabled = false; }
});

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

function statusLabel(value, labels) {
  return Object.hasOwn(labels, value) ? labels[value] : "Unavailable";
}

function requestStatusMessage(message) {
  const row = element("div", "request-status-empty");
  row.append(element("dt", "", "Status"), element("dd", "", message));
  return row;
}

function renderRequestStatus(status) {
  const requestPhases = {
    received: "Received",
    completed: "Completed",
    completed_with_errors: "Completed with errors",
    quarantined: "Quarantined",
    cancelled: "Cancelled",
  };
  const jobPhases = {
    not_started: "Not started",
    not_recorded: "Not recorded",
    claimed: "Claimed",
    retryable: "Retryable",
    completed: "Completed",
    completed_with_errors: "Completed with errors",
    quarantined: "Quarantined",
    cancelled: "Cancelled",
  };
  const outcomes = {
    pending: "Pending",
    accepted: "Accepted",
    quarantined: "Quarantined",
    cancelled: "Cancelled",
  };
  const reasons = {
    parser_quarantine: "Parser quarantine · parser_quarantine",
    identity_conflict: "Identity conflict · identity_conflict",
  };
  const field = (label, value) => {
    const row = element("div", "request-status-field");
    row.append(element("dt", "", label), element("dd", "", value));
    return row;
  };
  const selected = status.selected === true ? "Selected" : status.selected === false ? "Not selected" : "Unavailable";
  const selectionGeneration = Number.isSafeInteger(status.selection_generation)
    && status.selection_generation >= 0
    ? status.selection_generation
    : "Unavailable";
  requestStatusRoot.replaceChildren(
    field("Request phase", statusLabel(status.request_phase, requestPhases)),
    field("Job phase", statusLabel(status.job_phase, jobPhases)),
    field("Item outcome", statusLabel(status.item_outcome, outcomes)),
    field("Reason code", status.reason_code == null ? "None" : statusLabel(status.reason_code, reasons)),
    field("Current selection", selected),
    field("Selection generation", selectionGeneration),
  );
}

function stopRequestStatus({ resetGeneration = false, message } = {}) {
  statusRequestGeneration += 1;
  statusController?.abort();
  statusController = undefined;
  requestStatusButton.disabled = false;
  if (resetGeneration) currentSelectionGeneration = undefined;
  if (message) requestStatusRoot.replaceChildren(requestStatusMessage(message));
}

function clearGeometry() {
  knownSlots.clear();
  currentGeometryVersion = undefined;
  currentSourceKey = undefined;
}

function clearLineage() {
  lineageGeneration += 1;
  lineageController?.abort();
  lineageController = undefined;
  currentLineageKey = undefined;
  for (const button of evidenceRoot.querySelectorAll(".lineage-toggle")) {
    button.disabled = false;
    button.setAttribute("aria-expanded", "false");
    button.textContent = "View snapshot lineage";
  }
  lineageRoot.replaceChildren();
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
  clearLineage();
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
    if (selectedAxis && !slotId.startsWith(`pdm:slot:fixture:${selectedAxis}:`)) continue;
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
    clearLineage();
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
      renderEvidence(result, cell.slot_id, { cell, snapshot, request, order, token, requestGeneration });
      setStatus(result.status === "unobserved" ? "No source evidence is available for this cell." : "Evidence disclosed for the selected cell.", "success");
    } catch (error) {
      if (error.name === "AbortError" || requestGeneration !== generation) return;
      if (error.status === 401 || error.status === 403) {
        tokenInput.value = "";
        storedSnapshotIdInput.value = "";
        stopRequestStatus({ resetGeneration: true, message: "Access was not authorized. Enter a valid token and refresh." });
        clearResults({ forgetGeometry: true });
        setStatus("Access was not authorized. Check the bearer token and try again.", "error");
      } else if (error.status === 404) {
        storedSnapshotIdInput.value = "";
        stopRequestStatus({ resetGeneration: true, message: "The request or current snapshot is unavailable." });
        clearResults({ forgetGeometry: true });
        setStatus("This projection or cell is no longer available. Select the date range again.", "error");
      } else {
        evidenceRoot.replaceChildren();
        clearLineage();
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

function lineageValue(value) {
  if (value === null || value === undefined || value === "") return "Not recorded";
  if (Array.isArray(value)) return value.length ? value.map(lineageValue).join(", ") : "None";
  return String(value);
}

function renderLineageSection(title, entries) {
  const section = element("section", "lineage-section");
  section.append(element("h4", "", title));
  const fields = element("dl", "lineage-fields");
  for (const [label, value] of entries) {
    const field = element("div", "lineage-field");
    field.append(element("dt", "", label), element("dd", "", lineageValue(value)));
    fields.append(field);
  }
  section.append(fields);
  return section;
}

function renderSnapshotLineage(result, slotId) {
  lineageRoot.replaceChildren();
  const panel = element("section", "lineage-panel");
  panel.setAttribute("aria-label", `Snapshot lineage for ${slotId}`);
  panel.setAttribute("role", "region");
  panel.append(
    element("h3", "", `Snapshot lineage · ${slotId}`),
    element("p", "lineage-note", "Metadata only. Source text is not included."),
    renderLineageSection("Request and import", [
      ["Request ID", result.request?.request_id],
      ["Item order", result.request?.item_order],
      ["Request status", result.request?.status],
      ["Import ID", result.imported?.import_id],
      ["Import status", result.imported?.status],
      ["Intent", result.imported?.intent],
      ["Source kind", result.imported?.source_kind],
      ["Source ID", result.imported?.source_id],
      ["Source revision", result.imported?.source_revision],
      ["Source SHA-256", result.imported?.source_sha256],
      ["Contract version", result.imported?.contract_version],
      ["Parser version", result.imported?.parser_version],
    ]),
    renderLineageSection("Source message and time", [
      ["Message ID", result.message?.source_message_id],
      ["Message order", result.message?.message_order],
      ["Role", result.message?.role],
      ["Locator", result.message?.locator],
      ["Time state", result.message?.source_time_state],
      ["Original source time", result.message?.source_time_original],
      ["Source timezone", result.message?.source_time_zone],
      ["Source time UTC", result.message?.source_time_utc],
    ]),
    renderLineageSection("Exact evidence identity", [
      ["Evidence ID", result.evidence?.evidence_id],
      ["Content part ID", result.evidence?.content_part_id],
      ["Offsets · half-open", `[${result.evidence?.start_offset}, ${result.evidence?.end_offset})`],
      ["Text SHA-256", result.evidence?.text_sha256],
    ]),
    renderLineageSection("HLM decision and versions", [
      ["Resolution ID", result.hlm?.resolution_id],
      ["Decision", result.hlm?.decision],
      ["Concept ID", result.hlm?.concept_id],
      ["Candidate IDs", result.hlm?.candidate_ids],
      ["Reason code", result.hlm?.reason_code],
      ["Catalog version", result.hlm?.catalog_version],
      ["Resolver version", result.hlm?.resolver_version],
    ]),
    renderLineageSection("PDM observation, rules and membership", [
      ["Observation ID", result.pdm?.observation_id],
      ["Observation version", result.pdm?.observation_version],
      ["Observation type", result.pdm?.observation_type],
      ["Source ID", result.pdm?.observation_source_id],
      ["Source revision", result.pdm?.observation_source_revision],
      ["Message ID · locator", `${result.pdm?.observation_message_id || "Not recorded"} · ${result.pdm?.observation_message_locator || "Not recorded"}`],
      ["Role · content part", `${result.pdm?.observation_role || "Not recorded"} · ${result.pdm?.observation_part_id || "Not recorded"}`],
      ["Offsets · half-open", `[${result.pdm?.observation_start_offset}, ${result.pdm?.observation_end_offset})`],
      ["Observation text SHA-256", result.pdm?.observation_text_sha256],
      ["Observation time state", result.pdm?.observation_time_state],
      ["Original observation time", result.pdm?.observation_time_original],
      ["Observation timezone", result.pdm?.observation_time_zone],
      ["Observation time UTC", result.pdm?.observation_time_utc],
      ["Map version", result.pdm?.map_version],
      ["Crosswalk version", result.pdm?.crosswalk_version],
      ["Membership reason", result.pdm?.membership_reason],
      ["Membership weight", result.pdm?.membership_weight],
    ]),
    renderLineageSection("Moonphase snapshot and selection", [
      ["Stored snapshot ID", result.snapshot?.stored_snapshot_id],
      ["Snapshot ID", result.snapshot?.snapshot_id],
      ["Active selection generation", result.snapshot?.active_selection_generation],
      ["Active aliases", result.snapshot?.active_aliases?.map((alias) => `${alias.request_id} · item ${alias.item_order} · import ${alias.import_id}`)],
      ["Selection version", result.snapshot?.selection_version],
      ["Observation rule versions", result.snapshot?.observation_rule_versions],
      ["Map version", result.snapshot?.map_version],
      ["Crosswalk version", result.snapshot?.crosswalk_version],
      ["Formula version", result.snapshot?.formula_version],
      ["Geometry version", result.snapshot?.geometry_version],
    ]),
  );
  lineageRoot.append(panel);
}

function lineageButton(span, slotId, context) {
  const button = element("button", "button button-secondary lineage-toggle", "View snapshot lineage");
  button.type = "button";
  button.setAttribute("aria-expanded", "false");
  button.setAttribute("aria-label", `View metadata lineage for evidence ${span.evidence_id}`);
  button.addEventListener("click", async () => {
    if (context.requestGeneration !== generation) return;
    const lineageKey = `${context.snapshot.stored_snapshot_id}\u0000${slotId}\u0000${span.evidence_id}`;
    if (currentLineageKey === lineageKey) {
      clearLineage();
      setStatus(`Metadata lineage hidden for evidence ${span.evidence_id}.`, "success");
      return;
    }
    clearLineage();
    const requestGeneration = lineageGeneration;
    const controller = new AbortController();
    lineageController = controller;
    button.disabled = true;
    setStatus(`Loading metadata lineage for evidence ${span.evidence_id}…`);
    try {
      const query = new URLSearchParams({
        request_id: context.request,
        item_order: context.order,
        evidence_id: span.evidence_id,
      });
      const url = `/v1/snapshots/${encodeURIComponent(context.snapshot.stored_snapshot_id)}/cells/${encodeURIComponent(slotId)}/lineage?${query}`;
      const response = await fetch(url, {
        method: "GET",
        headers: { Authorization: `Bearer ${context.token}`, Accept: "application/json" },
        cache: "no-store",
        credentials: "same-origin",
        signal: controller.signal,
      });
      if (!response.ok) throw Object.assign(new Error("lineage"), { status: response.status });
      const result = await response.json();
      if (
        requestGeneration !== lineageGeneration
        || context.requestGeneration !== generation
        || currentSnapshot?.stored_snapshot_id !== context.snapshot.stored_snapshot_id
      ) return;
      renderSnapshotLineage(result, slotId);
      currentLineageKey = lineageKey;
      button.setAttribute("aria-expanded", "true");
      setStatus(`Metadata lineage loaded for evidence ${span.evidence_id}. No source text is included.`, "success");
    } catch (error) {
      if (error.name === "AbortError" || requestGeneration !== lineageGeneration) return;
      if (error.status === 401 || error.status === 403) {
        tokenInput.value = "";
        storedSnapshotIdInput.value = "";
        stopRequestStatus({ resetGeneration: true, message: "Access was not authorized. Enter a valid token and refresh." });
        clearResults({ forgetGeometry: true });
        setStatus("Access was not authorized. Check the bearer token and try again.", "error");
      } else if (error.status === 404) {
        storedSnapshotIdInput.value = "";
        stopRequestStatus({ resetGeneration: true, message: "The request or current snapshot is unavailable." });
        clearResults({ forgetGeometry: true });
        setStatus("This projection or evidence is stale or unavailable. Select the date range again.", "error");
      } else {
        clearLineage();
        setStatus(error.status
          ? `Lineage request failed (HTTP ${error.status}). Check the service and try again.`
          : "The API could not be reached. Confirm that the local EIDOS service is running.", "error");
      }
    } finally {
      if (requestGeneration === lineageGeneration) button.disabled = false;
      if (lineageController === controller) lineageController = undefined;
    }
  });
  return button;
}

function renderCells(cells, snapshot, request, order, token, requestGeneration) {
  cellsRoot.replaceChildren();
  const activeCells = Array.isArray(cells) ? cells : [];
  if (activeCells.length === 0) {
    const label = axes.find(([id]) => id === selectedAxis)?.[1];
    cellsRoot.append(element("p", "empty-state", label ? `${label}: Unobserved in selected period.` : "This date range has no active cells."));
  }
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
    if (selectedAxis && !slotId.startsWith(`pdm:slot:fixture:${selectedAxis}:`)) continue;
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

function renderAxisCells(snapshot, requestId, itemOrder, token, requestGeneration) {
  const axisCells = selectedAxis
    ? snapshot.cell_states.filter((cell) => cell.slot_id.startsWith(`pdm:slot:fixture:${selectedAxis}:`))
    : snapshot.cell_states;
  const label = axes.find(([id]) => id === selectedAxis)?.[1];
  const message = label
    ? (axisCells.length ? `${label}: ${axisCells.length} active cell${axisCells.length === 1 ? "" : "s"}.` : `${label}: Unobserved in selected period.`)
    : undefined;
  renderSphere(axisCells, message);
  renderCells(axisCells, snapshot, requestId, itemOrder, token, requestGeneration);
}

function renderEvidence(result, slotId, context) {
  evidenceRoot.replaceChildren();
  const panel = element("section", "evidence-panel");
  panel.setAttribute("aria-label", `Evidence for ${slotId}`);
  panel.append(element("h3", "", result.status === "unobserved" ? "No evidence for this cell" : `Evidence for ${slotId}`));
  if (result.status === "observed" && Array.isArray(result.evidence)) {
    const list = element("div", "evidence-list");
    for (const span of result.evidence) {
      const item = element("article", "evidence-item");
      const metadata = element("p", "evidence-meta", `Evidence ${span.evidence_id} · offsets [${span.start_offset}, ${span.end_offset}) · SHA-256 ${span.text_sha256}`);
      item.append(
        metadata,
        element("blockquote", "evidence-quote", span.exact_text),
        lineageButton(span, slotId, context),
      );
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

function renderVerifiedSnapshot(snapshot, requestId, itemOrder, token, requestGeneration, { syncDates = false } = {}) {
  currentSnapshot = snapshot;
  currentSourceKey = `${requestId}\u0000${itemOrder}`;
  if (syncDates) {
    timezoneInput.value = snapshot.timezone_name;
    startInput.value = localDateInZone(snapshot.start_utc, snapshot.timezone_name);
    const lastIncluded = new Date(new Date(snapshot.end_utc).getTime() - 1);
    endInput.value = localDateInZone(lastIncluded.toISOString(), snapshot.timezone_name);
  }
  rememberSlotCoordinates(snapshot);
  statusPill.textContent = snapshot.status === "empty" ? "Empty range" : "Snapshot ready";
  statusPill.className = "pill";
  renderSummary(snapshot);
  renderAxisCells(snapshot, requestId, itemOrder, token, requestGeneration);
}

async function refreshRequestStatus(options = {}) {
  const token = options.token ?? tokenInput.value;
  const requestId = options.requestId ?? requestInput.value.trim();
  const itemOrder = options.itemOrder ?? orderInput.value;
  const requestGeneration = options.requestGeneration ?? generation;
  const syncDates = options.syncDates === true;
  const snapshotId = Object.hasOwn(options, "expectedSnapshotId")
    ? options.expectedSnapshotId
    : currentSnapshot?.stored_snapshot_id || storedSnapshotIdInput.value.trim();
  statusController?.abort();
  const controller = new AbortController();
  statusController = controller;
  const statusGeneration = ++statusRequestGeneration;
  const isCurrent = () => statusGeneration === statusRequestGeneration && requestGeneration === generation;
  requestStatusButton.disabled = true;

  if (!token || !requestId || !/^\d+$/.test(String(itemOrder)) || !Number.isSafeInteger(Number(itemOrder))) {
    requestStatusRoot.replaceChildren(requestStatusMessage("Enter a bearer token, request ID, and valid item order to refresh status."));
    setStatus("Enter a bearer token, request ID, and valid item order before refreshing status.", "error");
    requestStatusButton.disabled = false;
    if (statusController === controller) statusController = undefined;
    return false;
  }

  setStatus(options.loadingMessage || "Refreshing request status…");
  try {
    const statusUrl = `/v1/requests/${encodeURIComponent(requestId)}/items/${encodeURIComponent(itemOrder)}/status`;
    const statusResponse = await fetch(statusUrl, {
      method: "GET",
      headers: { Authorization: `Bearer ${token}`, Accept: "application/json" },
      cache: "no-store",
      credentials: "same-origin",
      signal: controller.signal,
    });
    if (!statusResponse.ok) throw Object.assign(new Error("request status"), { status: statusResponse.status });
    const requestStatus = await statusResponse.json();
    if (!isCurrent()) return false;
    if (requestStatus.request_id !== requestId || requestStatus.item_order !== Number(itemOrder)) {
      throw Object.assign(new Error("request identity mismatch"), { status: 404 });
    }
    renderRequestStatus(requestStatus);

    const nextSelectionGeneration = requestStatus.selection_generation;
    if (requestStatus.selected !== true) {
      currentSelectionGeneration = Number.isSafeInteger(nextSelectionGeneration) ? nextSelectionGeneration : null;
      storedSnapshotIdInput.value = "";
      clearResults({ forgetGeometry: true });
      setStatus("This request item is not selected. No current snapshot is shown.", "info");
      return false;
    }
    if (!Number.isSafeInteger(nextSelectionGeneration) || nextSelectionGeneration < 0) {
      throw Object.assign(new Error("invalid selection state"), { status: 502 });
    }
    if (currentSelectionGeneration !== undefined && currentSelectionGeneration !== nextSelectionGeneration) {
      currentSelectionGeneration = nextSelectionGeneration;
      storedSnapshotIdInput.value = "";
      clearResults({ forgetGeometry: true });
      setStatus("The active selection changed. Load or project the current snapshot again.", "info");
      return false;
    }
    currentSelectionGeneration = nextSelectionGeneration;

    if (!snapshotId) {
      setStatus(options.successMessage || "Request status refreshed. Project dates or load a saved snapshot to show cells.", "success");
      return true;
    }

    const query = new URLSearchParams({ request_id: requestId, item_order: String(itemOrder) });
    const snapshotResponse = await fetch(`/v1/snapshots/${encodeURIComponent(snapshotId)}?${query}`, {
      method: "GET",
      headers: { Authorization: `Bearer ${token}`, Accept: "application/json" },
      cache: "no-store",
      credentials: "same-origin",
      signal: controller.signal,
    });
    if (!snapshotResponse.ok) throw Object.assign(new Error("current snapshot revalidation"), { status: snapshotResponse.status });
    const snapshotResult = await snapshotResponse.json();
    if (!isCurrent()) return false;
    if (snapshotResult.stored_snapshot_id !== snapshotId) {
      throw Object.assign(new Error("snapshot identity mismatch"), { status: 404 });
    }
    const snapshot = { ...snapshotResult, stored_snapshot_id: snapshotId };
    renderVerifiedSnapshot(snapshot, requestId, String(itemOrder), token, requestGeneration, { syncDates });
    setStatus(options.successMessage || "Request status refreshed; the current snapshot was revalidated.", "success");
    return true;
  } catch (error) {
    if (error.name === "AbortError" || !isCurrent()) return false;
    storedSnapshotIdInput.value = "";
    clearResults({ forgetGeometry: true });
    if (error.status === 401 || error.status === 403) {
      tokenInput.value = "";
      currentSelectionGeneration = undefined;
      requestStatusRoot.replaceChildren(requestStatusMessage("Access was not authorized. Enter a valid token and refresh."));
      setStatus("Access was not authorized. Check the bearer token and try again.", "error");
    } else if (error.status === 404) {
      currentSelectionGeneration = undefined;
      requestStatusRoot.replaceChildren(requestStatusMessage("The request item or current snapshot is unavailable."));
      setStatus("The request item or current snapshot is unavailable. Refresh status or load a current snapshot.", "error");
    } else {
      requestStatusRoot.replaceChildren(requestStatusMessage("Request status could not be verified. Try Refresh again."));
      setStatus("The request status or current snapshot could not be verified. Try again or check with the service owner.", "error");
    }
    return false;
  } finally {
    if (statusGeneration === statusRequestGeneration) requestStatusButton.disabled = false;
    if (statusController === controller) statusController = undefined;
  }
}

requestStatusButton.addEventListener("click", () => {
  void refreshRequestStatus();
});

evidenceSearchForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  currentController?.abort();
  currentController = undefined;
  currentOperation = undefined;
  projectionPending = false;
  projectButton.disabled = false;
  resetButton.disabled = false;
  clearEvidenceSearch();
  clearLineage();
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
      storedSnapshotIdInput.value = "";
      stopRequestStatus({ resetGeneration: true, message: "Access was not authorized. Enter a valid token and refresh." });
      clearResults({ forgetGeometry: true });
      setStatus("Access was not authorized. Check the bearer token and try again.", "error");
    } else if (error.status === 404) {
      storedSnapshotIdInput.value = "";
      stopRequestStatus({ resetGeneration: true, message: "The request or current snapshot is unavailable." });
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
  clearLineage();
  if (hadResults) setStatus("Search inputs changed. Search again to refresh evidence.");
});

function localDateInZone(instant, timezoneName) {
  const date = new Date(instant);
  if (!Number.isFinite(date.getTime())) return "";
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: timezoneName,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(date);
  const values = Object.fromEntries(parts.map(({ type, value }) => [type, value]));
  return `${values.year}-${values.month}-${values.day}`;
}

snapshotLoadForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const storedSnapshotId = storedSnapshotIdInput.value.trim();
  const token = tokenInput.value;
  const requestId = requestInput.value.trim();
  const itemOrder = orderInput.value;
  currentController?.abort();
  const controller = new AbortController();
  currentController = controller;
  currentOperation = "snapshot-load";
  const requestGeneration = ++generation;
  projectionPending = false;
  projectButton.disabled = false;
  resetButton.disabled = true;
  snapshotLoadButton.disabled = true;
  requestStatusButton.disabled = true;
  clearResults({ forgetGeometry: true });
  if (!storedSnapshotId || !token || !requestId || !/^\d+$/.test(itemOrder) || !Number.isSafeInteger(Number(itemOrder))) {
    setStatus("Enter a stored snapshot ID, bearer token, selected request, and valid item order.", "error");
    snapshotLoadButton.disabled = false;
    resetButton.disabled = false;
    requestStatusButton.disabled = false;
    if (currentController === controller) {
      currentController = undefined;
      currentOperation = undefined;
    }
    return;
  }

  setStatus("Checking the saved snapshot for the selected current request and item…");
  try {
    await refreshRequestStatus({
      token,
      requestId,
      itemOrder,
      requestGeneration,
      expectedSnapshotId: storedSnapshotId,
      syncDates: true,
      loadingMessage: "Checking request status and saved snapshot…",
      successMessage: "Saved snapshot verified against the current selection.",
    });
  } catch (error) {
    if (error.name !== "AbortError" && requestGeneration === generation) {
      clearResults({ forgetGeometry: true });
      setStatus("The request status or current snapshot could not be verified. Try again.", "error");
    }
  } finally {
    if (requestGeneration === generation) {
      resetButton.disabled = false;
      snapshotLoadButton.disabled = false;
    }
    if (currentController === controller) {
      currentController = undefined;
      currentOperation = undefined;
    }
  }
});

snapshotLoadForm.addEventListener("input", () => {
  const hadSnapshot = Boolean(currentSnapshot);
  generation += 1;
  stopRequestStatus();
  currentController?.abort();
  currentController = undefined;
  currentOperation = undefined;
  projectionPending = false;
  clearResults({ forgetGeometry: true });
  projectButton.disabled = false;
  resetButton.disabled = false;
  snapshotLoadButton.disabled = false;
  if (hadSnapshot) setStatus("Stored snapshot selection changed. Load and verify it again.");
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  currentController?.abort();
  snapshotLoadButton.disabled = false;
  storedSnapshotIdInput.value = "";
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
  requestStatusButton.disabled = true;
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
    await refreshRequestStatus({
      token,
      requestId,
      itemOrder,
      requestGeneration,
      expectedSnapshotId: result.stored_snapshot_id,
      successMessage: "Date range projected and current selection verified.",
    });
  } catch (error) {
    if (error.name === "AbortError" || requestGeneration !== generation) return;
    if (error.status === 401 || error.status === 403) {
      tokenInput.value = "";
      storedSnapshotIdInput.value = "";
      currentSelectionGeneration = undefined;
      stopRequestStatus({ resetGeneration: true, message: "Access was not authorized. Enter a valid token and refresh." });
      clearResults({ forgetGeometry: true });
    } else if (error.status === 404) {
      storedSnapshotIdInput.value = "";
      stopRequestStatus({ resetGeneration: true, message: "The request or source is unavailable." });
      clearResults({ forgetGeometry: true });
    }
    setStatus(friendlyError(error.status), "error");
  } finally {
    if (requestGeneration === generation) {
      projectionPending = false;
      projectButton.disabled = false;
      resetButton.disabled = false;
      requestStatusButton.disabled = false;
    }
    if (currentController === controller) {
      currentController = undefined;
      currentOperation = undefined;
    }
  }
});

form.addEventListener("reset", () => {
  generation += 1;
  stopRequestStatus({ resetGeneration: true, message: "Refresh request status to check this request and item." });
  currentController?.abort();
  currentController = undefined;
  currentOperation = undefined;
  projectionPending = false;
  evidenceSearchForm.reset();
  snapshotLoadForm.reset();
  clearResults({ forgetGeometry: true });
  queueMicrotask(() => {
    tokenInput.value = "";
    projectButton.disabled = false;
    resetButton.disabled = false;
    snapshotLoadButton.disabled = false;
    setStatus("Form and evidence cleared. Enter new projection details when ready.");
  });
});

form.addEventListener("input", (event) => {
  const hadResults = Boolean(currentSnapshot) || projectionPending;
  const hadSearchResults = evidenceRoot.childElementCount > 0 || Boolean(searchController);
  generation += 1;
  stopRequestStatus({
    resetGeneration: event.target === tokenInput || event.target === requestInput || event.target === orderInput,
    message: event.target === tokenInput || event.target === requestInput || event.target === orderInput
      ? "Refresh request status to check this request and item."
      : undefined,
  });
  currentController?.abort();
  currentController = undefined;
  currentOperation = undefined;
  snapshotLoadButton.disabled = false;
  clearEvidenceSearch();
  clearLineage();
  storedSnapshotIdInput.value = "";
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
