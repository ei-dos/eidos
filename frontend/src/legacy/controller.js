import { clearVisibleMoonphase, openCurrentCellEvidence } from "../moonphase/current-evidence.js";
import { axes, buildMoonphaseMarkers, displaySlotLabel, isSlotOnAxis, updateKnownSlotCoordinates } from "../moonphase/view.js";
import { element, requestStatusMessage, renderRequestStatus, renderSummary, renderSnapshotLineage, renderCells, renderEvidenceSearch } from "./panels.js";
import { projectionErrorMessage, utcQueryBound, localDateInZone, readApiJson } from "../api/client.js";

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
const selectedEvidenceRoot = document.querySelector("#selected-evidence");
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
const axisDetailRoot = document.querySelector("#axis-detail");
axisDetailRoot.addEventListener("axis:request-evidence", (event) => {
  const button = [...cellsRoot.querySelectorAll("button[data-slot-id]")]
    .find((candidate) => candidate.dataset.slotId === event.detail.slotId);
  button?.click();
});
selectedEvidenceRoot.addEventListener("evidence:lineage", (event) => {
  lineageButton(event.detail.span, event.detail.slotId, event.detail.context, event.detail.button);
});
let selectedAxis;
axisNav.addEventListener("axis-select", (event) => {
  const { id, label, button } = event.detail;
  selectedAxis = id;
  if (currentOperation === "cell-evidence") { currentController?.abort(); currentController = undefined; currentOperation = undefined; }
  clearEvidenceSearch(); clearLineage();
  setStatus(`${label} selected. Request evidence for a cell to reveal it.`);
  if (!currentSnapshot) { axisDetailRoot.dispatchEvent(new CustomEvent("axis:detail", { detail: { id, projected: false, cells: [] } })); renderSphere([], `${label}: Unknown until projected.`); cellsRoot.replaceChildren(element("p", "empty-state", `${label}: Unknown until projected.`)); return; }
  renderAxisCells(currentSnapshot);
});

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
  batchStatusRoot.dispatchEvent(new CustomEvent("batch:status", { detail: status }));
}

batchRefreshButton.addEventListener("click", async () => {
  const token = tokenInput.value;
  if (!token) { batchStatusRoot.dispatchEvent(new CustomEvent("batch:message", { detail: "Enter an authorized token first." })); return; }
  batchRefreshButton.disabled = true;
  batchStatusRoot.dispatchEvent(new CustomEvent("batch:message", { detail: "Loading batch status…" }));
  try {
    const response = await fetch("/v1/batch/operations", { headers: { Authorization: `Bearer ${token}`, Accept: "application/json" }, cache: "no-store", credentials: "same-origin" });
    if (!response.ok) throw new Error(response.status === 401 || response.status === 403 ? "Batch status is not authorized." : "Batch status is unavailable.");
    renderBatchStatus(await response.json());
  } catch (error) {
    batchStatusRoot.dispatchEvent(new CustomEvent("batch:message", { detail: error.message || "Batch status is unavailable." }));
  } finally { batchRefreshButton.disabled = false; }
});

function setStatus(message, kind = "info") {
  liveStatus.textContent = message;
  liveStatus.dataset.kind = kind;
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
  for (const button of document.querySelectorAll("#evidence .lineage-toggle, #selected-evidence .lineage-toggle")) {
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
  selectedEvidenceRoot.dispatchEvent(new Event("evidence:clear"));
  searchButton.disabled = false;
}

function clearResults({ forgetGeometry = false } = {}) {
  clearVisibleMoonphase();
  currentSnapshot = undefined;
  summaryRoot.replaceChildren();
  summaryRoot.hidden = true;
  cellsRoot.replaceChildren();
  axisDetailRoot.dispatchEvent(new CustomEvent("axis:detail", { detail: { id: selectedAxis, projected: false, cells: [] } }));
  clearEvidenceSearch();
  clearLineage();
  if (forgetGeometry) clearGeometry();
  renderSphere([], "Projection cleared. Project dates to show authorized fixed slots.");
  statusPill.textContent = "Not projected";
  statusPill.className = "pill pill-muted";
}

function rememberSlotCoordinates(snapshot) {
  currentGeometryVersion = updateKnownSlotCoordinates(knownSlots, currentGeometryVersion, snapshot);
}

function renderSphere(activeCells, message) {
  const { markers, activeCount } = buildMoonphaseMarkers(knownSlots, activeCells, selectedAxis);
  sphereSlotsRoot.dispatchEvent(new CustomEvent("sphere:update", { detail: markers }));
  if (message) {
    sphereStatus.textContent = message;
  } else if (activeCount) {
    sphereStatus.textContent = "Marker position uses fixed API coordinates. Marker size and opacity show brightness; muted slots have no observations in this range.";
  } else if (knownSlots.size) {
    sphereStatus.textContent = "No active cells in this range. Previously returned slots are shown muted at their fixed positions.";
  } else {
    sphereStatus.textContent = "No active cells or API coordinates were returned for this range.";
  }
}

function evidenceButton(cell) {
  const button = element("button", "button button-secondary", "Request evidence");
  button.type = "button";
  const label = displaySlotLabel(cell.slot_id);
  button.setAttribute("aria-label", `Request direct evidence for ${label}`);
  button.dataset.slotId = cell.slot_id;
  button.addEventListener("click", () => openCurrentCellEvidence(cell.slot_id));
  return button;
}

function lineageButton(span, slotId, context, existingButton) {
  const button = existingButton || element("button", "button button-secondary lineage-toggle", "View snapshot lineage");
  button.type = "button";
  button.setAttribute("aria-expanded", "false");
  button.setAttribute("aria-label", `View metadata lineage for evidence ${span.evidence_id}`);
  const run = async () => {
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
      const result = await readApiJson(response, "lineage");
      if (
        requestGeneration !== lineageGeneration
        || context.requestGeneration !== generation
        || currentSnapshot?.stored_snapshot_id !== context.snapshot.stored_snapshot_id
      ) return;
      renderSnapshotLineage(lineageRoot, result, slotId);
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
  };
  if (existingButton) void run();
  else button.addEventListener("click", run);
  return button;
}

function renderAxisCells(snapshot) {
  const axisCells = selectedAxis
    ? snapshot.cell_states.filter((cell) => isSlotOnAxis(cell.slot_id, selectedAxis))
    : snapshot.cell_states;
  const label = axes.find(([id]) => id === selectedAxis)?.[1];
  const message = label
    ? (axisCells.length ? `${label}: ${axisCells.length} active cell${axisCells.length === 1 ? "" : "s"}.` : `${label}: Unobserved in selected period.`)
    : undefined;
  axisDetailRoot.dispatchEvent(new CustomEvent("axis:detail", { detail: { id: selectedAxis, projected: true, cells: axisCells,
    activeCount: snapshot.active_cell_count, unknownTimeCount: snapshot.unknown_time_observation_count,
    unassignedCount: snapshot.unassigned_count } }));
  renderSphere(axisCells, message);
  renderCells(cellsRoot, axisCells, selectedAxis, knownSlots, evidenceButton);
}

document.addEventListener("eidos:visible-moonphase", (event) => {
  const snapshot = event.detail;
  if (!snapshot || !Array.isArray(snapshot.cell_states)) return;
  generation += 1;
  currentController?.abort();
  currentController = undefined;
  currentOperation = undefined;
  clearEvidenceSearch();
  clearLineage();
  currentSnapshot = snapshot;
  currentSourceKey = undefined;
  rememberSlotCoordinates(snapshot);
  statusPill.textContent = snapshot.status === "empty" ? "Current range is empty" : "Current Moonphase";
  statusPill.className = snapshot.status === "empty" ? "pill pill-muted" : "pill";
  renderSummary(summaryRoot, snapshot, { includeStoredSnapshotId: false });
  renderAxisCells(snapshot);
  setStatus(snapshot.status === "empty" ? "The current Moonphase has no active observations in this period." : "Current server-authorized Moonphase loaded.");
});

document.addEventListener("eidos:clear-visible-moonphase", () => {
  generation += 1;
  currentController?.abort();
  currentController = undefined;
  currentOperation = undefined;
  currentSnapshot = undefined;
  currentSourceKey = undefined;
  clearEvidenceSearch();
  clearLineage();
  clearGeometry();
  summaryRoot.replaceChildren();
  summaryRoot.hidden = true;
  cellsRoot.replaceChildren();
  axisDetailRoot.dispatchEvent(new CustomEvent("axis:detail", { detail: { id: selectedAxis, projected: false, cells: [] } }));
  renderSphere([], "Choose a visible conversation and time to load the current Moonphase.");
  statusPill.textContent = "Not projected";
  statusPill.className = "pill pill-muted";
  setStatus("Choose a visible conversation and time to load the current Moonphase.");
});

function renderEvidence(result, slotId, context) {
  selectedEvidenceRoot.dispatchEvent(new CustomEvent("evidence:requested", { detail: { result, slotId, context } }));
}

function renderVerifiedSnapshot(snapshot, requestId, itemOrder, token, requestGeneration, { syncDates = false } = {}) {
  clearVisibleMoonphase();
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
  renderSummary(summaryRoot, snapshot);
  renderAxisCells(snapshot);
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
    renderRequestStatus(requestStatusRoot, requestStatus);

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
    const result = await readApiJson(response, "evidence search");
    if (requestGeneration !== searchGeneration) return;
    renderEvidenceSearch(evidenceRoot, result, () => requestGeneration === searchGeneration);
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
    const result = await readApiJson(response, "projection");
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
    setStatus(projectionErrorMessage(error.status), "error");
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
