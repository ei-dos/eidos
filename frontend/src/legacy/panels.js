// Display-only adapters for the existing legacy admin/diagnostic panels.
// The controller owns selection, abort, credentials, and generation checks.
import { axes, displaySlotLabel, isSlotOnAxis } from "../moonphase/view.js";

export function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = String(text);
  return node;
}

function statusLabel(value, labels) {
  return Object.hasOwn(labels, value) ? labels[value] : "Unavailable";
}

export function requestStatusMessage(message) {
  const row = element("div", "request-status-empty");
  row.append(element("dt", "", "Status"), element("dd", "", message));
  return row;
}

export function renderRequestStatus(requestStatusRoot, status) {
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
    duplicate: "Duplicate",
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

export function safeCount(value) {
  return Number.isInteger(value) && value >= 0 ? value.toLocaleString() : "Unavailable";
}

function makeMetric(label, value, wide = false) {
  const metric = element("div", `metric${wide ? " metric-wide" : ""}`);
  metric.append(element("dt", "", label), element("dd", "", value));
  return metric;
}

export function renderSummary(summaryRoot, snapshot, { includeStoredSnapshotId = true } = {}) {
  const provenance = element("details", "snapshot-provenance");
  provenance.append(element("summary", "", "Snapshot status and provenance"));
  const fields = element("div", "snapshot-provenance-fields");
  fields.append(
    makeMetric("Snapshot state", snapshot.status),
    makeMetric("Mapped active cells", safeCount(snapshot.active_cell_count)),
    makeMetric("Unknown-time observations", `${safeCount(snapshot.unknown_time_observation_count)} · outside the dated interval`),
    makeMetric("Unassigned observations", safeCount(snapshot.unassigned_count)),
    makeMetric("Timezone", snapshot.timezone_name || "Unavailable"),
    makeMetric("Date window · half-open UTC", `${snapshot.start_utc || "Unavailable"} → ${snapshot.end_utc || "Unavailable"}`, true),
  );
  if (includeStoredSnapshotId && snapshot.stored_snapshot_id) fields.append(makeMetric("Stored snapshot ID", snapshot.stored_snapshot_id, true));
  provenance.append(fields);
  summaryRoot.replaceChildren(provenance);
  summaryRoot.hidden = false;
}

export function formatNumber(value, digits = 3) {
  return typeof value === "number" && Number.isFinite(value) ? value.toFixed(digits) : "Unavailable";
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

export function renderSnapshotLineage(lineageRoot, result, slotId) {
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

export function renderCells(cellsRoot, cells, selectedAxis, knownSlots, evidenceButton) {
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
    const displayLabel = displaySlotLabel(cell.slot_id);
    label.append(element("h3", "", displayLabel), element("p", "slot-id", "Observed in selected period"));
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
    controls.append(evidenceButton(cell));
    card.append(heading, values, controls);
    cellsRoot.append(card);
  }
  const activeIds = new Set(activeCells.map((cell) => cell.slot_id));
  for (const [slotId, coordinates] of knownSlots) {
    if (!isSlotOnAxis(slotId, selectedAxis)) continue;
    if (activeIds.has(slotId)) continue;
    const card = element("article", "cell-card cell-card-inactive");
    card.append(
      element("h3", "", "Known slot · no active observations"),
      element("p", "slot-id", displaySlotLabel(slotId)),
      element("p", "inactive-note", `No observations in this date range. Fixed coordinates: ${coordinates.map((value) => formatNumber(value, 6)).join(", ")}.`),
      evidenceButton({ slot_id: slotId }),
    );
    cellsRoot.append(card);
  }
}

function renderSearchSpan(span, unknownTime, isCurrent) {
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
    if (!isCurrent()) return;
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

export function renderEvidenceSearch(evidenceRoot, result, isCurrent) {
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
    for (const span of dated) list.append(renderSearchSpan(span, false, isCurrent));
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
    for (const span of unknown) list.append(renderSearchSpan(span, true, isCurrent));
    unknownSection.append(list);
  } else {
    unknownSection.append(element("p", "empty-state", "No unknown-time evidence."));
  }
  panel.append(unknownSection);
  evidenceRoot.append(panel);
}
