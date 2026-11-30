(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root && root.document) api.mount(root.document, root, root.__V06_PREVIEW_DATA__);
})(typeof window === "object" ? window : globalThis, function () {
  "use strict";

  const SCENARIOS = new Set(["answered", "unsupported", "unknown_time", "conflict", "ambiguity"]);
  const SHA256_PATTERN = /^[0-9a-f]{64}$/;
  const CANDIDATE_FIELDS = new Set([
    "corpus_record_id",
    "source_record_id",
    "conversation_group_id",
    "message_id",
    "content_part_id",
    "role",
    "message_ordinal",
    "start_offset",
    "end_offset",
    "exact_text",
    "source_time",
    "source_time_status",
    "source_binding",
    "corpus_record_provenance_status",
    "semantic_support",
  ]);
  const LOCATOR_EXPECTATION_FIELDS = new Set([
    "corpus_record_id",
    "source_record_id",
    "conversation_group_id",
    "message_id",
    "content_part_id",
    "message_ordinal",
  ]);
  const LOOKUP_RESPONSE_FIELDS = new Set([
    "schema_version",
    "preview_only",
    "not_evaluation_data",
    "source_origin",
    "index_origin",
    "candidate_envelope",
  ]);
  const HIT_ENVELOPE_FIELDS = new Set([
    "schema_version", "status", "candidate_status", "lookup_scope", "evaluation_status",
    "index_provenance_status", "semantic_support", "final_answer_produced", "exact_term_sha256",
    "index_identity_id", "source_release_ref_id", "corpus_manifest_sha256",
    "lineage_manifest_sha256", "manifest_sha256", "candidates", "abstention_reason",
  ]);
  const MISS_ENVELOPE_FIELDS = new Set([
    "schema_version", "status", "candidate_status", "lookup_scope", "evaluation_status",
    "index_provenance_status", "semantic_support", "final_answer_produced", "exact_term_sha256",
    "candidates", "abstention_reason",
  ]);

  function hasExactFields(value, expected) {
    return value && typeof value === "object" && !Array.isArray(value)
      && Object.keys(value).length === expected.size
      && Object.keys(value).every((key) => expected.has(key));
  }

  function isNonEmptyString(value) {
    return typeof value === "string" && value.trim().length > 0;
  }

  function isSha256(value) {
    return typeof value === "string" && SHA256_PATTERN.test(value);
  }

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
    const sourceOrigin = data.source_origin;
    const indexOrigin = data.index_origin;
    const locatorExpectations = sourceOrigin.locator_expectations;
    if (
      !isNonEmptyString(sourceOrigin.fixture_id)
      || !isSha256(sourceOrigin.fixture_sha256)
      || sourceOrigin.locator_derivation !== "fixture_id_used_for_source_and_single_conversation_group"
      || sourceOrigin.source_time_status !== "unknown"
      || !hasExactFields(locatorExpectations, LOCATOR_EXPECTATION_FIELDS)
      || !isNonEmptyString(locatorExpectations.corpus_record_id)
      || locatorExpectations.source_record_id !== sourceOrigin.fixture_id
      || locatorExpectations.conversation_group_id !== sourceOrigin.fixture_id
      || !isNonEmptyString(locatorExpectations.message_id)
      || !isNonEmptyString(locatorExpectations.content_part_id)
      || !Number.isSafeInteger(locatorExpectations.message_ordinal)
      || locatorExpectations.message_ordinal < 0
      || !isNonEmptyString(indexOrigin.source_release_ref_id)
      || indexOrigin.source_release_ref_id !== sourceOrigin.fixture_id
      || !isNonEmptyString(indexOrigin.index_ref_id)
      || !isNonEmptyString(indexOrigin.index_config_ref_id)
      || !isSha256(indexOrigin.index_config_sha256)
      || !isSha256(indexOrigin.corpus_manifest_sha256)
      || !isSha256(indexOrigin.lineage_manifest_sha256)
      || !isSha256(indexOrigin.manifest_sha256)
      || !isNonEmptyString(indexOrigin.index_identity_id)
    ) {
      throw new Error("PREVIEW_ORIGIN_IDENTITY_INVALID");
    }
    const candidateEnvelope = data.candidate_envelope;
    if (
      candidateEnvelope?.schema_version !== "eidos.v06.exact-term-candidate-envelope.v1"
      || candidateEnvelope?.status !== "candidate_evidence"
      || candidateEnvelope.lookup_scope !== "LOCAL_SYNTHETIC_BASELINE"
      || candidateEnvelope.semantic_support !== "NOT_EVALUATED"
      || candidateEnvelope.evaluation_status !== "NOT_EVALUATED"
      || candidateEnvelope.final_answer_produced !== false
      || !Array.isArray(candidateEnvelope.candidates)
      || candidateEnvelope.candidates.length !== 1
      || candidateEnvelope.source_release_ref_id !== sourceOrigin.fixture_id
      || candidateEnvelope.corpus_manifest_sha256 !== indexOrigin.corpus_manifest_sha256
      || candidateEnvelope.lineage_manifest_sha256 !== indexOrigin.lineage_manifest_sha256
      || candidateEnvelope.index_identity_id !== indexOrigin.index_identity_id
      || candidateEnvelope.manifest_sha256 !== indexOrigin.manifest_sha256
    ) {
      throw new Error("CANDIDATE_ENVELOPE_PROVENANCE_INVALID");
    }
    const candidate = candidateEnvelope.candidates[0];
    if (!hasExactFields(candidate, CANDIDATE_FIELDS)) {
      throw new Error("CANDIDATE_FIELDS_INVALID");
    }
    for (const field of LOCATOR_EXPECTATION_FIELDS) {
      if (candidate[field] !== locatorExpectations[field]) {
        throw new Error("CANDIDATE_LOCATOR_INVALID");
      }
    }
    if (typeof candidate.exact_text !== "string" || typeof data.exact_phrase !== "string") {
      throw new Error("CANDIDATE_SOURCE_TEXT_INVALID");
    }
    const codePointLength = Array.from(candidate.exact_text).length;
    if (
      candidate.source_binding !== "VERIFIED_AGAINST_PROVIDED_CORPUS_RECORD_BYTES"
      || candidate.corpus_record_provenance_status !== "CALLER_SUPPLIED_NOT_AUTHENTICATED"
      || candidate.role !== "user"
      || candidate.semantic_support !== "NOT_EVALUATED"
      || candidate.source_time !== null
      || candidate.source_time_status !== "unknown"
      || candidate.exact_text !== data.exact_phrase
      || !Number.isSafeInteger(candidate.start_offset)
      || !Number.isSafeInteger(candidate.end_offset)
      || candidate.start_offset !== 0
      || candidate.end_offset !== codePointLength
    ) {
      throw new Error("CANDIDATE_SOURCE_BINDING_INVALID");
    }
    if (
      data.miss_envelope?.schema_version !== "eidos.v06.exact-term-candidate-envelope.v1"
      || data.miss_envelope?.status !== "abstained"
      || data.miss_envelope.lookup_scope !== "LOCAL_SYNTHETIC_BASELINE"
      || data.miss_envelope.abstention_reason !== "NO_EXACT_HIT"
      || data.miss_envelope.semantic_support !== "NOT_EVALUATED"
      || data.miss_envelope.evaluation_status !== "NOT_EVALUATED"
      || data.miss_envelope.final_answer_produced !== false
      || !Array.isArray(data.miss_envelope.candidates)
      || data.miss_envelope.candidates.length !== 0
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

  function validateLookupResponse(response, baseline, expectedTermSha256) {
    if (
      !hasExactFields(response, LOOKUP_RESPONSE_FIELDS)
      || response.schema_version !== "eidos.v06.m5-local-lookup-response.v1"
      || response.preview_only !== true
      || response.not_evaluation_data !== true
      || response.source_origin?.fixture_sha256 !== baseline.source_origin.fixture_sha256
      || response.source_origin?.fixture_status !== "synthetic_only"
      || response.source_origin?.provenance_status !== "NOT_INDEPENDENTLY_VERIFIED"
      || response.index_origin?.index_identity_id !== baseline.index_origin.index_identity_id
      || response.index_origin?.manifest_sha256 !== baseline.index_origin.manifest_sha256
      || response.index_origin?.preparation_status !== "PREPARATION_ONLY"
      || response.index_origin?.runnable !== false
      || response.index_origin?.provenance_status !== "NOT_INDEPENDENTLY_VERIFIED"
    ) {
      throw new Error("LOOKUP_RESPONSE_PROVENANCE_INVALID");
    }
    const envelope = response.candidate_envelope;
    if (
      envelope?.schema_version !== "eidos.v06.exact-term-candidate-envelope.v1"
      || envelope.lookup_scope !== "LOCAL_SYNTHETIC_BASELINE"
      || envelope.evaluation_status !== "NOT_EVALUATED"
      || envelope.semantic_support !== "NOT_EVALUATED"
      || envelope.final_answer_produced !== false
      || envelope.index_provenance_status !== "NOT_VERIFIED_BY_ADAPTER"
      || !isSha256(expectedTermSha256)
      || envelope.exact_term_sha256 !== expectedTermSha256
      || !Array.isArray(envelope.candidates)
    ) {
      throw new Error("LOOKUP_ENVELOPE_INVALID");
    }
    if (envelope.status === "candidate_evidence") {
      if (
        !hasExactFields(envelope, HIT_ENVELOPE_FIELDS)
        || envelope.candidate_status !== "synthetic_conditional"
        || envelope.candidates.length !== 1
        || envelope.abstention_reason !== null
        || envelope.index_identity_id !== baseline.index_origin.index_identity_id
        || envelope.source_release_ref_id !== baseline.source_origin.fixture_id
        || envelope.corpus_manifest_sha256 !== baseline.index_origin.corpus_manifest_sha256
        || envelope.lineage_manifest_sha256 !== baseline.index_origin.lineage_manifest_sha256
        || envelope.manifest_sha256 !== baseline.index_origin.manifest_sha256
      ) {
        throw new Error("LOOKUP_HIT_IDENTITY_INVALID");
      }
      const candidate = envelope.candidates[0];
      if (!hasExactFields(candidate, CANDIDATE_FIELDS)) {
        throw new Error("CANDIDATE_FIELDS_INVALID");
      }
      for (const field of LOCATOR_EXPECTATION_FIELDS) {
        if (candidate[field] !== baseline.source_origin.locator_expectations[field]) {
          throw new Error("CANDIDATE_LOCATOR_INVALID");
        }
      }
      if (
        candidate.role !== "user"
        || candidate.exact_text !== baseline.exact_phrase
        || candidate.source_time !== null
        || candidate.source_time_status !== "unknown"
        || candidate.source_binding !== "VERIFIED_AGAINST_PROVIDED_CORPUS_RECORD_BYTES"
        || candidate.corpus_record_provenance_status !== "CALLER_SUPPLIED_NOT_AUTHENTICATED"
        || candidate.semantic_support !== "NOT_EVALUATED"
        || candidate.start_offset !== 0
        || candidate.end_offset !== Array.from(candidate.exact_text).length
      ) {
        throw new Error("CANDIDATE_SOURCE_BINDING_INVALID");
      }
      return envelope;
    }
    if (
      envelope.status === "abstained"
      && hasExactFields(envelope, MISS_ENVELOPE_FIELDS)
      && envelope.candidate_status === "synthetic_conditional"
      && envelope.abstention_reason === "NO_EXACT_HIT"
      && envelope.candidates.length === 0
    ) {
      return envelope;
    }
    throw new Error("LOOKUP_ABSTENTION_INVALID");
  }

  async function hashQuery(query, cryptoObject) {
    if (!cryptoObject?.subtle || typeof TextEncoder !== "function") {
      throw new Error("LOCAL_QUERY_HASH_UNAVAILABLE");
    }
    const bytes = new TextEncoder().encode(query);
    const digest = await cryptoObject.subtle.digest("SHA-256", bytes);
    return Array.from(new Uint8Array(digest), (value) => value.toString(16).padStart(2, "0")).join("");
  }

  function mount(document, windowObject, previewData) {
    const data = validatePreviewData(previewData);
    const ids = [
      "response-panel",
      "response-status",
      "question-preview",
      "lookup-loading",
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
      "question-form",
      "question-input",
      "require-known-time",
      "reset-preview",
    ];
    const elements = Object.fromEntries(ids.map((id) => [id, document.getElementById(id)]));
    const scenarioButtons = Array.from(document.querySelectorAll("[data-scenario]"));
    let requestGeneration = 0;

    function clearResult() {
      requestGeneration += 1;
      elements["response-panel"].hidden = true;
      elements["response-panel"].setAttribute("aria-busy", "false");
      elements["lookup-loading"].hidden = true;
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

    function showUnknownTime(envelope) {
      const timeGate = deriveTimeGate(envelope);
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
      else if (name === "unknown_time") showUnknownTime(data.candidate_envelope);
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
    elements["question-form"].addEventListener("submit", async (event) => {
      event.preventDefault();
      const query = elements["question-input"].value;
      clearResult();
      const activeGeneration = requestGeneration;
      elements["response-panel"].hidden = false;
      elements["response-panel"].setAttribute("aria-busy", "true");
      elements["lookup-loading"].hidden = false;
      elements["response-status"].textContent = "Checking exact phrase…";
      if (!windowObject || typeof windowObject.fetch !== "function") {
        showPreviewError();
        return;
      }
      try {
        const response = await windowObject.fetch("/api/lookup", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ query }),
        });
        if (!response.ok) throw new Error("LOCAL_PREVIEW_REQUEST_FAILED");
        const payload = await response.json();
        const queryDigest = await hashQuery(query, windowObject.crypto);
        const envelope = validateLookupResponse(payload, data, queryDigest);
        if (activeGeneration !== requestGeneration) return;
        if (
          elements["require-known-time"].checked
          && envelope.status === "candidate_evidence"
        ) {
          showUnknownTime(envelope);
        } else if (envelope.status === "candidate_evidence") {
          showCandidate(envelope);
        } else {
          showMiss(envelope);
        }
      } catch (_error) {
        if (activeGeneration === requestGeneration) showPreviewError();
      }
    });
    elements["reset-preview"].addEventListener("click", () => {
      clearResult();
      elements["question-input"].value = "";
      elements["require-known-time"].checked = false;
    });

    elements["provenance-origin"].textContent = data.source_origin.path;
    elements["provenance-fixture-hash"].textContent = data.source_origin.fixture_sha256;
    elements["provenance-index-status"].textContent = `${data.index_origin.preparation_status}; runnable=${data.index_origin.runnable}; provenance ${data.index_origin.provenance_status.toLowerCase()}`;
    elements["provenance-release"].textContent = data.index_origin.source_release_ref_id;
    elements["provenance-corpus-hash"].textContent = data.index_origin.corpus_manifest_sha256;
    elements["provenance-lineage-hash"].textContent = data.index_origin.lineage_manifest_sha256;
    elements["provenance-index-hash"].textContent = data.index_origin.manifest_sha256;

    clearResult();
    if (windowObject) windowObject.__v06GroundedAnswerPreview = Object.freeze({
      clearResult,
      show,
      validateLookupResponse,
      validatePreviewData,
      scenarios: SCENARIOS,
    });

    function showPreviewError() {
      clearResult();
      elements["response-panel"].hidden = false;
      elements["abstained-content"].hidden = false;
      elements["response-status"].textContent = "Local preview unavailable";
      elements["question-preview"].textContent = "No lookup result was displayed. Restart the loopback preview and try again.";
      elements["abstention-reason"].textContent = "LOCAL_PREVIEW_UNAVAILABLE";
    }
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
