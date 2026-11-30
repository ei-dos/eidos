"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { mount, SCENARIOS, SOURCE_TEXT, validatePreview } = require("../../prototypes/v06/app.js");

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
  const ids = ["response-panel", "response-status", "question-preview", "answered-content", "claims-list", "abstained-content", "abstention-reason", "reset-preview"];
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

test("answered preview discloses exact synthetic source only when opened", () => {
  const document = createDocument();
  mount(document, {});
  document.buttons[0].click();

  assert.equal(document.elements["response-panel"].hidden, false);
  assert.equal(document.elements["response-status"].textContent, "answered");
  assert.equal(document.elements["answered-content"].hidden, false);
  assert.equal(document.elements["abstained-content"].hidden, true);
  const card = document.elements["claims-list"].children[0];
  assert.equal(card.children[0].textContent, SOURCE_TEXT);
  const details = card.children[1];
  assert.equal(details.tagName, "details");
  assert.equal(details.open, undefined);
  assert.equal(details.children[0].textContent, "Show exact source and evidence");
  const evidenceRows = details.children[1].children;
  assert.equal(evidenceRows.at(-1).textContent, SOURCE_TEXT);
  assert.equal(evidenceRows[17].textContent, "Unknown");
  assert.equal(evidenceRows[5].textContent, "synthetic-v06-candidate");
});
test("each abstention clears prior claim evidence and shows only its reason", () => {
  const document = createDocument();
  mount(document, {});
  document.buttons[0].click();
  for (const name of ["unsupported", "unknown_time", "conflict", "ambiguity"]) {
    document.buttons.find((button) => button.dataset.scenario === name).click();
    assert.equal(document.elements["response-status"].textContent, "abstained");
    assert.equal(document.elements["answered-content"].hidden, true);
    assert.equal(document.elements["claims-list"].children.length, 0);
    assert.equal(document.elements["abstention-reason"].textContent, name.replaceAll("_", " "));
  }
});

test("reset clears answer, evidence, reason, and question preview", () => {
  const document = createDocument();
  mount(document, {});
  document.buttons[0].click();
  document.elements["reset-preview"].click();
  assert.equal(document.elements["response-panel"].hidden, true);
  assert.equal(document.elements["claims-list"].children.length, 0);
  assert.equal(document.elements["question-preview"].textContent, "");
  assert.equal(document.elements["response-status"].textContent, "");
});

test("scenario envelopes preserve time-unknown and abstention-without-evidence constraints", () => {
  assert.equal(SCENARIOS.answered.response.claims[0].evidence.source_time, null);
  assert.equal(SCENARIOS.answered.response.requires_source_time, false);
  for (const reason of ["unsupported", "unknown_time", "conflict", "ambiguity"]) {
    assert.equal(SCENARIOS[reason].response.status, "abstained");
    assert.deepEqual(SCENARIOS[reason].response.evidence, []);
    assert.equal(validatePreview(SCENARIOS[reason]).reason, reason);
  }
});
