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

function testOnlyReleaseDescriptor(configPath = "configs/v05/dataset-config-v1.json") {
  // Explicit test fixture only; the prototype ships with no release descriptor default.
  const descriptor = {
    release_id: "test-only-release",
    manifest_sha256: "a".repeat(64),
    release_key: "",
    source_id: "m1-source-record-v1",
    source_sha256: "315534fa557b4a58cdf09fe011db4f6f145c1693c88978f1ec64d711e43a1ce4",
    registry_path: "evals/fixtures/ulm-synthetic-v1.json",
    registry_sha256: "ed0f216d22363e6236888ab6c76484a27a3bd37764fbfce58cfd5cbda8205c64",
    guideline_version: "mapping-guideline-v1",
    guideline_path: "evals/fixtures/v05/guidelines/mapping-guideline-v1.json",
    guideline_sha256: "6ac0e6c5c0e4d1af56cda402d438cbeb7ba565d6672f85b8d2836655957ee9d2",
    config_path: configPath,
    config_sha256: "b".repeat(64),
    annotation_schema_version: "v05-annotation-v3",
  };
  descriptor.release_key = createHash("sha256").update(canonicalJson({
    release_id: descriptor.release_id,
    source_id: descriptor.source_id,
    source_sha256: descriptor.source_sha256,
    manifest_sha256: descriptor.manifest_sha256,
  })).digest("hex");
  return descriptor;
}

function loadDemo({ withReleaseDescriptor = true, configPath } = {}) {
  const ids = ["source-text", "selection-info", "expression-type", "unknown-reason-wrap", "context-evidence-wrap", "concept-id", "mapping-unknown-wrap", "mapping-context-wrap", "mapping-context-evidence", "reviewer", "reviewer-alias", "review-status", "review-form", "submitted-review", "export-review", "handoff-file", "handoff-status", "export-adjudication", "adjudication", "adjudication-summary", "adjudication-form", "adjudication-result", "form-error", "unknown-reason", "context-evidence", "mapping-unknown", "resolved-type", "resolved-unknown-wrap", "resolved-concept", "resolved-unknown", "resolved-mapping-unknown", "resolved-context-evidence", "resolved-mapping-context-evidence", "adjudicator", "adjudication-error"];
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
  if (withReleaseDescriptor) window.__EIDOS_V05_RELEASE_DESCRIPTOR__ = testOnlyReleaseDescriptor(configPath);
  const source = fs.readFileSync(path.join(root, "prototypes/v05/app.js"), "utf8");
  vm.runInNewContext(source, { document, window, Object, Array, Map, Boolean, String, TextEncoder, Uint8Array });
  elements.readyPromise = window.__v05ReviewDemo.readyPromise;
  return { elements, api: window.__v05ReviewDemo, window };
}

test("accepts the separately pinned v2 config binding without changing v1 handoffs", async () => {
  const { elements, api } = loadDemo({ configPath: "configs/v05/dataset-config-v2.json" });
  await elements.readyPromise;

  assert.equal(elements["handoff-file"].disabled, false);
  assert.equal((await api.getPinnedBinding()).config.path, "configs/v05/dataset-config-v2.json");
});

function chooseExactSpan(elements) {
  // UTF-16 [8, 12) is “산책🙂”; its Unicode code-point span is [8, 11).
  elements["source-text"].selectionStart = 8;
  elements["source-text"].selectionEnd = 12;
  elements["source-text"].dispatch("select");
}

function canonicalJson(value) {
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  if (value && typeof value === "object") return `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${canonicalJson(value[key])}`).join(",")}}`;
  return JSON.stringify(value);
}

function resignEnvelope(envelope) {
  const { payload_sha256: _oldHash, ...fields } = envelope;
  return { ...fields, payload_sha256: createHash("sha256").update(canonicalJson(fields)).digest("hex") };
}

async function submitPositive(elements, alias, slot = "reviewer-1") {
  await elements.readyPromise;
  if (elements.reviewer.value !== slot) {
    elements.reviewer.value = slot;
    elements.reviewer.dispatch("change");
  }
  elements["reviewer-alias"].value = alias;
  elements["expression-type"].value = "preference";
  elements["concept-id"].value = "synthetic:morning-walk";
  chooseExactSpan(elements);
  await elements["review-form"].dispatch("submit");
  assert.equal(elements["form-error"].textContent, "");
  return elements;
}

test("converts browser UTF-16 selection boundaries to exact code-point evidence offsets", () => {
  const { elements, api } = loadDemo();
  chooseExactSpan(elements);
  assert.equal(api.codePointOffset(12), 11);
  assert.equal(elements["selection-info"].textContent, "Selected “산책🙂” · code-point offsets 8–11 (end exclusive).");
});

test("submits a positive expression and separate mapping judgment with exact user evidence", async () => {
  const { elements, api } = loadDemo();
  await elements.readyPromise;
  elements["reviewer-alias"].value = "moss";
  elements["concept-id"].value = "synthetic:morning-walk";
  await elements["review-form"].dispatch("submit");
  assert.match(elements["form-error"].textContent, /exact user-authored evidence span/);
  chooseExactSpan(elements);
  await elements["review-form"].dispatch("submit");
  const record = api.reviews.get("reviewer-1");
  const review = record.review;
  assert.equal(review.human_annotation.review_state, "submitted");
  assert.equal(review.human_annotation.protocol_version, "v05-annotation-v3");
  assert.equal(review.human_annotation.annotator_id, "moss");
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
  assert.equal(record.envelope.kind, "review");
  assert.equal(record.envelope.annotation_schema_version, "v05-annotation-v3");
  assert.equal(record.envelope.payload_sha256.length, 64);
  assert.equal(elements["review-form"].classes.has("hidden"), true);
});

test("requires unknown reason, constrains attached span to context, and gates separate adjudication", async () => {
  const { elements, api } = loadDemo();
  await elements.readyPromise;
  elements["reviewer-alias"].value = "moss";
  elements["expression-type"].value = "unknown";
  elements["concept-id"].value = "";
  await elements["review-form"].dispatch("submit");
  assert.match(elements["form-error"].textContent, /reason/);
  elements["unknown-reason"].value = "The statement is open to two readings.";
  elements["mapping-unknown"].value = "No registry concept is a sufficiently close match.";
  elements["mapping-context-evidence"].checked = true;
  chooseExactSpan(elements);
  elements["context-evidence"].checked = true;
  await elements["review-form"].dispatch("submit");
  assert.equal(api.reviews.get("reviewer-1").review.human_annotation.evidence.evidence.purpose, "context_only");
  assert.equal(api.reviews.get("reviewer-1").review.mapping_judgment.evidence.evidence.purpose, "context_only");
  assert.equal(elements.adjudication.classes.has("hidden"), true);
  assert.doesNotMatch(elements["adjudication-summary"].textContent, /moss|two readings/);

  elements.reviewer.value = "reviewer-2";
  elements.reviewer.dispatch("change");
  assert.equal(elements["expression-type"].value, "");
  assert.equal(elements["concept-id"].value, "");
  assert.equal(elements["selection-info"].textContent, "No evidence span selected.");
  elements["expression-type"].value = "fact";
  elements["reviewer-alias"].value = "fern";
  elements["concept-id"].value = "synthetic:creative-writing";
  chooseExactSpan(elements);
  await elements["review-form"].dispatch("submit");
  assert.equal(elements.adjudication.classes.has("hidden"), false);
  assert.match(elements["adjudication-summary"].textContent, /moss: expression unknown/);
  assert.match(elements["adjudication-summary"].textContent, /fern: expression fact/);
  assert.match(elements["submitted-review"].textContent, /fern.*submitted/);
  assert.equal(elements["adjudication-form"].classes.has("hidden"), false);
  elements["resolved-type"].value = "unknown";
  elements["resolved-unknown"].value = "The independent judgments do not resolve the expression type.";
  elements["resolved-concept"].value = "";
  elements["resolved-mapping-unknown"].value = "Neither reviewer established a common registry concept.";
  await elements["adjudication-form"].dispatch("submit");
  assert.equal(api.adjudication.expression.review_state, "resolved");
  assert.equal(api.adjudication.expression.unknown_reason, "The independent judgments do not resolve the expression type.");
  assert.deepEqual(Array.from(api.adjudication.expression.annotation_ids), [api.reviews.get("reviewer-1").review.human_annotation.annotation_id, api.reviews.get("reviewer-2").review.human_annotation.annotation_id]);
  assert.equal(api.adjudication.mapping.expected_concept_id, null);
  assert.equal(api.adjudication.mapping.unknown_reason, "Neither reviewer established a common registry concept.");
  assert.deepEqual(Array.from(api.adjudication.mapping.mapping_judgment_ids), [api.reviews.get("reviewer-1").review.mapping_judgment.mapping_judgment_id, api.reviews.get("reviewer-2").review.mapping_judgment.mapping_judgment_id]);
  assert.equal(elements["adjudication-result"].classes.has("hidden"), false);
  assert.equal(api.reviews.get("reviewer-1").review.human_annotation.expression_type, "unknown");
  assert.equal(api.reviews.get("reviewer-2").review.human_annotation.expression_type, "fact");
  const adjudicationEnvelope = await api.makeAdjudicationEnvelope();
  assert.equal(adjudicationEnvelope.kind, "adjudication");
  assert.deepEqual(adjudicationEnvelope.review_refs.map((ref) => ref.annotation_id), api.adjudication.expression.annotation_ids);
  assert.deepEqual(adjudicationEnvelope.review_refs.map((ref) => ref.mapping_judgment_id), api.adjudication.mapping.mapping_judgment_ids);
  assert.deepEqual(Array.from(adjudicationEnvelope.review_refs, (ref) => ref.payload_sha256), [api.reviews.get("reviewer-1").payloadSha256, api.reviews.get("reviewer-2").payloadSha256]);
  assert.doesNotMatch(JSON.stringify(adjudicationEnvelope), /I enjoy 산책🙂\.|Here is a short synthetic acknowledgement\./);
  api.adjudication.expression.annotation_ids[0] = "enjoy";
  await assert.rejects(api.makeAdjudicationEnvelope(), /ADJUDICATION_ID_INVALID/);
});

test("screen contains no expected answer or model candidate leakage", () => {
  const html = fs.readFileSync(path.join(root, "prototypes/v05/index.html"), "utf8");
  const js = fs.readFileSync(path.join(root, "prototypes/v05/app.js"), "utf8");
  const registry = JSON.parse(fs.readFileSync(path.join(root, "evals/fixtures/ulm-synthetic-v1.json"), "utf8"));
  const guidelineBytes = fs.readFileSync(path.join(root, "evals/fixtures/v05/guidelines/mapping-guideline-v1.json"));
  const registeredConceptIds = registry.concepts.map((concept) => concept.concept_id);
  assert.doesNotMatch(html + js, /gold_label|expected_label|machine_candidate|model_suggestion/i);
  assert.match(html, /2025-02-03T09:15:00\+09:00/);
  assert.match(html, /ulm-synthetic-v1/);
  assert.equal(createHash("sha256").update(guidelineBytes).digest("hex"), "6ac0e6c5c0e4d1af56cda402d438cbeb7ba565d6672f85b8d2836655957ee9d2");
  assert.deepEqual(loadDemo().elements["concept-id"].options.slice(1), registeredConceptIds);
  assert.deepEqual(loadDemo().elements["resolved-concept"].options.slice(1), registeredConceptIds);
  assert.equal(loadDemo().elements["concept-id"].value, "");
  assert.equal(loadDemo().elements["resolved-concept"].value, "");
  assert.doesNotMatch(html, /placeholder="[^"]*(synthetic:morning-walk|synthetic:creative-writing)/);
});

test("review handoffs round-trip locally without source text and reveal only after a second distinct alias", async () => {
  const author = loadDemo();
  await submitPositive(author.elements, "moss");
  const envelope = author.api.reviews.get("reviewer-1").envelope;
  const json = JSON.stringify(envelope);
  assert.equal(envelope.schema_id, "eidos.v05.review-handoff");
  assert.equal(envelope.schema_version, 1);
  assert.equal(envelope.annotation_schema_version, "v05-annotation-v3");
  assert.deepEqual(Object.keys(envelope.binding).sort(), ["annotation_schema_version", "config", "guideline", "registry", "release", "source"]);
  assert.equal(envelope.binding.release.id, "test-only-release");
  assert.equal(envelope.binding.release.manifest_sha256, "a".repeat(64));
  assert.equal(envelope.binding.release.release_key, testOnlyReleaseDescriptor().release_key);
  assert.equal(envelope.binding.source.id, "m1-source-record-v1");
  assert.equal(envelope.binding.source.record_id, "source-record-v05-walk-001");
  assert.equal(envelope.binding.source.path, "evals/fixtures/v05/sources/m1-source-record-v1.json");
  assert.equal(envelope.binding.source.sha256, createHash("sha256").update(fs.readFileSync(path.join(root, "evals/fixtures/v05/sources/m1-source-record-v1.json"))).digest("hex"));
  assert.equal(envelope.binding.registry.id, "ulm-synthetic-v1");
  assert.equal(envelope.binding.registry.path, "evals/fixtures/ulm-synthetic-v1.json");
  assert.equal(envelope.binding.registry.sha256, createHash("sha256").update(fs.readFileSync(path.join(root, "evals/fixtures/ulm-synthetic-v1.json"))).digest("hex"));
  assert.equal(envelope.binding.guideline.id, "mapping-guideline-v1");
  assert.equal(envelope.binding.guideline.path, "evals/fixtures/v05/guidelines/mapping-guideline-v1.json");
  assert.equal(envelope.binding.config.path, "configs/v05/dataset-config-v1.json");
  assert.equal(envelope.binding.config.sha256, "b".repeat(64));
  assert.equal(envelope.binding.annotation_schema_version, "v05-annotation-v3");
  assert.equal(envelope.binding.guideline.sha256, "6ac0e6c5c0e4d1af56cda402d438cbeb7ba565d6672f85b8d2836655957ee9d2");
  assert.doesNotMatch(json, /I enjoy 산책🙂\.|Here is a short synthetic acknowledgement\./);
  assert.equal(envelope.payload_sha256, resignEnvelope(envelope).payload_sha256);

  const recipient = loadDemo();
  await recipient.elements.readyPromise;
  await recipient.elements["handoff-file"].dispatch("change", {
    target: { files: [{ text: async () => json }], value: "review.json" },
  });
  assert.equal(recipient.api.importedReviews.size, 1);
  assert.equal(recipient.elements.adjudication.classes.has("hidden"), true);
  assert.match(recipient.elements["handoff-status"].textContent, /Imported review from alias moss/);
  await submitPositive(recipient.elements, "fern");
  assert.equal(recipient.elements.adjudication.classes.has("hidden"), false);
  assert.match(recipient.elements["adjudication-summary"].textContent, /moss: expression preference/);
  assert.match(recipient.elements["adjudication-summary"].textContent, /fern: expression preference/);
});

test("rejects handoffs with changed versions or source, unknown concepts, duplicate IDs, or duplicate aliases", async () => {
  const author = loadDemo();
  await submitPositive(author.elements, "moss");
  const validEnvelope = author.api.reviews.get("reviewer-1").envelope;
  const recipient = loadDemo();
  await recipient.elements.readyPromise;

  const wrongVersion = { ...validEnvelope, annotation_schema_version: "v05-annotation-v2" };
  await assert.rejects(recipient.api.validateAndImportReview(wrongVersion), /HANDOFF_SCHEMA_MISMATCH/);

  const wrongSource = structuredClone(validEnvelope);
  wrongSource.review.human_annotation.source_locator.message_id = "message-other";
  await assert.rejects(recipient.api.validateAndImportReview(resignEnvelope(wrongSource)), /SOURCE_LOCATOR_MISMATCH/);

  const unknownConcept = structuredClone(validEnvelope);
  unknownConcept.review.mapping_judgment.expected_concept_id = "synthetic:unregistered";
  await assert.rejects(recipient.api.validateAndImportReview(resignEnvelope(unknownConcept)), /MAPPING_CONCEPT_INVALID/);

  await recipient.api.validateAndImportReview(validEnvelope);
  const duplicateAlias = structuredClone(validEnvelope);
  duplicateAlias.alias = "MOSS";
  duplicateAlias.review.human_annotation.annotator_id = "MOSS";
  duplicateAlias.review.mapping_judgment.annotator_id = "MOSS";
  await assert.rejects(recipient.api.validateAndImportReview(resignEnvelope(duplicateAlias)), /DUPLICATE_ALIAS/);

  const duplicateIds = structuredClone(validEnvelope);
  duplicateIds.alias = "fern";
  duplicateIds.review.human_annotation.annotator_id = "fern";
  duplicateIds.review.mapping_judgment.annotator_id = "fern";
  await assert.rejects(recipient.api.validateAndImportReview(resignEnvelope(duplicateIds)), /DUPLICATE_REVIEW_ID/);

  const badHash = structuredClone(validEnvelope);
  badHash.alias = "changed";
  await assert.rejects(recipient.api.validateAndImportReview(badHash), /PAYLOAD_HASH_MISMATCH/);
});

test("rejects source excerpts in free-text reasons, aliases, and imported review IDs", async () => {
  const local = loadDemo({ withReleaseDescriptor: true });
  await local.elements.readyPromise;
  local.elements["reviewer-alias"].value = "moss";
  local.elements["expression-type"].value = "unknown";
  local.elements["unknown-reason"].value = "산책🙂";
  local.elements["mapping-unknown"].value = "No supported registry concept.";
  await local.elements["review-form"].dispatch("submit");
  assert.equal(local.elements["form-error"].textContent, "SOURCE_TEXT_FORBIDDEN");
  assert.equal(local.api.reviews.size, 0);
  local.elements["unknown-reason"].value = "I";
  await local.elements["review-form"].dispatch("submit");
  assert.equal(local.elements["form-error"].textContent, "SOURCE_TEXT_FORBIDDEN");
  local.elements["unknown-reason"].value = "I cannot resolve this from the available context.";
  await local.elements["review-form"].dispatch("submit");
  assert.equal(local.elements["form-error"].textContent, "");
  assert.equal(local.api.reviews.size, 1);

  const author = loadDemo({ withReleaseDescriptor: true });
  await submitPositive(author.elements, "moss");
  const valid = author.api.reviews.get("reviewer-1").envelope;

  const quotedReason = structuredClone(valid);
  quotedReason.review.human_annotation.unknown_reason = "산책🙂";
  await assert.rejects(
    author.api.validateAndImportReview(resignEnvelope(quotedReason)),
    /SOURCE_TEXT_FORBIDDEN/,
  );

  const quotedAlias = structuredClone(valid);
  quotedAlias.alias = "산책🙂";
  quotedAlias.review.human_annotation.annotator_id = "산책🙂";
  quotedAlias.review.mapping_judgment.annotator_id = "산책🙂";
  await assert.rejects(
    author.api.validateAndImportReview(resignEnvelope(quotedAlias)),
    /SOURCE_TEXT_FORBIDDEN/,
  );

  const singleLetterAlias = structuredClone(valid);
  singleLetterAlias.alias = "I";
  singleLetterAlias.review.human_annotation.annotator_id = "I";
  singleLetterAlias.review.mapping_judgment.annotator_id = "I";
  await assert.rejects(
    author.api.validateAndImportReview(resignEnvelope(singleLetterAlias)),
    /SOURCE_TEXT_FORBIDDEN/,
  );

  const quotedId = structuredClone(valid);
  quotedId.review.human_annotation.annotation_id = "annotation-enjoy-0000-0000-0000-000000000000";
  await assert.rejects(
    author.api.validateAndImportReview(resignEnvelope(quotedId)),
    /REVIEW_ID_INVALID/,
  );
});

test("fails closed for JSON handoff when the host has not supplied the pinned release descriptor", async () => {
  const author = loadDemo();
  await submitPositive(author.elements, "moss");
  const validEnvelope = author.api.reviews.get("reviewer-1").envelope;
  const localOnly = loadDemo({ withReleaseDescriptor: false });
  await localOnly.elements.readyPromise;
  assert.equal(localOnly.elements["handoff-file"].disabled, true);
  assert.match(localOnly.elements["handoff-status"].textContent, /RELEASE_DESCRIPTOR_REQUIRED/);
  await submitPositive(localOnly.elements, "fern");
  assert.equal(localOnly.api.reviews.get("reviewer-1").envelope, null);
  assert.equal(localOnly.elements["export-review"].classes.has("hidden"), true);
  await assert.rejects(localOnly.api.validateAndImportReview(validEnvelope), /RELEASE_DESCRIPTOR_REQUIRED/);
  const wrongSourceDescriptor = testOnlyReleaseDescriptor();
  wrongSourceDescriptor.source_id = "wrong-source";
  localOnly.window.__EIDOS_V05_RELEASE_DESCRIPTOR__ = wrongSourceDescriptor;
  assert.equal(await localOnly.api.refreshReleaseBinding(), false);
  assert.match(localOnly.elements["handoff-status"].textContent, /SOURCE_ID_NOT_ALLOWLISTED/);
  localOnly.window.__EIDOS_V05_RELEASE_DESCRIPTOR__ = testOnlyReleaseDescriptor();
  assert.equal(await localOnly.api.refreshReleaseBinding(), true);
  assert.equal(localOnly.elements["handoff-file"].disabled, false);
  assert.equal(localOnly.elements["export-review"].classes.has("hidden"), false);
  await localOnly.api.validateAndImportReview(validEnvelope);
  assert.equal(localOnly.elements.adjudication.classes.has("hidden"), false);
});

test("rejects UNKNOWN reasons longer than 512 code points on submit, import, and adjudication", async () => {
  const oversized = "r".repeat(513);
  const form = loadDemo();
  await form.elements.readyPromise;
  form.elements["reviewer-alias"].value = "moss";
  form.elements["expression-type"].value = "unknown";
  form.elements["unknown-reason"].value = oversized;
  form.elements["mapping-unknown"].value = "No specific mapping is supported.";
  await form.elements["review-form"].dispatch("submit");
  assert.match(form.elements["form-error"].textContent, /512/);
  assert.equal(form.api.reviews.size, 0);
  form.elements["unknown-reason"].value = "🙂".repeat(512);
  await form.elements["review-form"].dispatch("submit");
  assert.equal(form.api.reviews.size, 1);
  assert.equal(Array.from(form.api.reviews.get("reviewer-1").review.human_annotation.unknown_reason).length, 512);

  const validAuthor = loadDemo();
  await submitPositive(validAuthor.elements, "fern");
  const invalidImport = structuredClone(validAuthor.api.reviews.get("reviewer-1").envelope);
  invalidImport.review.human_annotation.expression_type = "unknown";
  invalidImport.review.human_annotation.unknown_reason = oversized;
  invalidImport.review.human_annotation.evidence = null;
  const recipient = loadDemo();
  await recipient.elements.readyPromise;
  await assert.rejects(recipient.api.validateAndImportReview(resignEnvelope(invalidImport)), /UNKNOWN_REASON_INVALID/);

  const adjudicator = loadDemo();
  await submitPositive(adjudicator.elements, "moss");
  await submitPositive(adjudicator.elements, "fern", "reviewer-2");
  adjudicator.elements["resolved-type"].value = "unknown";
  adjudicator.elements["resolved-unknown"].value = oversized;
  adjudicator.elements["resolved-concept"].value = "";
  adjudicator.elements["resolved-mapping-unknown"].value = "No common registry concept.";
  await adjudicator.elements["adjudication-form"].dispatch("submit");
  assert.match(adjudicator.elements["adjudication-error"].textContent, /512/);
  assert.equal(adjudicator.api.adjudication, null);
});
