(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root && root.document) api.mount(root.document, root);
})(typeof window === "object" ? window : globalThis, function () {
  "use strict";

  const SOURCE_TEXT = "I enjoy morning walks.";
  const EVIDENCE = Object.freeze({
    source_import_id: "synthetic-v06-import",
    observation_candidate_id: "synthetic-v06-candidate",
    message_id: "synthetic-v06-message",
    source_record_id: "synthetic-v06-record",
    content_part_id: "synthetic-v06-text-part",
    evidence_span_id: "synthetic-v06-span",
    start_offset: 0,
    end_offset: SOURCE_TEXT.length,
    exact_text: SOURCE_TEXT,
    source_time: null,
  });

  const SCENARIOS = Object.freeze({
    answered: {
      question: "Synthetic preview question — not submitted",
      response: {
        status: "answered",
        requires_source_time: false,
        claims: [{ claim: SOURCE_TEXT, evidence: EVIDENCE }],
      },
    },
    unsupported: { question: "Unsupported preview — not submitted", response: abstention("unsupported") },
    unknown_time: { question: "Time-constrained preview — not submitted", response: abstention("unknown_time", true) },
    conflict: { question: "Conflict preview — not submitted", response: abstention("conflict") },
    ambiguity: { question: "Ambiguous preview — not submitted", response: abstention("ambiguity") },
  });

  function abstention(reason, requiresSourceTime = false) {
    return { status: "abstained", reason, evidence: [], requires_source_time: requiresSourceTime };
  }

  function validatePreview(scenario) {
    if (!scenario || typeof scenario !== "object" || !scenario.response) throw new Error("PREVIEW_INVALID");
    const response = scenario.response;
    if (response.requires_source_time !== false && response.requires_source_time !== true) throw new Error("SOURCE_TIME_REQUIREMENT_INVALID");
    if (response.status === "abstained") {
      if (!new Set(["unsupported", "unknown_time", "conflict", "ambiguity"]).has(response.reason) || !Array.isArray(response.evidence) || response.evidence.length !== 0) throw new Error("ABSTENTION_INVALID");
      return response;
    }
    if (response.status !== "answered" || !Array.isArray(response.claims) || response.claims.length === 0) throw new Error("ANSWER_INVALID");
    for (const item of response.claims) {
      const evidence = item && item.evidence;
      if (typeof item.claim !== "string" || !item.claim.trim() || !evidence || typeof evidence !== "object") throw new Error("CLAIM_INVALID");
      if (evidence.source_record_id !== "synthetic-v06-record" || evidence.message_id !== "synthetic-v06-message" || evidence.content_part_id !== "synthetic-v06-text-part") throw new Error("SOURCE_LOCATOR_INVALID");
      if (evidence.source_time !== null || response.requires_source_time) throw new Error("SOURCE_TIME_UNAVAILABLE");
      if (evidence.start_offset !== 0 || evidence.end_offset !== SOURCE_TEXT.length || evidence.exact_text !== SOURCE_TEXT || SOURCE_TEXT.slice(evidence.start_offset, evidence.end_offset) !== evidence.exact_text) throw new Error("SOURCE_SPAN_INVALID");
    }
    return response;
  }

  function mount(document, windowObject) {
    const ids = ["response-panel", "response-status", "question-preview", "answered-content", "claims-list", "abstained-content", "abstention-reason", "reset-preview"];
    const elements = Object.fromEntries(ids.map((id) => [id, document.getElementById(id)]));
    const scenarioButtons = Array.from(document.querySelectorAll("[data-scenario]"));

    function clear() {
      elements["response-panel"].hidden = true;
      elements["answered-content"].hidden = true;
      elements["abstained-content"].hidden = true;
      elements["response-status"].textContent = "";
      elements["question-preview"].textContent = "";
      elements["abstention-reason"].textContent = "";
      elements["claims-list"].replaceChildren();
    }

    function show(name) {
      const scenario = SCENARIOS[name];
      const response = validatePreview(scenario);
      clear();
      elements["response-panel"].hidden = false;
      elements["question-preview"].textContent = scenario.question;
      elements["response-status"].textContent = response.status;
      if (response.status === "abstained") {
        elements["abstained-content"].hidden = false;
        elements["abstention-reason"].textContent = response.reason.replaceAll("_", " ");
        return;
      }
      elements["answered-content"].hidden = false;
      for (const claim of response.claims) elements["claims-list"].appendChild(renderClaim(document, claim));
    }

    for (const button of scenarioButtons) button.addEventListener("click", () => show(button.dataset.scenario));
    elements["reset-preview"].addEventListener("click", clear);
    clear();
    if (windowObject) windowObject.__v06GroundedAnswerPreview = Object.freeze({ clear, show, validatePreview });
  }

  function renderClaim(document, item) {
    const evidence = item.evidence;
    const listItem = document.createElement("li");
    listItem.className = "claim-card";
    const claim = document.createElement("p");
    claim.className = "claim-text";
    claim.textContent = item.claim;
    const details = document.createElement("details");
    details.className = "evidence-disclosure";
    const summary = document.createElement("summary");
    summary.textContent = "Show exact source and evidence";
    const dl = document.createElement("dl");
    dl.className = "evidence-grid";
    const fields = [
      ["Source role", "user"],
      ["Import", evidence.source_import_id],
      ["Observation candidate", evidence.observation_candidate_id],
      ["Source record", evidence.source_record_id],
      ["Message", evidence.message_id],
      ["Content part", evidence.content_part_id],
      ["Evidence span", evidence.evidence_span_id],
      ["Code-point span", `[${evidence.start_offset}, ${evidence.end_offset})`],
      ["Source time", evidence.source_time === null ? "Unknown" : evidence.source_time],
      ["Exact source text", evidence.exact_text],
    ];
    for (const [label, value] of fields) {
      const term = document.createElement("dt");
      term.textContent = label;
      const description = document.createElement("dd");
      description.textContent = value;
      dl.appendChild(term);
      dl.appendChild(description);
    }
    details.appendChild(summary);
    details.appendChild(dl);
    listItem.appendChild(claim);
    listItem.appendChild(details);
    return listItem;
  }

  return Object.freeze({ SCENARIOS, SOURCE_TEXT, mount, validatePreview });
});
