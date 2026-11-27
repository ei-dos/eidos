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
  const importedReviews = new Map();
  let adjudication = null;
  let selection = null;
  const exampleId = "v05-example-walk-001";
  const protocolVersion = "v05-annotation-v3";
  const registryVersion = "ulm-synthetic-v1";
  const guidelineVersion = "mapping-guideline-v1";
  const sourcePath = "evals/fixtures/v05/sources/m1-source-record-v1.json";
  const registryPath = "evals/fixtures/ulm-synthetic-v1.json";
  const guidelinePath = "evals/fixtures/v05/guidelines/mapping-guideline-v1.json";
  const configPaths = new Set([
    "configs/v05/dataset-config-v1.json",
    "configs/v05/dataset-config-v2.json",
  ]);
  const schemaId = "eidos.v05.review-handoff";
  const schemaVersion = 1;
  const sourceChecksum = "315534fa557b4a58cdf09fe011db4f6f145c1693c88978f1ec64d711e43a1ce4";
  const registryChecksum = "ed0f216d22363e6236888ab6c76484a27a3bd37764fbfce58cfd5cbda8205c64";
  const guidelineChecksum = "6ac0e6c5c0e4d1af56cda402d438cbeb7ba565d6672f85b8d2836655957ee9d2";
  const approvedSourceId = "m1-source-record-v1";
  let releaseBindingReady = false;
  const conceptIds = new Set(["synthetic:morning-walk", "synthetic:creative-writing"]);
  const expressionTypes = new Set(["emotion", "intent", "preference", "fact", "other", "unknown"]);
  const byId = (id) => document.getElementById(id);
  const codePointOffset = (utf16Offset) => Array.from(sourceText.slice(0, utf16Offset)).length;
  const sha256 = async (value) => Array.from(new Uint8Array(await window.crypto.subtle.digest("SHA-256", new TextEncoder().encode(value))), (byte) => byte.toString(16).padStart(2, "0")).join("");

  function canonicalJson(value) {
    if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
    if (value && typeof value === "object") return `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${canonicalJson(value[key])}`).join(",")}}`;
    return JSON.stringify(value);
  }

  function assertKeys(value, expectedKeys, code) {
    if (!value || typeof value !== "object" || Array.isArray(value) || canonicalJson(Object.keys(value).sort()) !== canonicalJson([...expectedKeys].sort())) throw new Error(code);
  }

  function includesSourceText(value, fieldName = "") {
    if (typeof value === "string") {
      if (fieldName !== "alias" && fieldName !== "unknown_reason") return false;
      const sourceTexts = [sourceText, "Here is a short synthetic acknowledgement."];
      const exactSourceTerms = new Set(sourceTexts.flatMap((text) => text.match(/[\p{L}\p{N}]+/gu) || [])
        .map((term) => term.toLocaleLowerCase("en-US")));
      const compactValue = value.normalize("NFKC").replace(/[^\p{L}\p{N}]/gu, "").toLocaleLowerCase("en-US");
      if (compactValue.length === 1 && exactSourceTerms.has(compactValue)) return true;
      const sourceTerms = new Set(sourceTexts.flatMap((text) => text.match(/[\p{L}\p{N}]+/gu) || [])
        .filter((term) => Array.from(term).length >= 3 || /[^\x00-\x7f]/u.test(term))
        .map((term) => term.toLocaleLowerCase("en-US")));
      const candidateTerms = value.match(/[\p{L}\p{N}]+/gu) || [];
      if (candidateTerms.some((term) => sourceTerms.has(term.toLocaleLowerCase("en-US")))) return true;
      const sourceLexemes = new Set(sourceTexts.flatMap((text) => text.split(/\s+/u)
        .map((part) => part.replace(/[^\p{L}\p{N}]/gu, "").toLocaleLowerCase("en-US"))
        .filter((part) => Array.from(part).length >= 3 || /[^\x00-\x7f]/u.test(part))));
      const candidateLexemes = value.split(/\s+/u)
        .map((part) => part.replace(/[^\p{L}\p{N}]/gu, "").toLocaleLowerCase("en-US"));
      if (candidateLexemes.some((part) => sourceLexemes.has(part))) return true;
      if ([...sourceLexemes].some((lexeme) => compactValue.includes(lexeme))) return true;
      const sourceSymbols = new Set([
        ...sourceTexts.flatMap((text) => text.match(/[^\p{L}\p{N}\s.,!?;:'"()[\]{}-]+/gu) || []),
      ]);
      const candidateSymbols = value.match(/[^\p{L}\p{N}\s.,!?;:'"()[\]{}-]+/gu) || [];
      return candidateSymbols.some((symbol) => sourceSymbols.has(symbol));
    }
    if (Array.isArray(value)) return value.some((item) => includesSourceText(item, fieldName));
    if (value && typeof value === "object") {
      return Object.entries(value).some(([key, item]) => includesSourceText(item, key));
    }
    return false;
  }

  function isValidAlias(alias) {
    return typeof alias === "string" && /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(alias);
  }

  function isOpaqueId(value, prefix) {
    return typeof value === "string"
      && new RegExp(`^${prefix}-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`).test(value);
  }

  async function getPinnedBinding() {
    // The host must inject the validated loader descriptor before this script; there is no local release default.
    const descriptor = window.__EIDOS_V05_RELEASE_DESCRIPTOR__;
    const expectedKeys = ["release_id", "manifest_sha256", "release_key", "source_id", "source_sha256", "registry_path", "registry_sha256", "guideline_version", "guideline_path", "guideline_sha256", "config_path", "config_sha256", "annotation_schema_version"];
    assertKeys(descriptor, expectedKeys, "RELEASE_DESCRIPTOR_REQUIRED");
    if (descriptor.source_id !== approvedSourceId) throw new Error("SOURCE_ID_NOT_ALLOWLISTED");
    if (descriptor.annotation_schema_version !== protocolVersion
      || descriptor.source_sha256 !== sourceChecksum
      || descriptor.registry_path !== registryPath
      || descriptor.registry_sha256 !== registryChecksum
      || descriptor.guideline_version !== guidelineVersion
      || descriptor.guideline_path !== guidelinePath
      || descriptor.guideline_sha256 !== guidelineChecksum
      || !configPaths.has(descriptor.config_path)) throw new Error("RELEASE_DESCRIPTOR_MISMATCH");
    for (const field of ["manifest_sha256", "release_key", "config_sha256"]) {
      if (typeof descriptor[field] !== "string" || !/^[0-9a-f]{64}$/.test(descriptor[field])) throw new Error("RELEASE_DESCRIPTOR_CHECKSUM_INVALID");
    }
    if (typeof descriptor.release_id !== "string" || !descriptor.release_id.trim() || typeof descriptor.source_id !== "string" || !descriptor.source_id.trim()) throw new Error("RELEASE_DESCRIPTOR_INVALID");
    const expectedReleaseKey = await sha256(canonicalJson({
      release_id: descriptor.release_id,
      source_id: descriptor.source_id,
      source_sha256: descriptor.source_sha256,
      manifest_sha256: descriptor.manifest_sha256,
    }));
    if (descriptor.release_key !== expectedReleaseKey) throw new Error("RELEASE_KEY_MISMATCH");
    return Object.freeze({
      release: { id: descriptor.release_id, manifest_sha256: descriptor.manifest_sha256, release_key: descriptor.release_key },
      source: { id: descriptor.source_id, record_id: locator.source_record_id, path: sourcePath, sha256: descriptor.source_sha256 },
      registry: { id: registryVersion, path: descriptor.registry_path, sha256: descriptor.registry_sha256 },
      guideline: { id: descriptor.guideline_version, path: descriptor.guideline_path, sha256: descriptor.guideline_sha256 },
      config: { path: descriptor.config_path, sha256: descriptor.config_sha256 },
      annotation_schema_version: descriptor.annotation_schema_version,
    });
  }

  async function refreshReleaseBinding() {
    try {
      await getPinnedBinding();
      releaseBindingReady = true;
      byId("handoff-file").disabled = false;
      byId("handoff-status").textContent = "Pinned release binding is ready. Imported JSON remains local to this browser.";
    } catch (error) {
      releaseBindingReady = false;
      byId("handoff-file").disabled = true;
      byId("handoff-status").textContent = `JSON handoff locked: ${error instanceof Error ? error.message : "RELEASE_DESCRIPTOR_REQUIRED"}. Local review state stays in this browser.`;
    }
    renderReviewer();
    return releaseBindingReady;
  }

  async function envelopeWithHash(fields) {
    return { ...fields, payload_sha256: await sha256(canonicalJson(fields)) };
  }

  async function verifyEnvelopeHash(envelope) {
    const { payload_sha256: receivedHash, ...fields } = envelope;
    return typeof receivedHash === "string" && receivedHash === await sha256(canonicalJson(fields));
  }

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

  function allReviewRecords() {
    return [...reviews.values(), ...importedReviews.values()];
  }

  function distinctAliasCount(records = allReviewRecords()) {
    return new Set(records.map((item) => aliasKey(item.alias))).size;
  }

  function aliasKey(alias) {
    return alias.trim().toLocaleLowerCase("en-US");
  }

  function isValidUnknownReason(value) {
    return typeof value === "string" && value.trim().length > 0 && Array.from(value).length <= 512;
  }

  function assertEvidenceShape(evidence, expectedPurpose, optional) {
    if (evidence == null && optional) return;
    if (!evidence || !evidence.evidence) throw new Error("EVIDENCE_REQUIRED");
    const item = evidence.evidence;
    assertKeys(evidence, ["evidence"], "EVIDENCE_SCHEMA_INVALID");
    assertKeys(item, ["locator", "start_offset", "end_offset", "source_text_sha256", "span_sha256", "purpose"], "EVIDENCE_SCHEMA_INVALID");
    assertKeys(item.locator, ["source_record_id", "conversation_group_id", "message_id", "content_part_id", "message_ordinal", "role", "source_time"], "SOURCE_LOCATOR_SCHEMA_INVALID");
    if (canonicalJson(item.locator) !== canonicalJson(locator)) throw new Error("SOURCE_LOCATOR_MISMATCH");
    if (!Number.isInteger(item.start_offset) || !Number.isInteger(item.end_offset) || item.start_offset < 0 || item.end_offset <= item.start_offset || item.end_offset > Array.from(sourceText).length) throw new Error("EVIDENCE_OFFSETS_INVALID");
    if (item.purpose !== expectedPurpose) throw new Error("EVIDENCE_PURPOSE_INVALID");
  }

  async function validateReview(review, alias) {
    const annotation = review && review.human_annotation;
    const mapping = review && review.mapping_judgment;
    if (!annotation || !mapping || !isValidAlias(alias)) throw new Error("REVIEW_SCHEMA_INVALID");
    if (includesSourceText(review) || includesSourceText(alias, "alias")) throw new Error("SOURCE_TEXT_FORBIDDEN");
    assertKeys(review, ["human_annotation", "mapping_judgment"], "REVIEW_SCHEMA_INVALID");
    assertKeys(annotation, ["annotation_id", "example_id", "annotator_id", "protocol_version", "review_state", "source_locator", "expression_type", "evidence", "unknown_reason"], "ANNOTATION_SCHEMA_INVALID");
    assertKeys(mapping, ["mapping_judgment_id", "example_id", "annotator_id", "review_state", "source_locator", "registry_version", "guideline_version", "expected_concept_id", "evidence", "unknown_reason"], "MAPPING_JUDGMENT_SCHEMA_INVALID");
    assertKeys(annotation.source_locator, ["source_record_id", "conversation_group_id", "message_id", "content_part_id", "message_ordinal", "role", "source_time"], "SOURCE_LOCATOR_SCHEMA_INVALID");
    assertKeys(mapping.source_locator, ["source_record_id", "conversation_group_id", "message_id", "content_part_id", "message_ordinal", "role", "source_time"], "SOURCE_LOCATOR_SCHEMA_INVALID");
    if (annotation.review_state !== "submitted" || mapping.review_state !== "submitted") throw new Error("REVIEW_NOT_SUBMITTED");
    if (annotation.example_id !== exampleId || mapping.example_id !== exampleId) throw new Error("EXAMPLE_ID_MISMATCH");
    if (annotation.annotator_id !== alias || mapping.annotator_id !== alias) throw new Error("ALIAS_MISMATCH");
    if (annotation.protocol_version !== protocolVersion || mapping.registry_version !== registryVersion || mapping.guideline_version !== guidelineVersion) throw new Error("REVIEW_VERSION_MISMATCH");
    if (canonicalJson(annotation.source_locator) !== canonicalJson(locator) || canonicalJson(mapping.source_locator) !== canonicalJson(locator)) throw new Error("SOURCE_LOCATOR_MISMATCH");
    if (!isOpaqueId(annotation.annotation_id, "annotation")
      || !isOpaqueId(mapping.mapping_judgment_id, "mapping")
      || annotation.annotation_id === mapping.mapping_judgment_id) throw new Error("REVIEW_ID_INVALID");
    if (!expressionTypes.has(annotation.expression_type)) throw new Error("EXPRESSION_TYPE_INVALID");
    if (annotation.expression_type === "unknown") {
      if (!isValidUnknownReason(annotation.unknown_reason)) throw new Error("UNKNOWN_REASON_INVALID");
      assertEvidenceShape(annotation.evidence, "context_only", true);
    } else {
      if (annotation.unknown_reason != null) throw new Error("UNKNOWN_REASON_ON_POSITIVE");
      assertEvidenceShape(annotation.evidence, "supporting", false);
    }
    if (mapping.expected_concept_id == null) {
      if (!isValidUnknownReason(mapping.unknown_reason)) throw new Error("MAPPING_UNKNOWN_REASON_INVALID");
      assertEvidenceShape(mapping.evidence, "context_only", true);
    } else {
      if (!conceptIds.has(mapping.expected_concept_id) || mapping.unknown_reason != null) throw new Error("MAPPING_CONCEPT_INVALID");
      assertEvidenceShape(mapping.evidence, "supporting", false);
    }
    for (const evidence of [annotation.evidence, mapping.evidence]) {
      if (!evidence) continue;
      const item = evidence.evidence;
      const codePoints = Array.from(sourceText);
      const span = codePoints.slice(item.start_offset, item.end_offset).join("");
      if (item.source_text_sha256 !== await sha256(sourceText) || item.span_sha256 !== await sha256(span)) throw new Error("EVIDENCE_CHECKSUM_MISMATCH");
    }
    return true;
  }

  async function makeReviewEnvelope(alias, review) {
    await validateReview(review, alias);
    return envelopeWithHash({
      schema_id: schemaId,
      schema_version: schemaVersion,
      annotation_schema_version: protocolVersion,
      kind: "review",
      binding: await getPinnedBinding(),
      alias,
      review,
    });
  }

  async function validateAndImportReview(envelope) {
    if (!envelope || envelope.schema_id !== schemaId || envelope.schema_version !== schemaVersion || envelope.annotation_schema_version !== protocolVersion || envelope.kind !== "review") throw new Error("HANDOFF_SCHEMA_MISMATCH");
    if (includesSourceText(envelope)) throw new Error("SOURCE_TEXT_FORBIDDEN");
    assertKeys(envelope, ["schema_id", "schema_version", "annotation_schema_version", "kind", "binding", "alias", "review", "payload_sha256"], "HANDOFF_SCHEMA_MISMATCH");
    const binding = await getPinnedBinding();
    assertKeys(envelope.binding, ["release", "source", "registry", "guideline", "config", "annotation_schema_version"], "HANDOFF_BINDING_MISMATCH");
    assertKeys(envelope.binding.release, ["id", "manifest_sha256", "release_key"], "HANDOFF_BINDING_MISMATCH");
    assertKeys(envelope.binding.source, ["id", "record_id", "path", "sha256"], "HANDOFF_BINDING_MISMATCH");
    assertKeys(envelope.binding.registry, ["id", "path", "sha256"], "HANDOFF_BINDING_MISMATCH");
    assertKeys(envelope.binding.guideline, ["id", "path", "sha256"], "HANDOFF_BINDING_MISMATCH");
    assertKeys(envelope.binding.config, ["path", "sha256"], "HANDOFF_BINDING_MISMATCH");
    if (canonicalJson(envelope.binding) !== canonicalJson(binding)) throw new Error("HANDOFF_BINDING_MISMATCH");
    if (!await verifyEnvelopeHash(envelope)) throw new Error("PAYLOAD_HASH_MISMATCH");
    await validateReview(envelope.review, envelope.alias);
    const key = aliasKey(envelope.alias);
    const existing = allReviewRecords();
    if (distinctAliasCount(existing) >= 2) throw new Error("REVIEW_PAIR_COMPLETE");
    if (existing.some((item) => aliasKey(item.alias) === key)) throw new Error("DUPLICATE_ALIAS");
    const incomingIds = [envelope.review.human_annotation.annotation_id, envelope.review.mapping_judgment.mapping_judgment_id];
    const seenIds = new Set(existing.flatMap((item) => [item.review.human_annotation.annotation_id, item.review.mapping_judgment.mapping_judgment_id]));
    if (incomingIds.some((id) => seenIds.has(id)) || new Set(incomingIds).size !== incomingIds.length) throw new Error("DUPLICATE_REVIEW_ID");
    importedReviews.set(envelope.alias, { alias: envelope.alias, review: envelope.review, envelope, payloadSha256: envelope.payload_sha256, origin: "imported" });
    renderReviewer();
    return { alias: envelope.alias, payload_sha256: envelope.payload_sha256 };
  }

  async function makeAdjudicationEnvelope() {
    if (!adjudication) throw new Error("ADJUDICATION_NOT_SAVED");
    if (includesSourceText(adjudication)) throw new Error("SOURCE_TEXT_FORBIDDEN");
    const expression = adjudication.expression;
    const mapping = adjudication.mapping;
    const records = allReviewRecords();
    const expectedAnnotationIds = records.map((item) => item.review.human_annotation.annotation_id);
    const expectedMappingIds = records.map((item) => item.review.mapping_judgment.mapping_judgment_id);
    if (!isOpaqueId(expression.adjudication_id, "adjudication")
      || !isOpaqueId(mapping.mapping_adjudication_id, "mapping-adjudication")
      || !Array.isArray(expression.annotation_ids)
      || !Array.isArray(mapping.mapping_judgment_ids)
      || expression.annotation_ids.length !== 2
      || mapping.mapping_judgment_ids.length !== 2
      || expression.annotation_ids.some((id) => !isOpaqueId(id, "annotation"))
      || mapping.mapping_judgment_ids.some((id) => !isOpaqueId(id, "mapping"))
      || canonicalJson(expression.annotation_ids) !== canonicalJson(expectedAnnotationIds)
      || canonicalJson(mapping.mapping_judgment_ids) !== canonicalJson(expectedMappingIds)) {
      throw new Error("ADJUDICATION_ID_INVALID");
    }
    if (!releaseBindingReady) await getPinnedBinding();
    for (const item of records) {
      if (!item.envelope) item.envelope = await makeReviewEnvelope(item.alias, item.review);
      item.payloadSha256 = item.envelope.payload_sha256;
    }
    const recordRefs = allReviewRecords().map((item) => ({
      alias: item.alias,
      annotation_id: item.review.human_annotation.annotation_id,
      mapping_judgment_id: item.review.mapping_judgment.mapping_judgment_id,
      payload_sha256: item.payloadSha256,
    }));
    if (recordRefs.length !== 2 || new Set(recordRefs.map((item) => aliasKey(item.alias))).size !== 2) throw new Error("ADJUDICATION_REVIEWS_INVALID");
    return envelopeWithHash({
      schema_id: schemaId,
      schema_version: schemaVersion,
      annotation_schema_version: protocolVersion,
      kind: "adjudication",
      binding: await getPinnedBinding(),
      review_refs: recordRefs,
      adjudication,
    });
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
    byId("submitted-review").textContent = submitted ? `Your review (${submitted.alias}) is submitted and locked for this demo.` : "";
    byId("export-review").classList.toggle("hidden", !submitted || !releaseBindingReady);
    const allReviews = allReviewRecords();
    const distinctAliases = new Set(allReviews.map((item) => aliasKey(item.alias)));
    const bothSubmitted = distinctAliases.size >= 2;
    if (releaseBindingReady) {
      byId("handoff-status").textContent = bothSubmitted
        ? "Two distinct reviews are available for adjudication."
        : `${allReviews.length} of 2 distinct reviews received. Reviews remain private until two distinct aliases have submitted or imported.`;
    }
    byId("adjudication").classList.toggle("hidden", !bothSubmitted);
    if (bothSubmitted) {
      const reviewSummary = allReviews.map((record) => {
        const annotation = record.review.human_annotation;
        const mapping = record.review.mapping_judgment;
        const annotationSpan = annotation.evidence
          ? ` · span “${Array.from(sourceText).slice(annotation.evidence.evidence.start_offset, annotation.evidence.evidence.end_offset).join("")}"`
          : "";
        const mappingSpan = mapping.evidence
          ? ` · mapping span “${Array.from(sourceText).slice(mapping.evidence.evidence.start_offset, mapping.evidence.evidence.end_offset).join("")}" (${mapping.evidence.evidence.purpose})`
          : "";
        return `${record.alias}: expression ${annotation.expression_type}${annotation.unknown_reason ? ` (${annotation.unknown_reason})` : ""}${annotationSpan}; mapping ${mapping.expected_concept_id || `unknown (${mapping.unknown_reason})`}${mappingSpan}.`;
      }).join(" ");
      byId("adjudication-summary").textContent = adjudication
        ? "A separate adjudication has been saved. The two reviews remain preserved."
        : `Both independent reviews are submitted and now visible for resolution. ${reviewSummary}`;
      byId("adjudication-form").classList.toggle("hidden", Boolean(adjudication));
      byId("adjudication-result").classList.toggle("hidden", !adjudication);
      byId("adjudication-result").textContent = adjudication ? "Separate adjudication saved; both original reviews are unchanged." : "";
      byId("export-adjudication").classList.toggle("hidden", !adjudication || !releaseBindingReady);
    }
  }

  byId("source-text").addEventListener("select", readSelection);
  byId("source-text").addEventListener("click", readSelection);
  byId("expression-type").addEventListener("change", toggleUnknownFields);
  byId("concept-id").addEventListener("change", toggleUnknownFields);
  byId("reviewer").addEventListener("change", () => {
    selection = null;
    byId("source-text").selectionStart = 0;
    byId("source-text").selectionEnd = 0;
    byId("selection-info").textContent = "No evidence span selected.";
    ["reviewer-alias", "expression-type", "unknown-reason", "concept-id", "mapping-unknown"].forEach((id) => { byId(id).value = ""; });
    ["context-evidence", "mapping-context-evidence"].forEach((id) => { byId(id).checked = false; });
    byId("form-error").textContent = "";
    toggleUnknownFields();
    renderReviewer();
  });

  byId("handoff-file").addEventListener("change", async (event) => {
    const file = event.target.files && event.target.files[0];
    if (!file) return;
    try {
      if (file.size > 262144) throw new Error("HANDOFF_FILE_TOO_LARGE");
      const envelope = JSON.parse(await file.text());
      const imported = await validateAndImportReview(envelope);
      byId("handoff-status").textContent = `Imported review from alias ${imported.alias}. SHA-256 binds the payload but does not authenticate its author.`;
    } catch (error) {
      byId("handoff-status").textContent = `Review import rejected: ${error instanceof Error ? error.message : "HANDOFF_INVALID"}`;
    } finally {
      event.target.value = "";
    }
  });

  function downloadJson(envelope, filename) {
    const blob = new Blob([`${JSON.stringify(envelope, null, 2)}\n`], { type: "application/json" });
    const objectUrl = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = objectUrl;
    anchor.download = filename;
    anchor.click();
    URL.revokeObjectURL(objectUrl);
  }

  byId("export-review").addEventListener("click", async () => {
    const record = reviews.get(byId("reviewer").value);
    if (!record || !releaseBindingReady) return;
    try {
      record.envelope ||= await makeReviewEnvelope(record.alias, record.review);
      record.payloadSha256 = record.envelope.payload_sha256;
      downloadJson(record.envelope, "eidos-v05-review.json");
    } catch (error) {
      byId("handoff-status").textContent = `Review export unavailable: ${error instanceof Error ? error.message : "HANDOFF_INVALID"}`;
    }
  });
  byId("export-adjudication").addEventListener("click", async () => {
    if (!adjudication || !releaseBindingReady) return;
    try {
      downloadJson(await makeAdjudicationEnvelope(), "eidos-v05-adjudication.json");
    } catch (error) {
      byId("handoff-status").textContent = `Adjudication export unavailable: ${error instanceof Error ? error.message : "HANDOFF_INVALID"}`;
    }
  });

  byId("review-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const expressionType = byId("expression-type").value;
    const unknownReason = byId("unknown-reason").value.trim() || null;
    const conceptId = byId("concept-id").value.trim() || null;
    const mappingUnknownReason = byId("mapping-unknown").value.trim() || null;
    const alias = byId("reviewer-alias").value.trim();
    const error = byId("form-error");
    error.textContent = "";
    const existingReviews = allReviewRecords();
    if (distinctAliasCount(existingReviews) >= 2) error.textContent = "The two-review handoff is complete.";
    else if (!isValidAlias(alias)) error.textContent = "Enter a pseudonymous ASCII alias of 1–64 letters, numbers, hyphens, or underscores; do not include source text.";
    else if (existingReviews.some((item) => aliasKey(item.alias) === aliasKey(alias))) error.textContent = "This alias is already used by another submitted review.";
    else if (!expressionType) error.textContent = "Choose an expression type.";
    else if (expressionType === "unknown" && !isValidUnknownReason(unknownReason)) error.textContent = "Enter a specific unknown reason of at most 512 characters.";
    else if (expressionType !== "unknown" && !selection) error.textContent = "Select an exact user-authored evidence span for a positive expression type.";
    else if (!conceptId && !isValidUnknownReason(mappingUnknownReason)) error.textContent = "Enter a specific mapping-unknown reason of at most 512 characters.";
    else if (conceptId && !selection) error.textContent = "Select exact user-authored evidence for a positive mapping judgment.";
    if (error.textContent) return;

    const annotationEvidence = selection ? await makeEvidence(expressionType === "unknown" ? "context_only" : "supporting") : null;
    const mappingEvidence = conceptId
      ? await makeEvidence("supporting")
      : (byId("mapping-context-evidence").checked ? await makeEvidence("context_only") : null);
    try {
      const reviewerId = byId("reviewer").value;
      const review = Object.freeze({
        human_annotation: Object.freeze({ annotation_id: `annotation-${window.crypto.randomUUID()}`, example_id: exampleId, annotator_id: alias, protocol_version: protocolVersion, review_state: "submitted", source_locator: { ...locator }, expression_type: expressionType, unknown_reason: expressionType === "unknown" ? unknownReason : null, evidence: expressionType === "unknown" && !byId("context-evidence").checked ? null : annotationEvidence }),
        mapping_judgment: Object.freeze({ mapping_judgment_id: `mapping-${window.crypto.randomUUID()}`, example_id: exampleId, annotator_id: alias, review_state: "submitted", source_locator: { ...locator }, expected_concept_id: conceptId, unknown_reason: conceptId ? null : mappingUnknownReason, evidence: mappingEvidence, registry_version: registryVersion, guideline_version: guidelineVersion }),
      });
      await validateReview(review, alias);
      let envelope = null;
      if (releaseBindingReady) envelope = await makeReviewEnvelope(alias, review);
      reviews.set(reviewerId, { alias, review, envelope, payloadSha256: envelope && envelope.payload_sha256, origin: "local" });
    } catch (failure) {
      error.textContent = failure instanceof Error ? failure.message : "REVIEW_SUBMISSION_INVALID";
      return;
    }
    renderReviewer();
  });

  byId("resolved-type").addEventListener("change", () => {
    byId("resolved-unknown-wrap").classList.toggle("hidden", byId("resolved-type").value !== "unknown");
  });
  byId("adjudication-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const expressionType = byId("resolved-type").value;
    const conceptId = byId("resolved-concept").value.trim() || null;
    const unknownReason = byId("resolved-unknown").value.trim() || null;
    const error = byId("adjudication-error");
    error.textContent = "";
    const mappingUnknownReason = byId("resolved-mapping-unknown").value.trim() || null;
    if (!expressionType) error.textContent = "Choose a resolved expression type.";
    else if (expressionType === "unknown" && !isValidUnknownReason(unknownReason)) error.textContent = "Enter a specific unknown resolution reason of at most 512 characters.";
    else if (expressionType !== "unknown" && !selection) error.textContent = "Select an exact user-authored evidence span for a positive expression resolution.";
    else if (!conceptId && !isValidUnknownReason(mappingUnknownReason)) error.textContent = "Enter a specific mapping resolution reason of at most 512 characters.";
    else if (conceptId && !selection) error.textContent = "Select exact user-authored evidence for a positive mapping resolution.";
    if (error.textContent) return;
    const adjudicatorId = byId("adjudicator").value;
    const selectedEvidence = selection ? await makeEvidence("supporting") : null;
    const reviewedRecords = allReviewRecords();
    if (distinctAliasCount(reviewedRecords) !== 2) {
      error.textContent = "Adjudication requires two distinct imported or submitted reviews.";
      return;
    }
    adjudication = Object.freeze({
      expression: Object.freeze({ adjudication_id: `adjudication-${window.crypto.randomUUID()}`, example_id: exampleId, annotation_ids: reviewedRecords.map((item) => item.review.human_annotation.annotation_id), adjudicator_id: adjudicatorId, protocol_version: protocolVersion, review_state: "resolved", source_locator: { ...locator }, expression_type: expressionType, unknown_reason: expressionType === "unknown" ? unknownReason : null, evidence: expressionType === "unknown" ? (byId("resolved-context-evidence").checked ? await makeEvidence("context_only") : null) : selectedEvidence }),
      mapping: Object.freeze({ mapping_adjudication_id: `mapping-adjudication-${window.crypto.randomUUID()}`, example_id: exampleId, mapping_judgment_ids: reviewedRecords.map((item) => item.review.mapping_judgment.mapping_judgment_id), adjudicator_id: adjudicatorId, review_state: "resolved", source_locator: { ...locator }, expected_concept_id: conceptId, unknown_reason: conceptId ? null : mappingUnknownReason, evidence: conceptId ? selectedEvidence : (byId("resolved-mapping-context-evidence").checked ? await makeEvidence("context_only") : null), registry_version: registryVersion, guideline_version: guidelineVersion }),
    });
    renderReviewer();
  });

  toggleUnknownFields();
  byId("handoff-file").disabled = true;
  renderReviewer();
  // Exposed only for the dependency-free synthetic DOM acceptance test.
  if (typeof window !== "undefined") {
    const api = { reviews, importedReviews, get adjudication() { return adjudication; }, locator, codePointOffset, getPinnedBinding, validateAndImportReview, makeAdjudicationEnvelope, refreshReleaseBinding };
    api.readyPromise = refreshReleaseBinding();
    window.__v05ReviewDemo = api;
  }
})();
