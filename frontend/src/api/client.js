// Common HTTP response decoding. Authentication, abort controllers and
// stale-selection handling remain explicit in the respective request owners.
export async function readApiJson(response, errorMessage) {
  if (!response.ok) {
    const error = new Error(typeof errorMessage === "function" ? errorMessage(response.status) : errorMessage);
    error.status = response.status;
    throw error;
  }
  return response.json();
}

export function readEvidenceJson(response) {
  return readApiJson(response, (status) => status === 404
    ? "The current selection or evidence is no longer available. Choose the conversation and time again."
    : status === 401 || status === 403
      ? "Access to the current evidence is no longer available. Choose the conversation and time again."
      : "The evidence service is unavailable.");
}

export function scopeParams(scope) {
  const params = new URLSearchParams({
    conversation_choice: String(scope.choice),
    selection_generation: String(scope.selectionGeneration),
  });
  if (scope.startUtc && scope.endUtc) {
    params.set("start_utc", scope.startUtc);
    params.set("end_utc", scope.endUtc);
  }
  return params;
}

// An aggregate Moonphase is addressed through any current authorized alias;
// never invent Conversation 1 or a date range.
export function wholeMoonphaseAnchor(options) {
  const generation = options?.selection_generation;
  if (!Number.isInteger(generation) || generation < 1) return null;
  for (const item of options.conversations || []) {
    if (!Number.isInteger(item.choice) || item.choice < 1) continue;
    const time = item.time_options?.find((value) => value.start_utc == null && value.end_utc == null);
    if (time) return { choice: item.choice, selectionGeneration: generation, time };
  }
  return null;
}

export function isWholeMoonphase(snapshot, generation) {
  return snapshot?.selection_generation === generation
    && ["ready", "empty"].includes(snapshot.status)
    && /^pdm-crosswalk:approved-catalog-(?:semantic:v2|resemblance:v[345])$/.test(snapshot.crosswalk_version);
}
