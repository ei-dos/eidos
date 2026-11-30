"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const previewData = require("../../prototypes/v06/preview-data.js");
const { mount, SCENARIOS, validatePreviewData } = require("../../prototypes/v06/app.js");

class Element {
  constructor(tag = "div") {
    this.tagName = tag;
    this.children = [];
    this.listeners = {};
    this.hidden = false;
    this.textContent = "";
    this.dataset = {};
    this.className = "";
  }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  dispatch(name) { this.listeners[name]?.({ target: this }); }
  appendChild(child) { this.children.push(child); return child; }
  replaceChildren(...children) { this.children = children; }
  click() { this.dispatch("click"); }
}

function createDocument() {
  const ids = [
    "response-panel", "response-status", "question-preview", "answered-content", "claims-list",
    "abstained-content", "abstention-reason", "abstention-boundary", "provenance-origin",
    "provenance-fixture-hash", "provenance-index-status", "provenance-release",
    "provenance-corpus-hash", "provenance-lineage-hash", "provenance-index-hash", "reset-preview",
  ];
  const elements = Object.fromEntries(ids.map((id) => [id, new Element(id === "reset-preview" ? "button" : "div")]));
  const buttons = ["answered", "unsupported", "unknown_time", "conflict", "ambiguity"].map((name) => {
    const button = new Element("button");
    button.dataset.scenario = name;
    return button;
  });
  return {
    elements,
    buttons,
    getElementById(id) { return elements[id]; },
    querySelectorAll(selector) { return selector === "[data-scenario]" ? buttons : []; },
    createElement(tag) { return new Element(tag); },
  };
}

test("preview consumes adapter candidate evidence, not an M2 answer", () => {
  const validated = validatePreviewData(previewData);
  const candidate = validated.candidate_envelope.candidates[0];
  assert.equal(validated.candidate_envelope.status, "candidate_evidence");
  assert.equal(validated.candidate_envelope.semantic_support, "NOT_EVALUATED");
  assert.equal(validated.candidate_envelope.final_answer_produced, false);
  assert.equal(candidate.source_time, null);
  assert.equal(candidate.source_time_status, "unknown");
  assert.equal(validated.source_origin.provenance_status, "NOT_INDEPENDENTLY_VERIFIED");
  assert.equal(validated.index_origin.provenance_status, "NOT_INDEPENDENTLY_VERIFIED");
  assert.deepEqual(Array.from(SCENARIOS), ["answered", "unsupported", "unknown_time", "conflict", "ambiguity"]);
});

test("preview rejects every candidate locator or ordinal mismatch", () => {
  const mutations = [
    ["corpus_record_id", "different-corpus-record"],
    ["source_record_id", "different-source"],
    ["conversation_group_id", "different-conversation"],
    ["message_id", "different-message"],
    ["content_part_id", "different-content-part"],
    ["message_ordinal", 1],
  ];

  for (const [field, value] of mutations) {
    const data = structuredClone(previewData);
    data.candidate_envelope.candidates[0][field] = value;
    assert.throws(
      () => validatePreviewData(data),
      /CANDIDATE_LOCATOR_INVALID/,
      `${field} mismatch should be rejected`,
    );
  }
});

test("preview rejects candidate provenance that disagrees with index provenance", () => {
  const data = structuredClone(previewData);
  data.candidate_envelope.corpus_manifest_sha256 = "0".repeat(64);

  assert.throws(() => validatePreviewData(data), /CANDIDATE_ENVELOPE_PROVENANCE_INVALID/);
});

test("preview rejects undeclared candidate fields before disclosure", () => {
  const data = structuredClone(previewData);
  data.candidate_envelope.candidates[0].raw_query = "unexpected content";

  assert.throws(() => validatePreviewData(data), /CANDIDATE_FIELDS_INVALID/);
});

test("exact phrase candidate discloses exact source only after explicit open", () => {
  const document = createDocument();
  mount(document, {}, previewData);
  document.buttons[0].click();

  assert.equal(document.elements["response-status"].textContent, "Exact phrase hit");
  assert.match(document.elements["question-preview"].textContent, /not a semantic answer/);
  assert.equal(document.elements["answered-content"].hidden, false);
  const card = document.elements["claims-list"].children[0];
  const disclosure = card.children[1];
  assert.equal(disclosure.tagName, "details");
  assert.equal(disclosure.open, undefined);
  assert.equal(disclosure.children[0].textContent, "Open exact source span");
  const evidenceRows = disclosure.children[1].children;
  assert.equal(evidenceRows.some((node) => node.textContent === "Unknown"), true);
  assert.equal(evidenceRows.some((node) => node.textContent === "CALLER_SUPPLIED_NOT_AUTHENTICATED"), true);
  assert.equal(evidenceRows.some((node) => node.textContent === candidateText()), true);
});

test("miss and unknown-time abstentions clear candidate evidence", () => {
  const document = createDocument();
  mount(document, {}, previewData);
  document.buttons[0].click();

  document.buttons.find((button) => button.dataset.scenario === "unsupported").click();
  assert.equal(document.elements["response-status"].textContent, "No exact phrase hit");
  assert.equal(document.elements["claims-list"].children.length, 0);
  assert.equal(document.elements["abstention-reason"].textContent, "NO_EXACT_HIT");

  document.buttons[0].click();
  document.buttons.find((button) => button.dataset.scenario === "unknown_time").click();
  assert.equal(document.elements["response-status"].textContent, "Preview time gate abstained");
  assert.match(document.elements["question-preview"].textContent, /source time is unknown/);
  assert.equal(document.elements["claims-list"].children.length, 0);
  assert.equal(document.elements["abstention-reason"].textContent, "UNKNOWN_TIME");
  assert.equal(document.elements["abstention-boundary"].textContent.includes("adapter itself does not infer"), true);
});

test("conflict and ambiguity retain conditional UI states without claiming adapter results", () => {
  const document = createDocument();
  mount(document, {}, previewData);
  document.buttons[0].click();
  for (const name of ["conflict", "ambiguity"]) {
    document.buttons.find((button) => button.dataset.scenario === name).click();
    assert.equal(document.elements["response-status"].textContent, "Conditional UI-only abstention");
    assert.equal(document.elements["claims-list"].children.length, 0);
    assert.equal(document.elements["abstention-reason"].textContent, name);
    assert.match(document.elements["abstention-boundary"].textContent, /not an evaluated lookup or M2 response/);
  }
});

test("reset clears prior candidate, source disclosure, and abstention state", () => {
  const document = createDocument();
  mount(document, {}, previewData);
  document.buttons[0].click();
  document.buttons.find((button) => button.dataset.scenario === "unknown_time").click();
  document.buttons[0].click();
  document.elements["reset-preview"].click();

  assert.equal(document.elements["response-panel"].hidden, true);
  assert.equal(document.elements["claims-list"].children.length, 0);
  assert.equal(document.elements["question-preview"].textContent, "");
  assert.equal(document.elements["response-status"].textContent, "");
  assert.equal(document.elements["abstention-reason"].textContent, "");
});

function candidateText() {
  return previewData.candidate_envelope.candidates[0].exact_text;
}
