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

export function projectionErrorMessage(status) {
  if (status === 401 || status === 403) return "Access was not authorized. Check the bearer token and try again.";
  if (status === 404) return "The selected request or source is unavailable. Check the request ID and item order.";
  if (status === 422) return "The date range or IANA timezone is invalid. Check both dates and the timezone name.";
  if (status) return `The projection request failed (HTTP ${status}). Try again or check with the service owner.`;
  return "The API could not be reached. Confirm that the local EIDOS service is running.";
}

export function utcQueryBound(value) {
  if (!value) return undefined;
  const normalized = value.length === 16 ? `${value}:00` : value;
  return `${normalized}Z`;
}

export function localDateInZone(instant, timezoneName) {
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
