"use strict";

const STATUS_URL = "/api/v03/batch/status";
const elements = Object.fromEntries([
  "refresh", "notice", "attempt-state", "attempt-id", "attempt-number", "release-id", "run-key",
  "started-at", "finished-at", "stages", "failure", "failure-category", "next-action", "counts",
  "success-state", "success-facts", "success-empty", "success-release", "success-run-key",
  "success-schema", "success-version", "success-checksum", "published-at",
].map((id) => [id, document.getElementById(id)]));

const STAGES = ["validate_release", "aggregate", "validate_artifact", "publish"];
const LABELS = {
  validate_release: "Validate release",
  aggregate: "Aggregate safe counts",
  validate_artifact: "Validate artifact",
  publish: "Publish artifact",
};
const NEXT_ACTIONS = {
  input_validation: "Check the pinned synthetic release manifest and source checksum, then retry.",
  schema_validation: "Check the artifact schema and transform version, then retry.",
  transient_infrastructure: "Review local Airflow and filesystem health, then retry the same run.",
  permanent_processing: "Inspect the safe stage status and operator logs; correct the batch configuration before retrying.",
  cancelled: "The attempt was cancelled. Start a new bounded attempt when ready.",
};

function text(id, value) { elements[id].textContent = value == null || value === "" ? "—" : String(value); }
function safeTimestamp(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? "Invalid timestamp" : date.toISOString();
}
function renderStages(states) {
  const list = elements.stages;
  list.replaceChildren();
  for (const name of STAGES) {
    const state = states && typeof states[name] === "string" ? states[name] : "not_run";
    const item = document.createElement("li");
    item.dataset.state = state;
    item.textContent = `${LABELS[name]} · ${state.replaceAll("_", " ")}`;
    list.append(item);
  }
}
function renderCounts(attempt) {
  const counts = attempt.aggregate_counts;
  const target = elements.counts;
  target.replaceChildren();
  if (!counts || typeof counts !== "object" || Array.isArray(counts)) { target.hidden = true; return; }
  for (const [key, value] of Object.entries(counts)) {
    if (!Number.isSafeInteger(value) || value < 0) continue;
    const item = document.createElement("span");
    item.textContent = `${key.replaceAll("_", " ")}: ${value}`;
    target.append(item);
  }
  target.hidden = target.childElementCount === 0;
}
function renderAttempt(attempt) {
  const current = attempt && typeof attempt === "object" ? attempt : {};
  const state = current.state ?? "not_run";
  text("attempt-state", state.replaceAll("_", " "));
  elements["attempt-state"].dataset.state = state;
  text("attempt-id", current.attempt_id);
  text("attempt-number", current.attempt_number);
  text("release-id", current.release_id);
  text("run-key", current.run_key);
  text("started-at", safeTimestamp(current.started_at));
  text("finished-at", safeTimestamp(current.finished_at));
  renderStages(current.stage_states);
  renderCounts(current);
  const category = typeof current.safe_error_category === "string" ? current.safe_error_category : null;
  elements.failure.hidden = !category && state !== "cancelled";
  if (!elements.failure.hidden) {
    const safeCategory = category ?? (state === "cancelled" ? "cancelled" : "unknown_failure");
    text("failure-category", `Safe category: ${safeCategory.replaceAll("_", " ")}`);
    text("next-action", NEXT_ACTIONS[safeCategory] ?? "Review stage states and local operator logs; no source content is shown here.");
  }
}
function renderSuccess(artifact) {
  elements["success-facts"].hidden = !artifact;
  elements["success-empty"].hidden = Boolean(artifact);
  elements["success-state"].textContent = artifact ? "Published" : "No publication yet";
  if (!artifact) return;
  text("success-release", artifact.release_id);
  text("success-run-key", artifact.run_key);
  text("success-schema", artifact.artifact_schema_version);
  text("success-version", artifact.artifact_version);
  text("success-checksum", artifact.artifact_checksum);
  text("published-at", safeTimestamp(artifact.published_at));
}
async function refresh() {
  elements.notice.classList.remove("error");
  elements.notice.textContent = "Refreshing status…";
  elements.refresh.disabled = true;
  try {
    const response = await fetch(STATUS_URL, { headers: { Accept: "application/json" }, cache: "no-store" });
    if (!response.ok) throw new Error(`Status request failed (${response.status}).`);
    const payload = await response.json();
    if (!payload || payload.schema_version !== 1 || !payload.latest_attempt) throw new Error("Unsupported status response.");
    renderAttempt(payload.latest_attempt);
    renderSuccess(payload.last_successful_artifact ?? null);
    elements.notice.textContent = `Status updated · ${new Date().toISOString()}`;
  } catch (error) {
    elements.notice.classList.add("error");
    elements.notice.textContent = `${error.message} Retry with Refresh status.`;
  } finally { elements.refresh.disabled = false; }
}
elements.refresh.addEventListener("click", refresh);
refresh();
