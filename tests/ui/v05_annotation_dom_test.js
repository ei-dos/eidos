"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");

const root = path.resolve(__dirname, "../..");

class Element {
  constructor(id) {
    this.id = id;
    this.value = "";
    this.textContent = "";
    this.selectionStart = 0;
    this.selectionEnd = 0;
    this.listeners = {};
    this.classes = new Set();
    this.classList = { toggle: (name, force) => force ? this.classes.add(name) : this.classes.delete(name) };
  }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  dispatch(name, event = {}) { this.listeners[name]?.({ preventDefault() {}, target: this, ...event }); }
}

function loadDemo() {
  const ids = ["source-text", "selection-info", "expression-type", "unknown-reason-wrap", "context-evidence-wrap", "concept-id", "mapping-unknown-wrap", "reviewer", "review-status", "review-form", "submitted-review", "adjudication", "adjudication-summary", "adjudication-form", "adjudication-result", "form-error", "unknown-reason", "context-evidence", "mapping-unknown", "resolved-type", "resolved-unknown-wrap", "resolved-concept", "resolved-unknown", "resolved-mapping-unknown", "adjudicator", "adjudication-error"];
  const elements = Object.fromEntries(ids.map((id) => [id, new Element(id)]));
  elements.reviewer.value = "reviewer-1";
  elements["reviewer"].value = "reviewer-1";
  elements["source-text"].value = "I enjoy 산책🙂.";
  elements["expression-type"].value = "preference";
  elements["concept-id"].value = "preference:outdoor_activity";
  elements["review-form"].classList = elements["review-form"].classList;
  elements["adjudication-form"].classList = elements["adjudication-form"].classList;
  const document = { getElementById: (id) => elements[id] };
  const window = {};
  const source = fs.readFileSync(path.join(root, "prototypes/v05/app.js"), "utf8");
  vm.runInNewContext(source, { document, window, Object, Array, Map, Boolean, String });
  return { elements, api: window.__v05ReviewDemo };
}

function chooseExactSpan(elements) {
  // UTF-16 [8, 12) is “산책🙂”; its Unicode code-point span is [8, 11).
  elements["source-text"].selectionStart = 8;
  elements["source-text"].selectionEnd = 12;
  elements["source-text"].dispatch("select");
}

test("converts browser UTF-16 selection boundaries to exact code-point evidence offsets", () => {
  const { elements, api } = loadDemo();
  chooseExactSpan(elements);
  assert.equal(api.codePointOffset(12), 11);
  assert.equal(elements["selection-info"].textContent, "Selected “산책🙂” · code-point offsets 8–11 (end exclusive).");
});

test("submits a positive expression and separate mapping judgment with exact user evidence", () => {
  const { elements, api } = loadDemo();
  chooseExactSpan(elements);
  elements["review-form"].dispatch("submit");
  const review = api.reviews.get("reviewer-1");
  assert.equal(review.review_state, "submitted");
  assert.equal(review.human_annotation.expression_type, "preference");
  assert.equal(review.human_annotation.evidence.start_offset, 8);
  assert.equal(review.human_annotation.evidence.end_offset, 11);
  assert.equal(review.human_annotation.evidence.locator.role, "user");
  assert.equal(review.mapping_judgment.expected_concept_id, "preference:outdoor_activity");
  assert.equal(elements["review-form"].classes.has("hidden"), true);
});

test("requires unknown reason, constrains attached span to context, and gates separate adjudication", () => {
  const { elements, api } = loadDemo();
  elements["expression-type"].value = "unknown";
  elements["concept-id"].value = "";
  elements["review-form"].dispatch("submit");
  assert.match(elements["form-error"].textContent, /reason/);
  elements["unknown-reason"].value = "ambiguous_expression";
  elements["mapping-unknown"].value = "ambiguous_expression";
  chooseExactSpan(elements);
  elements["context-evidence"].checked = true;
  elements["review-form"].dispatch("submit");
  assert.equal(api.reviews.get("reviewer-1").human_annotation.evidence.purpose, "context_only");
  assert.equal(elements.adjudication.classes.has("hidden"), true);

  elements.reviewer.value = "reviewer-2";
  elements["expression-type"].value = "fact";
  elements["concept-id"].value = "fact:self_reported";
  elements["review-form"].dispatch("submit");
  assert.equal(elements.adjudication.classes.has("hidden"), false);
  assert.match(elements["adjudication-summary"].textContent, /remain private/);
  assert.equal(elements["submitted-review"].textContent, "Your independent review is submitted and locked for this demo.");
  assert.equal(elements["adjudication-form"].classes.has("hidden"), false);
  elements["resolved-type"].value = "preference";
  elements["resolved-concept"].value = "preference:outdoor_activity";
  elements["adjudication-form"].dispatch("submit");
  assert.equal(api.adjudication.expression.review_state, "resolved");
  assert.deepEqual(Array.from(api.adjudication.expression.annotation_ids), ["reviewer-1", "reviewer-2"]);
  assert.equal(api.adjudication.mapping.expected_concept_id, "preference:outdoor_activity");
  assert.equal(elements["adjudication-result"].classes.has("hidden"), false);
  assert.equal(api.reviews.get("reviewer-1").human_annotation.expression_type, "unknown");
  assert.equal(api.reviews.get("reviewer-2").human_annotation.expression_type, "fact");
});

test("screen contains no expected answer or model candidate leakage", () => {
  const html = fs.readFileSync(path.join(root, "prototypes/v05/index.html"), "utf8");
  const js = fs.readFileSync(path.join(root, "prototypes/v05/app.js"), "utf8");
  assert.doesNotMatch(html + js, /gold_label|expected_label|machine_candidate|model_suggestion/i);
});
