(() => {
  "use strict";

  const sourceText = "I enjoy 산책🙂.";
  const locator = Object.freeze({
    source_record_id: "source-record-v05-walk-001",
    conversation_group_id: "conversation-group-v05-walk-001",
    message_id: "message-v05-walk-001",
    content_part_id: "content-v05-walk-001",
    message_ordinal: 0,
    role: "user",
    source_time: "2025-02-03T09:15:00+09:00",
  });
  const reviews = new Map();
  let adjudication = null;
  let selection = null;
  const byId = (id) => document.getElementById(id);
  const codePointOffset = (utf16Offset) => Array.from(sourceText.slice(0, utf16Offset)).length;

  function readSelection() {
    const start = byId("source-text").selectionStart;
    const end = byId("source-text").selectionEnd;
    if (start === end) {
      selection = null;
      byId("selection-info").textContent = "No evidence span selected.";
      return;
    }
    selection = { start_offset: codePointOffset(start), end_offset: codePointOffset(end) };
    byId("selection-info").textContent = `Selected “${sourceText.slice(start, end)}” · code-point offsets ${selection.start_offset}–${selection.end_offset} (end exclusive).`;
  }

  function toggleUnknownFields() {
    const isUnknown = byId("expression-type").value === "unknown";
    byId("unknown-reason-wrap").classList.toggle("hidden", !isUnknown);
    byId("context-evidence-wrap").classList.toggle("hidden", !isUnknown);
    byId("mapping-unknown-wrap").classList.toggle("hidden", Boolean(byId("concept-id").value.trim()));
  }

  function renderReviewer() {
    const reviewerId = byId("reviewer").value;
    const submitted = reviews.get(reviewerId);
    byId("review-status").textContent = `${reviewerId === "reviewer-1" ? "Reviewer 1" : "Reviewer 2"} · ${submitted ? "submitted" : "draft"}`;
    byId("review-form").classList.toggle("hidden", Boolean(submitted));
    byId("submitted-review").classList.toggle("hidden", !submitted);
    byId("submitted-review").textContent = submitted ? "Your independent review is submitted and locked for this demo." : "";
    const bothSubmitted = reviews.has("reviewer-1") && reviews.has("reviewer-2");
    byId("adjudication").classList.toggle("hidden", !bothSubmitted);
    if (bothSubmitted) {
      byId("adjudication-summary").textContent = adjudication
        ? "A separate adjudication has been saved. The two reviews remain preserved."
        : "Both reviews are submitted. Review outcomes remain private; enter an independent resolution.";
      byId("adjudication-form").classList.toggle("hidden", Boolean(adjudication));
      byId("adjudication-result").classList.toggle("hidden", !adjudication);
      byId("adjudication-result").textContent = adjudication ? "Separate adjudication saved; both original reviews are unchanged." : "";
    }
  }

  byId("source-text").addEventListener("select", readSelection);
  byId("source-text").addEventListener("click", readSelection);
  byId("expression-type").addEventListener("change", toggleUnknownFields);
  byId("concept-id").addEventListener("input", toggleUnknownFields);
  byId("reviewer").addEventListener("change", renderReviewer);

  byId("review-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const expressionType = byId("expression-type").value;
    const unknownReason = byId("unknown-reason").value || null;
    const conceptId = byId("concept-id").value.trim() || null;
    const mappingUnknownReason = byId("mapping-unknown").value || null;
    const error = byId("form-error");
    error.textContent = "";
    if (!expressionType) error.textContent = "Choose an expression type.";
    else if (expressionType === "unknown" && !unknownReason) error.textContent = "Choose a reason for the unknown expression.";
    else if (expressionType !== "unknown" && !selection) error.textContent = "Select an exact user-authored evidence span for a positive expression type.";
    else if (!conceptId && !mappingUnknownReason) error.textContent = "Enter an expected concept ID or choose a reason the mapping is unknown.";
    else if (conceptId && !selection) error.textContent = "Select exact user-authored evidence for a positive mapping judgment.";
    if (error.textContent) return;

    const evidence = selection ? {
      locator: { ...locator },
      start_offset: selection.start_offset,
      end_offset: selection.end_offset,
      purpose: expressionType === "unknown" && byId("context-evidence").checked ? "context_only" : "supporting",
    } : null;
    if (expressionType === "unknown" && evidence && evidence.purpose !== "context_only") {
      error.textContent = "An evidence span attached to an unknown expression must be context only.";
      return;
    }
    const reviewerId = byId("reviewer").value;
    reviews.set(reviewerId, Object.freeze({
      review_state: "submitted",
      human_annotation: Object.freeze({ source_locator: { ...locator }, expression_type: expressionType, unknown_reason: expressionType === "unknown" ? unknownReason : null, evidence: expressionType === "unknown" ? (byId("context-evidence").checked ? evidence : null) : evidence }),
      mapping_judgment: Object.freeze({ source_locator: { ...locator }, expected_concept_id: conceptId, unknown_reason: conceptId ? null : mappingUnknownReason, evidence: conceptId ? { ...evidence, purpose: "supporting" } : null, registry_version: "v1", guideline_version: "v1" }),
    }));
    renderReviewer();
  });

  byId("resolved-type").addEventListener("change", () => {
    byId("resolved-unknown-wrap").classList.toggle("hidden", byId("resolved-type").value !== "unknown");
  });
  byId("adjudication-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const expressionType = byId("resolved-type").value;
    const conceptId = byId("resolved-concept").value.trim() || null;
    const unknownReason = byId("resolved-unknown").value || null;
    const error = byId("adjudication-error");
    error.textContent = "";
    const mappingUnknownReason = byId("resolved-mapping-unknown").value || null;
    if (!expressionType) error.textContent = "Choose a resolved expression type.";
    else if (expressionType === "unknown" && !unknownReason) error.textContent = "Choose a reason for the unknown resolution.";
    else if (expressionType !== "unknown" && !selection) error.textContent = "Select an exact user-authored evidence span for a positive expression resolution.";
    else if (!conceptId && !mappingUnknownReason) error.textContent = "Enter the adjudicated expected concept ID or a reason the mapping is unknown.";
    else if (conceptId && !selection) error.textContent = "Select exact user-authored evidence for a positive mapping resolution.";
    if (error.textContent) return;
    const adjudicatorId = byId("adjudicator").value;
    const selectedEvidence = selection ? { locator: { ...locator }, start_offset: selection.start_offset, end_offset: selection.end_offset, purpose: "supporting" } : null;
    adjudication = Object.freeze({
      expression: Object.freeze({ adjudicator_id: adjudicatorId, review_state: "resolved", expression_type: expressionType, unknown_reason: expressionType === "unknown" ? unknownReason : null, evidence: expressionType === "unknown" ? (byId("resolved-context-evidence").checked && selectedEvidence ? { ...selectedEvidence, purpose: "context_only" } : null) : selectedEvidence, annotation_ids: ["reviewer-1", "reviewer-2"], source_locator: { ...locator } }),
      mapping: Object.freeze({ adjudicator_id: adjudicatorId, review_state: "resolved", expected_concept_id: conceptId, unknown_reason: conceptId ? null : mappingUnknownReason, evidence: conceptId ? selectedEvidence : null, mapping_judgment_ids: ["reviewer-1", "reviewer-2"], source_locator: { ...locator }, registry_version: "v1", guideline_version: "v1" }),
    });
    renderReviewer();
  });

  toggleUnknownFields();
  renderReviewer();
  // Exposed only for the dependency-free synthetic DOM acceptance test.
  if (typeof window !== "undefined") window.__v05ReviewDemo = { reviews, get adjudication() { return adjudication; }, locator, codePointOffset };
})();
