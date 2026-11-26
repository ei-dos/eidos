"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");
const { webcrypto } = require("node:crypto");
const { createHash } = require("node:crypto");
const { TextEncoder } = require("node:util");

const root = path.resolve(__dirname, "../..");

class Element {
  constructor(id) {
    this.id = id;
    this.value = "";
    this.textContent = "";
    this.selectionStart = 0;
    this.selectionEnd = 0;
    this.options = [];
    this.listeners = {};
    this.classes = new Set();
    this.classList = { toggle: (name, force) => force ? this.classes.add(name) : this.classes.delete(name) };
  }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  dispatch(name, event = {}) { return this.listeners[name]?.({ preventDefault() {}, target: this, ...event }); }
}

function loadDemo() {
  const ids = ["source-text", "selection-info", "expression-type", "unknown-reason-wrap", "context-evidence-wrap", "concept-id", "mapping-unknown-wrap", "mapping-context-wrap", "mapping-context-evidence", "reviewer", "review-status", "review-form", "submitted-review", "adjudication", "adjudication-summary", "adjudication-form", "adjudication-result", "form-error", "unknown-reason", "context-evidence", "mapping-unknown", "resolved-type", "resolved-unknown-wrap", "resolved-concept", "resolved-unknown", "resolved-mapping-unknown", "resolved-context-evidence", "resolved-mapping-context-evidence", "adjudicator", "adjudication-error"];
  const elements = Object.fromEntries(ids.map((id) => [id, new Element(id)]));
  elements.reviewer.value = "reviewer-1";
  elements["reviewer"].value = "reviewer-1";
  elements["source-text"].value = "I enjoy 산책🙂.";
  elements["expression-type"].value = "preference";
  const html = fs.readFileSync(path.join(root, "prototypes/v05/index.html"), "utf8");
  for (const id of ["concept-id", "resolved-concept"]) {
    const selectMarkup = html.match(new RegExp(`<select id="${id}">([\\s\\S]*?)<\\/select>`))[1];
    elements[id].options = Array.from(selectMarkup.matchAll(/<option value="([^"]*)">/g), (match) => match[1]);
    elements[id].value = elements[id].options[0];
  }
  elements["review-form"].classList = elements["review-form"].classList;
  elements["adjudication-form"].classList = elements["adjudication-form"].classList;
  const document = { getElementById: (id) => elements[id] };
  const window = { crypto: webcrypto };
  const source = fs.readFileSync(path.join(root, "prototypes/v05/app.js"), "utf8");
  vm.runInNewContext(source, { document, window, Object, Array, Map, Boolean, String, TextEncoder, Uint8Array });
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

test("submits a positive expression and separate mapping judgment with exact user evidence", async () => {
  const { elements, api } = loadDemo();
  elements["concept-id"].value = "synthetic:morning-walk";
  await elements["review-form"].dispatch("submit");
  assert.match(elements["form-error"].textContent, /exact user-authored evidence span/);
  chooseExactSpan(elements);
  await elements["review-form"].dispatch("submit");
  const review = api.reviews.get("reviewer-1");
  assert.equal(review.human_annotation.review_state, "submitted");
  assert.equal(review.human_annotation.expression_type, "preference");
  assert.equal(review.human_annotation.evidence.evidence.start_offset, 8);
  assert.equal(review.human_annotation.evidence.evidence.end_offset, 11);
  assert.equal(review.human_annotation.evidence.evidence.locator.role, "user");
  assert.equal(review.human_annotation.evidence.evidence.purpose, "supporting");
  assert.equal(review.human_annotation.evidence.evidence.source_text_sha256, createHash("sha256").update("I enjoy 산책🙂.").digest("hex"));
  assert.equal(review.human_annotation.evidence.evidence.span_sha256, createHash("sha256").update("산책🙂").digest("hex"));
  assert.equal(review.mapping_judgment.expected_concept_id, "synthetic:morning-walk");
  assert.equal(review.mapping_judgment.registry_version, "ulm-synthetic-v1");
  assert.equal(review.mapping_judgment.guideline_version, "mapping-guideline-v1");
  assert.equal(review.mapping_judgment.evidence.evidence.span_sha256.length, 64);
  assert.equal(elements["review-form"].classes.has("hidden"), true);
});

test("requires unknown reason, constrains attached span to context, and gates separate adjudication", async () => {
  const { elements, api } = loadDemo();
  elements["expression-type"].value = "unknown";
  elements["concept-id"].value = "";
  await elements["review-form"].dispatch("submit");
  assert.match(elements["form-error"].textContent, /reason/);
  elements["unknown-reason"].value = "ambiguous_expression";
  elements["mapping-unknown"].value = "ambiguous_expression";
  elements["mapping-context-evidence"].checked = true;
  chooseExactSpan(elements);
  elements["context-evidence"].checked = true;
  await elements["review-form"].dispatch("submit");
  assert.equal(api.reviews.get("reviewer-1").human_annotation.evidence.evidence.purpose, "context_only");
  assert.equal(api.reviews.get("reviewer-1").mapping_judgment.evidence.evidence.purpose, "context_only");
  assert.equal(elements.adjudication.classes.has("hidden"), true);
  assert.doesNotMatch(elements["adjudication-summary"].textContent, /reviewer-1|ambiguous_expression/);

  elements.reviewer.value = "reviewer-2";
  elements.reviewer.dispatch("change");
  assert.equal(elements["expression-type"].value, "");
  assert.equal(elements["concept-id"].value, "");
  assert.equal(elements["selection-info"].textContent, "No evidence span selected.");
  elements["expression-type"].value = "fact";
  elements["concept-id"].value = "synthetic:creative-writing";
  chooseExactSpan(elements);
  await elements["review-form"].dispatch("submit");
  assert.equal(elements.adjudication.classes.has("hidden"), false);
  assert.match(elements["adjudication-summary"].textContent, /reviewer-1: expression unknown/);
  assert.match(elements["adjudication-summary"].textContent, /reviewer-2: expression fact/);
  assert.equal(elements["submitted-review"].textContent, "Your independent review is submitted and locked for this demo.");
  assert.equal(elements["adjudication-form"].classes.has("hidden"), false);
  elements["resolved-type"].value = "preference";
  elements["resolved-concept"].value = "synthetic:morning-walk";
  await elements["adjudication-form"].dispatch("submit");
  assert.equal(api.adjudication.expression.review_state, "resolved");
  assert.deepEqual(Array.from(api.adjudication.expression.annotation_ids), ["reviewer-1-annotation", "reviewer-2-annotation"]);
  assert.equal(api.adjudication.mapping.expected_concept_id, "synthetic:morning-walk");
  assert.deepEqual(Array.from(api.adjudication.mapping.mapping_judgment_ids), ["reviewer-1-mapping-judgment", "reviewer-2-mapping-judgment"]);
  assert.equal(elements["adjudication-result"].classes.has("hidden"), false);
  assert.equal(api.reviews.get("reviewer-1").human_annotation.expression_type, "unknown");
  assert.equal(api.reviews.get("reviewer-2").human_annotation.expression_type, "fact");
});

test("screen contains no expected answer or model candidate leakage", () => {
  const html = fs.readFileSync(path.join(root, "prototypes/v05/index.html"), "utf8");
  const js = fs.readFileSync(path.join(root, "prototypes/v05/app.js"), "utf8");
  const registry = JSON.parse(fs.readFileSync(path.join(root, "evals/fixtures/ulm-synthetic-v1.json"), "utf8"));
  const registeredConceptIds = registry.concepts.map((concept) => concept.concept_id);
  assert.doesNotMatch(html + js, /gold_label|expected_label|machine_candidate|model_suggestion/i);
  assert.match(html, /2025-02-03T09:15:00\+09:00/);
  assert.match(html, /ulm-synthetic-v1/);
  assert.deepEqual(loadDemo().elements["concept-id"].options.slice(1), registeredConceptIds);
  assert.deepEqual(loadDemo().elements["resolved-concept"].options.slice(1), registeredConceptIds);
  assert.equal(loadDemo().elements["concept-id"].value, "");
  assert.equal(loadDemo().elements["resolved-concept"].value, "");
  assert.doesNotMatch(html, /placeholder="[^"]*(synthetic:morning-walk|synthetic:creative-writing)/);
});
