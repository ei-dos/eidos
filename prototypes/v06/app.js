(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root && root.document) api.mount(root.document, root, root.__V06_PREVIEW_DATA__);
})(typeof window === "object" ? window : globalThis, function () {
  "use strict";

  const SCENARIOS = new Set(["answered", "unsupported", "unknown_time", "conflict", "ambiguity"]);

  function validatePreviewData(data) {
    if (
      !data
      || data.schema_version !== "eidos.v06.m5-preview-data.v1"
      || data.preview_only !== true
      || data.not_evaluation_data !== true
      || data.source_origin?.fixture_status !== "synthetic_only"
      || data.source_origin?.provenance_status !== "NOT_INDEPENDENTLY_VERIFIED"
      || data.index_origin?.provenance_status !== "NOT_INDEPENDENTLY_VERIFIED"
      || data.index_origin?.preparation_status !== "PREPARATION_ONLY"
      || data.index_origin?.runnable !== false
    ) {
      throw new Error("SYNTHETIC_PREVIEW_PROVENANCE_INVALID");
    }
    const candidateEnvelope = data.candidate_envelope;
    if (
      candidateEnvelope?.status !== "candidate_evidence"
      || candidateEnvelope.semantic_support !== "NOT_EVALUATED"
      || candidateEnvelope.evaluation_status !== "NOT_EVALUATED"
      || candidateEnvelope.final_answer_produced !== false
      || !Array.isArray(candidateEnvelope.candidates)
      || candidateEnvelope.candidates.length !== 1
    ) {
      throw new Error("CANDIDATE_ENVELOPE_INVALID");
    }
    const candidate = candidateEnvelope.candidates[0];
    const codePointLength = Array.from(candidate.exact_text).length;
    if (
      candidate.source_binding !== "VERIFIED_AGAINST_PROVIDED_CORPUS_RECORD_BYTES"
      || candidate.corpus_record_provenance_status !== "CALLER_SUPPLIED_NOT_AUTHENTICATED"
      || candidate.role !== "user"
      || candidate.source_time !== null
      || candidate.source_time_status !== "unknown"
      || candidate.exact_text !== data.exact_phrase
      || candidate.start_offset !== 0
      || candidate.end_offset !== codePointLength
    ) {
      throw new Error("CANDIDATE_SOURCE_BOUNDARY_INVALID");
    }
    if (
      data.miss_envelope?.status !== "abstained"
      || data.miss_envelope.abstention_reason !== "NO_EXACT_HIT"
      || data.miss_envelope.candidates.length !== 0
      || data.miss_envelope.semantic_support !== "NOT_EVALUATED"
    ) {
      throw new Error("MISS_ENVELOPE_INVALID");
    }
    return data;
  }

  function deriveTimeGate(envelope) {
    const candidates = envelope?.candidates;
    if (!Array.isArray(candidates) || candidates.length === 0) return null;
    if (candidates.some((candidate) => candidate.source_time === null)) {
      return {
        status: "preview_abstention",
        reason: "UNKNOWN_TIME",
        message: "Preview gate: a source time was required, but the matched source time is unknown. No M2 response was generated.",
      };
    }
    return { status: "candidate_evidence", reason: null };
  }

  function mount(document, windowObject, previewData) {
    const data = validatePreviewData(previewData);
    const ids = [
      "response-panel",
      "response-status",
      "question-preview",
      "answered-content",
      "claims-list",
      "abstained-content",
      "abstention-reason",
      "abstention-boundary",
      "provenance-origin",
      "provenance-fixture-hash",
      "provenance-index-status",
      "provenance-release",
      "provenance-corpus-hash",
      "provenance-lineage-hash",
      "provenance-index-hash",
      "reset-preview",
    ];
    const elements = Object.fromEntries(ids.map((id) => [id, document.getElementById(id)]));
    const scenarioButtons = Array.from(document.querySelectorAll("[data-scenario]"));

    function clearResult() {
      elements["response-panel"].hidden = true;
      elements["answered-content"].hidden = true;
      elements["abstained-content"].hidden = true;
      elements["response-status"].textContent = "";
      elements["question-preview"].textContent = "";
      elements["abstention-reason"].textContent = "";
      elements["abstention-boundary"].textContent = "";
      elements["claims-list"].replaceChildren();
    }

    function showCandidate(envelope) {
      clearResult();
      elements["response-panel"].hidden = false;
      elements["answered-content"].hidden = false;
      elements["response-status"].textContent = "Exact phrase hit";
      elements["question-preview"].textContent = "One exact supplied phrase matched. This is a candidate source match, not a semantic answer.";
      for (const candidate of envelope.candidates) {
        elements["claims-list"].appendChild(renderCandidate(document, candidate));
      }
    }

    function showMiss(envelope) {
      clearResult();
      elements["response-panel"].hidden = false;
      elements["abstained-content"].hidden = false;
      elements["response-status"].textContent = "No exact phrase hit";
      elements["question-preview"].textContent = "The exact-term adapter returned no candidate evidence.";
      elements["abstention-reason"].textContent = envelope.abstention_reason;
    }

    function showUnknownTime() {
      const timeGate = deriveTimeGate(data.candidate_envelope);
      clearResult();
      elements["response-panel"].hidden = false;
      elements["abstained-content"].hidden = false;
      elements["response-status"].textContent = "Preview time gate abstained";
      elements["question-preview"].textContent = timeGate.message;
      elements["abstention-reason"].textContent = timeGate.reason;
      elements["abstention-boundary"].textContent = "This is a preview time gate applied to the candidate envelope; the adapter itself does not infer time eligibility.";
    }

    function showConditionalAbstention(reason) {
      clearResult();
      elements["response-panel"].hidden = false;
      elements["abstained-content"].hidden = false;
      elements["response-status"].textContent = "Conditional UI-only abstention";
      elements["question-preview"].textContent = "No exact-term adapter decision was made for this state.";
      elements["abstention-reason"].textContent = reason;
      elements["abstention-boundary"].textContent = "Display-only state carried forward from the previous five-state preview; it is not an evaluated lookup or M2 response.";
    }

    function show(name) {
      if (name === "answered") showCandidate(data.candidate_envelope);
      else if (name === "unsupported") showMiss(data.miss_envelope);
      else if (name === "unknown_time") showUnknownTime();
      else if (name === "conflict" || name === "ambiguity") showConditionalAbstention(name);
      else throw new Error("PREVIEW_SCENARIO_INVALID");
    }

    for (const button of scenarioButtons) {
      button.addEventListener("click", () => {
        const scenario = button.dataset.scenario;
        if (!SCENARIOS.has(scenario)) throw new Error("PREVIEW_SCENARIO_INVALID");
        show(scenario);
      });
    }
    elements["reset-preview"].addEventListener("click", clearResult);

    elements["provenance-origin"].textContent = data.source_origin.path;
    elements["provenance-fixture-hash"].textContent = data.source_origin.fixture_sha256;
    elements["provenance-index-status"].textContent = `${data.index_origin.preparation_status}; runnable=${data.index_origin.runnable}; provenance ${data.index_origin.provenance_status.toLowerCase()}`;
    elements["provenance-release"].textContent = data.index_origin.source_release_ref_id;
    elements["provenance-corpus-hash"].textContent = data.index_origin.corpus_manifest_sha256;
    elements["provenance-lineage-hash"].textContent = data.index_origin.lineage_manifest_sha256;
    elements["provenance-index-hash"].textContent = data.index_origin.manifest_sha256;

    clearResult();
    if (windowObject) windowObject.__v06GroundedAnswerPreview = Object.freeze({ clearResult, show, validatePreviewData, scenarios: SCENARIOS });
  }

  function renderCandidate(document, candidate) {
    const item = document.createElement("li");
    item.className = "candidate-card";
    const heading = document.createElement("p");
    heading.className = "candidate-heading";
    heading.textContent = "Candidate source match · semantic meaning not assessed";
    const disclosure = document.createElement("details");
    disclosure.className = "evidence-disclosure";
    const summary = document.createElement("summary");
    summary.textContent = "Open exact source span";
    const details = document.createElement("dl");
    details.className = "evidence-grid";
    const rows = [
      ["Source role", candidate.role],
      ["Corpus record", candidate.corpus_record_id],
      ["Source record", candidate.source_record_id],
      ["Conversation group", candidate.conversation_group_id],
      ["Message", candidate.message_id],
      ["Content part", candidate.content_part_id],
      ["Code-point span", `[${candidate.start_offset}, ${candidate.end_offset})`],
      ["Source time", candidate.source_time === null ? "Unknown" : candidate.source_time],
      ["Exact source text", candidate.exact_text],
      ["Source byte binding", candidate.source_binding],
      ["Record origin", candidate.corpus_record_provenance_status],
    ];
    for (const [label, value] of rows) {
      const term = document.createElement("dt");
      term.textContent = label;
      const description = document.createElement("dd");
      description.textContent = value;
      details.appendChild(term);
      details.appendChild(description);
    }
    disclosure.appendChild(summary);
    disclosure.appendChild(details);
    item.appendChild(heading);
    item.appendChild(disclosure);
    return item;
  }

  return Object.freeze({ deriveTimeGate, mount, validatePreviewData, SCENARIOS });
});
