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
