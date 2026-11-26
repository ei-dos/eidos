"use strict";

const API = "/api/v04/analytics";
const ALLOWED_DIMENSIONS = ["role", "locale", "time_status"];
const ids = ["refresh", "notice", "attempt-state", "attempt-id", "attempt-run-key", "attempt-start", "attempt-finish", "attempt-error", "run-select", "artifact-empty", "artifact-content", "release-id", "manifest-version", "analysis-period", "run-key", "schema-version", "transform-version", "engine-version", "checksum", "row-count", "published-at", "dimension-filter", "unavailable", "aggregate-rows", "caveats"];
const el = Object.fromEntries(ids.map((id) => [id, document.getElementById(id)]));
let artifacts = [];
let selectedArtifact = null;
let latestAttempt = null;

function setText(node, value) { node.textContent = value == null || value === "" ? "—" : String(value); }
function safeDate(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? "Invalid timestamp" : date.toISOString();
}
function errorText(value) { return typeof value === "string" && /^[a-z0-9_.-]{1,80}$/i.test(value) ? value : "safe_error"; }
function renderAttempt(value) {
  latestAttempt = value && typeof value === "object" ? value : { state: "not_run" };
  const state = latestAttempt.state ?? "not_run";
  setText(el["attempt-state"], state.replaceAll("_", " "));
  el["attempt-state"].dataset.state = state;
  setText(el["attempt-id"], latestAttempt.attempt_id);
  setText(el["attempt-run-key"], latestAttempt.run_key);
  setText(el["attempt-start"], safeDate(latestAttempt.started_at));
  setText(el["attempt-finish"], safeDate(latestAttempt.finished_at));
  const error = latestAttempt.safe_error_code;
  el["attempt-error"].hidden = !error;
  if (error) setText(el["attempt-error"], `Safe error code: ${errorText(error)}`);
}
function renderArtifact(artifact) {
  selectedArtifact = artifact ?? null;
  const present = Boolean(artifact);
  el["artifact-content"].hidden = !present;
  el["artifact-empty"].hidden = present;
  if (!present) {
    el["dimension-filter"].replaceChildren(new Option("No dimensions available", ""));
    el["dimension-filter"].disabled = true;
    el["unavailable"].textContent = "Dimensions unavailable";
    el["aggregate-rows"].replaceChildren();
    return;
  }
  setText(el["release-id"], artifact.release_id);
  setText(el["manifest-version"], artifact.manifest_version);
  setText(
    el["analysis-period"],
    artifact.analysis_period ?? "Unavailable — this artifact has no period dimension.",
  );
  setText(el["run-key"], artifact.run_key);
  setText(el["schema-version"], artifact.schema_version);
  setText(el["transform-version"], artifact.transform_version);
  setText(el["engine-version"], artifact.engine_version);
  setText(el["checksum"], artifact.parquet_checksum);
  setText(el["row-count"], artifact.row_count);
  setText(el["published-at"], safeDate(artifact.published_at));
  const dimensions = Array.isArray(artifact.dimensions)
    ? ALLOWED_DIMENSIONS.filter((dimension) => artifact.dimensions.includes(dimension))
    : [];
  const filter = el["dimension-filter"];
  const prior = filter.value;
  filter.replaceChildren(new Option("All available dimensions", ""));
  dimensions.forEach((dimension) => filter.append(new Option(dimension, dimension)));
  filter.disabled = dimensions.length === 0;
  const unavailable = ALLOWED_DIMENSIONS.filter((dimension) => !dimensions.includes(dimension));
  el["unavailable"].textContent = unavailable.length
    ? `Unavailable: ${unavailable.join(", ")}`
    : "";
  filter.value = dimensions.includes(prior) ? prior : "";
  const rows = Array.isArray(artifact.aggregate_rows) ? artifact.aggregate_rows : [];
  const caveats = Array.isArray(artifact.caveats) ? artifact.caveats.filter((value) => typeof value === "string") : [];
  el.caveats.textContent = caveats.join("\n") || "Counts are limited to the selected synthetic release. No dimensions or values are inferred.";
  renderRows(rows, filter.value);
}
function renderRows(rows, dimension) {
  const body = el["aggregate-rows"];
  body.replaceChildren();
  const visible = dimension ? rows.filter((row) => row.dimension === dimension) : rows;
  for (const row of visible) {
    const tr = document.createElement("tr");
    for (const value of [row.dimension, row.bucket, row.record_count, row.denominator]) {
      const td = document.createElement("td");
      td.textContent = value == null ? "—" : String(value);
      tr.append(td);
    }
    body.append(tr);
  }
  if (!visible.length) {
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.colSpan = 4;
    td.textContent = "No aggregate buckets are available for this dimension.";
    tr.append(td); body.append(tr);
  }
}
function populateArtifacts() {
  const select = el["run-select"];
  const prior = select.value;
  select.replaceChildren();
  if (!artifacts.length) {
    select.append(new Option("No artifact", "")); select.disabled = true; renderArtifact(null); return;
  }
  artifacts.forEach((artifact) => select.append(new Option(`${artifact.release_id} · ${artifact.run_key}`, artifact.run_key)));
  select.disabled = false;
  select.value = artifacts.some((artifact) => artifact.run_key === prior) ? prior : artifacts[0].run_key;
  renderArtifact(artifacts.find((artifact) => artifact.run_key === select.value));
}
async function refresh() {
  el.notice.className = "notice";
  el.notice.textContent = "Loading validated aggregate status…";
  el.refresh.disabled = true;
  try {
    const query = el["run-select"].value;
    const response = await fetch(query ? `${API}?run_key=${encodeURIComponent(query)}` : API, { headers: { Accept: "application/json" }, cache: "no-store" });
    if (!response.ok) throw new Error(`Analytics request failed (${response.status}).`);
    const payload = await response.json();
    if (payload?.schema_version !== 1 || !payload.latest_attempt || !Array.isArray(payload.available_artifacts)) throw new Error("Unsupported analytics response.");
    renderAttempt(payload.latest_attempt);
    artifacts = payload.available_artifacts.filter((artifact) => artifact && typeof artifact === "object");
    populateArtifacts();
    if (payload.selected_artifact) {
      const selected = payload.selected_artifact;
      if (query && selected.run_key !== query) {
        renderArtifact(null);
        el.notice.className = "notice stale";
        el.notice.textContent = "The requested version is no longer available. Refresh and select a validated publication.";
        return;
      }
      const index = artifacts.findIndex((artifact) => artifact.run_key === selected.run_key);
      if (index >= 0) artifacts[index] = { ...artifacts[index], ...selected };
      else artifacts.unshift(selected);
      el["run-select"].value = selected.run_key;
      renderArtifact(selected);
    } else if (query) {
      renderArtifact(null);
      el.notice.className = "notice stale";
      el.notice.textContent = "No validated artifact is available for that run key. Choose another publication.";
      return;
    }
    if (["failed", "cancelled", "partial_success"].includes(payload.latest_attempt.state) && artifacts.length) {
      el.notice.className = "notice stale";
      el.notice.textContent = `Latest attempt ${payload.latest_attempt.state.replaceAll("_", " ")}; the previous successful artifact remains available.`;
    } else if (payload.latest_attempt.state === "running") {
      el.notice.className = "notice stale";
      el.notice.textContent = "A batch attempt is running. The published aggregate remains a separate validated version.";
    } else el.notice.textContent = "Showing validated aggregate metadata only.";
  } catch (error) {
    el.notice.className = "notice error";
    el.notice.textContent = `${error.message} Use Refresh to retry.`;
  } finally { el.refresh.disabled = false; }
}
el.refresh.addEventListener("click", refresh);
el["run-select"].addEventListener("change", refresh);
el["dimension-filter"].addEventListener("change", () => {
  if (selectedArtifact) renderRows(Array.isArray(selectedArtifact.aggregate_rows) ? selectedArtifact.aggregate_rows : [], el["dimension-filter"].value);
});
refresh();
