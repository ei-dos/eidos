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
  const exampleId = "v05-example-walk-001";
  const protocolVersion = "v05-annotation-v2";
  const registryVersion = "ulm-synthetic-v1";
  const guidelineVersion = "mapping-guideline-v1";
  const byId = (id) => document.getElementById(id);
  const codePointOffset = (utf16Offset) => Array.from(sourceText.slice(0, utf16Offset)).length;
  const sha256 = async (value) => Array.from(new Uint8Array(await window.crypto.subtle.digest("SHA-256", new TextEncoder().encode(value))), (byte) => byte.toString(16).padStart(2, "0")).join("");

  async function makeEvidence(purpose) {
    if (!selection) return null;
    const codePoints = Array.from(sourceText);
    const span = codePoints.slice(selection.start_offset, selection.end_offset).join("");
    return { evidence: {
      locator: { ...locator },
      start_offset: selection.start_offset,
      end_offset: selection.end_offset,
      source_text_sha256: await sha256(sourceText),
      span_sha256: await sha256(span),
      purpose,
    } };
  }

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
    byId("mapping-context-wrap").classList.toggle("hidden", Boolean(byId("concept-id").value.trim()));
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
      const reviewSummary = ["reviewer-1", "reviewer-2"].map((id) => {
        const record = reviews.get(id);
        const annotation = record.human_annotation;
        const mapping = record.mapping_judgment;
        const annotationSpan = annotation.evidence
          ? ` · span “${Array.from(sourceText).slice(annotation.evidence.evidence.start_offset, annotation.evidence.evidence.end_offset).join("")}"`
          : "";
        const mappingSpan = mapping.evidence
          ? ` · mapping span “${Array.from(sourceText).slice(mapping.evidence.evidence.start_offset, mapping.evidence.evidence.end_offset).join("")}" (${mapping.evidence.evidence.purpose})`
          : "";
        return `${id}: expression ${annotation.expression_type}${annotation.unknown_reason ? ` (${annotation.unknown_reason})` : ""}${annotationSpan}; mapping ${mapping.expected_concept_id || `unknown (${mapping.unknown_reason})`}${mappingSpan}.`;
      }).join(" ");
      byId("adjudication-summary").textContent = adjudication
        ? "A separate adjudication has been saved. The two reviews remain preserved."
        : `Both independent reviews are submitted and now visible for resolution. ${reviewSummary}`;
      byId("adjudication-form").classList.toggle("hidden", Boolean(adjudication));
      byId("adjudication-result").classList.toggle("hidden", !adjudication);
      byId("adjudication-result").textContent = adjudication ? "Separate adjudication saved; both original reviews are unchanged." : "";
    }
  }

  byId("source-text").addEventListener("select", readSelection);
  byId("source-text").addEventListener("click", readSelection);
  byId("expression-type").addEventListener("change", toggleUnknownFields);
  byId("concept-id").addEventListener("input", toggleUnknownFields);
  byId("reviewer").addEventListener("change", () => {
    selection = null;
    byId("source-text").selectionStart = 0;
    byId("source-text").selectionEnd = 0;
    byId("selection-info").textContent = "No evidence span selected.";
    ["expression-type", "unknown-reason", "concept-id", "mapping-unknown"].forEach((id) => { byId(id).value = ""; });
    ["context-evidence", "mapping-context-evidence"].forEach((id) => { byId(id).checked = false; });
    byId("form-error").textContent = "";
    toggleUnknownFields();
    renderReviewer();
  });

  byId("review-form").addEventListener("submit", async (event) => {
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

    const annotationEvidence = selection ? await makeEvidence(expressionType === "unknown" ? "context_only" : "supporting") : null;
    const mappingEvidence = conceptId
      ? await makeEvidence("supporting")
      : (byId("mapping-context-evidence").checked ? await makeEvidence("context_only") : null);
    const reviewerId = byId("reviewer").value;
    reviews.set(reviewerId, Object.freeze({
      human_annotation: Object.freeze({ annotation_id: `${reviewerId}-annotation`, example_id: exampleId, annotator_id: reviewerId, protocol_version: protocolVersion, review_state: "submitted", source_locator: { ...locator }, expression_type: expressionType, unknown_reason: expressionType === "unknown" ? unknownReason : null, evidence: expressionType === "unknown" && !byId("context-evidence").checked ? null : annotationEvidence }),
      mapping_judgment: Object.freeze({ mapping_judgment_id: `${reviewerId}-mapping-judgment`, example_id: exampleId, annotator_id: reviewerId, review_state: "submitted", source_locator: { ...locator }, expected_concept_id: conceptId, unknown_reason: conceptId ? null : mappingUnknownReason, evidence: mappingEvidence, registry_version: registryVersion, guideline_version: guidelineVersion }),
    }));
    renderReviewer();
  });

  byId("resolved-type").addEventListener("change", () => {
    byId("resolved-unknown-wrap").classList.toggle("hidden", byId("resolved-type").value !== "unknown");
  });
  byId("adjudication-form").addEventListener("submit", async (event) => {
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
    const selectedEvidence = selection ? await makeEvidence("supporting") : null;
    adjudication = Object.freeze({
      expression: Object.freeze({ adjudication_id: "adjudication-v05-example-001", example_id: exampleId, annotation_ids: ["reviewer-1-annotation", "reviewer-2-annotation"], adjudicator_id: adjudicatorId, protocol_version: protocolVersion, review_state: "resolved", source_locator: { ...locator }, expression_type: expressionType, unknown_reason: expressionType === "unknown" ? unknownReason : null, evidence: expressionType === "unknown" ? (byId("resolved-context-evidence").checked ? await makeEvidence("context_only") : null) : selectedEvidence }),
      mapping: Object.freeze({ mapping_adjudication_id: "mapping-adjudication-v05-example-001", example_id: exampleId, mapping_judgment_ids: ["reviewer-1-mapping-judgment", "reviewer-2-mapping-judgment"], adjudicator_id: adjudicatorId, review_state: "resolved", source_locator: { ...locator }, expected_concept_id: conceptId, unknown_reason: conceptId ? null : mappingUnknownReason, evidence: conceptId ? selectedEvidence : (byId("resolved-mapping-context-evidence").checked ? await makeEvidence("context_only") : null), registry_version: registryVersion, guideline_version: guidelineVersion }),
    });
    renderReviewer();
  });

  toggleUnknownFields();
  renderReviewer();
  // Exposed only for the dependency-free synthetic DOM acceptance test.
  if (typeof window !== "undefined") window.__v05ReviewDemo = { reviews, get adjudication() { return adjudication; }, locator, codePointOffset };
})();
