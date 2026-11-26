"use strict";

const SOURCE_FIXTURE_URL = "../../evals/fixtures/m4-synthetic-journey-v1.json";
const REGISTRY_FIXTURE_URL = "../../evals/fixtures/ulm-synthetic-v1.json";

const elements = Object.fromEntries(
  [
    "demo-state", "reset-button", "sphere-stage", "registry-version", "concept-node",
    "concept-label", "unmapped-node", "sphere-empty-message", "state-message",
    "loading-card", "empty-card", "empty-title", "empty-copy", "error-card",
    "retry-button", "reset-card", "restore-button", "observation-details",
    "dimension-label", "observation-claim", "event-time", "observation-confidence",
    "evidence-confidence", "mapping-confidence", "mapping-note", "source-fixture",
    "source-message", "source-part", "source-role", "exact-evidence", "evidence-span",
    "mapping-status", "mapped-concept", "mapping-type", "mapping-version",
    "inspector-placeholder", "placeholder-title", "placeholder-copy",
    "demo-state-control",
    "question-form", "question-input", "answer-button", "answer-card", "answer-title",
    "answer-copy", "answer-evidence", "answer-source",
  ].map((id) => [id, document.getElementById(id)]),
);

let journey = null;
let loadGeneration = 0;
let selected = false;
let apiReady = false;

function requireString(value, field) {
  if (typeof value !== "string" || value.length === 0) {
    throw new Error(`Invalid synthetic fixture field: ${field}`);
  }
  return value;
}

function normalize(value) {
  return value.trim().toLocaleLowerCase("en-US").replace(/\s+/g, " ");
}

function buildJourney(source, registry) {
  if (source.fixture_status !== "synthetic_only") {
    throw new Error("Only the approved synthetic fixture can be displayed.");
  }
  const message = source.message;
  if (!message || message.role !== "user") {
    throw new Error("The synthetic source must be a user-authored message.");
  }

  const messageId = requireString(message.id, "message.id");
  const contentPartId = requireString(message.content_part_id, "message.content_part_id");
  const sourceText = requireString(message.text, "message.text");
  const match = /^I enjoy (.+)\.$/.exec(sourceText);
  if (!match) throw new Error("The synthetic observation rule did not match the source.");

  const claim = `Enjoys ${match[1]}`;
  const version = requireString(registry.registry_version, "registry_version");
  if (!Array.isArray(registry.concepts)) throw new Error("Invalid synthetic registry concepts.");
  const matches = [];
  for (const concept of registry.concepts) {
    if (!concept || typeof concept.concept_id !== "string" || !Array.isArray(concept.aliases)) {
      throw new Error("Invalid synthetic registry concept.");
    }
    for (const alias of concept.aliases) {
      if (typeof alias !== "string") throw new Error("Invalid synthetic registry alias.");
      if (normalize(alias) === normalize(claim)) matches.push({ concept, alias });
    }
  }
  if (matches.length > 1) throw new Error("The synthetic alias maps to more than one concept.");

  const codePointLength = Array.from(sourceText).length;
  const mapped = matches.length === 1;
  return {
    fixtureId: requireString(source.fixture_id, "fixture_id"),
    messageId,
    contentPartId,
    role: message.role,
    sourceText,
    claim,
    codePointLength,
    registryVersion: version,
    mapping: mapped
      ? {
          status: "mapped",
          conceptId: matches[0].concept.concept_id,
          conceptLabel: requireString(matches[0].concept.label, "concept.label"),
          alias: matches[0].alias,
          type: "synthetic_exact_alias",
          confidence: 1.0,
        }
      : { status: "unmapped", conceptId: null, conceptLabel: null, alias: null, type: null, confidence: null },
  };
}

function show(id, visible) {
  elements[id].hidden = !visible;
}

function setText(id, value) {
  elements[id].textContent = value;
}

function setState(state, message = "") {
  elements["demo-state"].value = state;
  elements["sphere-stage"].dataset.state = state;
  setText("state-message", message);
  for (const id of ["loading-card", "empty-card", "error-card", "reset-card"]) show(id, false);
  show("concept-node", false);
  show("unmapped-node", false);
  show("sphere-empty-message", false);
  show("observation-details", false);
  show("inspector-placeholder", true);

  if (state === "loading") {
    show("loading-card", true);
    setText("state-message", "합성 fixture를 읽고 있습니다.");
    return;
  }
  if (state === "failure") {
    show("error-card", true);
    setText("state-message", "합성 예시를 표시할 수 없습니다.");
    return;
  }
  if (state === "reset") {
    show("reset-card", true);
    setText("state-message", "데모 화면만 초기화되었습니다. 저장된 기록은 없습니다.");
    return;
  }
  if (state === "empty" || state === "unobserved") {
    show("empty-card", true);
    show("sphere-empty-message", true);
    setText("empty-title", state === "empty" ? "연결된 관측이 없습니다" : "아직 관측이 없습니다");
    setText("empty-copy", "빈 상태는 부족함이나 평가가 아닙니다.");
    setText("state-message", "표시할 개인 관측이 없습니다.");
    return;
  }

  if (!journey) {
    setState("loading");
    return;
  }
  show("inspector-placeholder", false);
  if (state === "unmapped" || journey.mapping.status === "unmapped") {
    show("unmapped-node", true);
    show("observation-details", true);
    show("inspector-placeholder", false);
  } else {
    show("concept-node", true);
    setText("concept-label", journey.mapping.conceptLabel);
    show("inspector-placeholder", !selected);
    show("observation-details", selected);
    setText("placeholder-title", "월상 항목을 선택하세요");
    setText("placeholder-copy", "구체 위의 개념을 선택하면 source와 exact evidence를 확인합니다.");
  }
  renderInspector(state === "unmapped" ? { ...journey, mapping: { status: "unmapped", conceptId: null, conceptLabel: null, alias: null, type: null, confidence: null } } : journey);
  setText("state-message", state === "unmapped" ? "관측 근거는 유지되며 ULM 개념 연결은 아직 없습니다." : message);
}

function renderInspector(data) {
  setText("registry-version", data.registryVersion);
  setText("dimension-label", data.dimension ?? "preferences");
  setText("observation-claim", data.claim);
  setText("event-time", data.eventTime?.kind === "unknown" ? "unknown" : JSON.stringify(data.eventTime ?? null));
  setText("observation-confidence", "기록되지 않음");
  setText("evidence-confidence", "1.00 · direct user-authored span");
  setText("mapping-confidence", data.mapping.confidence === null ? "산출되지 않음" : "1.00 · synthetic exact alias");
  setText("mapping-note", "근거 confidence는 표시된 source span의 직접 귀속을 뜻합니다. 매핑 confidence는 합성 registry의 문자열 일치만 나타내며, 개인에 대한 확신도가 아닙니다.");
  setText("source-fixture", data.fixtureId);
  setText("source-message", data.messageId);
  setText("source-part", data.contentPartId);
  setText("source-role", data.role);
  setText("exact-evidence", data.evidence?.exact_text ?? data.sourceText);
  setText("evidence-span", `[${data.evidence?.start_offset ?? 0}, ${data.evidence?.end_offset ?? data.codePointLength})`);
  elements["mapping-status"].classList.toggle("unmapped", data.mapping.status === "unmapped");
  setText("mapping-status", data.mapping.status === "mapped" ? "mapped" : "unmapped");
  setText("mapped-concept", data.mapping.conceptLabel ?? "연결된 개념 없음");
  setText("mapping-type", data.mapping.type ?? "—");
  setText("mapping-version", data.registryVersion);
  setText("mapping-confidence", data.mapping.confidence === null ? "산출되지 않음" : "1.00 · synthetic exact alias");
}

async function loadFixtures() {
  const generation = ++loadGeneration;
  journey = null;
  selected = false;
  setState("loading");
  try {
    const [sourceResponse, registryResponse] = await Promise.all([
      fetch(SOURCE_FIXTURE_URL),
      fetch(REGISTRY_FIXTURE_URL),
    ]);
    if (!sourceResponse.ok || !registryResponse.ok) throw new Error("Local synthetic fixture request failed.");
    const [source, registry] = await Promise.all([sourceResponse.json(), registryResponse.json()]);
    if (generation !== loadGeneration) return;
    journey = buildJourney(source, registry);
    setState("mapped", "M4 합성 수직 경로를 source evidence와 함께 표시합니다.");
  } catch (error) {
    if (generation !== loadGeneration) return;
    console.error("Unable to load the local synthetic M5 fixtures.", error);
    setState("failure");
  }
}

function journeyFromApi(payload) {
  if (!payload || !["ready", "empty"].includes(payload.status)) throw new Error("Invalid local state response.");
  if (payload.status === "empty") return null;
  const value = payload.journey;
  if (!value || !value.source || !value.pdm_observation || !value.ulm_mapping || !value.moonphase) {
    throw new Error("Incomplete persisted synthetic journey.");
  }
  const source = value.source;
  const observation = value.pdm_observation;
  const moonphase = value.moonphase;
  const evidence = moonphase.evidence;
  if (!evidence || typeof evidence.exact_text !== "string" || !Number.isInteger(evidence.start_offset) || !Number.isInteger(evidence.end_offset)) {
    throw new Error("Persisted journey has no exact evidence span.");
  }
  const mapped = value.ulm_mapping.status === "mapped";
  return {
    fixtureId: requireString(value.fixture_id, "fixture_id"),
    messageId: requireString(source.message_id, "source.message_id"),
    contentPartId: requireString(source.content_part_id, "source.content_part_id"),
    role: requireString(source.role, "source.role"), sourceText: requireString(source.text, "source.text"),
    claim: requireString(observation.claim, "pdm_observation.claim"), codePointLength: evidence.end_offset - evidence.start_offset,
    registryVersion: requireString(value.registry_version, "registry_version"), dimension: observation.dimension_id,
    eventTime: observation.event_time, evidence, mapping: mapped
      ? { status: "mapped", conceptId: value.ulm_mapping.concept_id, conceptLabel: value.ulm_mapping.concept_label ?? value.ulm_mapping.concept_id, type: value.ulm_mapping.mapping_type ?? "—", confidence: value.ulm_mapping.mapping_confidence ?? null }
      : { status: "unmapped", conceptId: null, conceptLabel: null, type: null, confidence: null },
  };
}

async function api(path, options = {}) {
  const response = await fetch(path, { ...options, headers: { "Content-Type": "application/json", ...(options.headers || {}) } });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.error || `Local API request failed (${response.status}).`);
  return body;
}

async function loadApiState() {
  const generation = ++loadGeneration;
  journey = null; selected = false; setState("loading");
  try {
    const result = journeyFromApi(await api("/api/state"));
    if (generation !== loadGeneration) return;
    apiReady = true;
    if (result) {
      journey = result;
      const state = journey.mapping.status === "mapped" ? "mapped" : "unmapped";
      setState(state, "저장된 합성 여정을 source evidence와 함께 표시합니다.");
    } else setState("empty");
  } catch (error) {
    if (generation !== loadGeneration) return;
    console.error("Unable to load local EIDOS state.", error);
    apiReady = false;
    setState("failure");
  }
}

async function initializeJourney() {
  setState("loading");
  try { await api("/api/initialize", { method: "POST", body: "{}" }); await loadApiState(); }
  catch (error) { console.error("Unable to initialize local journey.", error); setState("failure"); }
}

elements["demo-state"].addEventListener("change", (event) => {
  if (!new URLSearchParams(location.search).has("preview")) return;
  const state = event.target.value;
  if (state === "loading") {
    loadFixtures();
    return;
  }
  if (!journey && (state === "mapped" || state === "unmapped")) {
    loadFixtures();
    return;
  }
  selected = false;
  setState(state);
});

elements["reset-button"].addEventListener("click", async () => {
  show("answer-card", false);
  setText("answer-title", "");
  setText("answer-copy", "");
  show("answer-evidence", false);
  setText("answer-evidence", "");
  setText("answer-source", "");
  if (!new URLSearchParams(location.search).has("preview")) {
    setState("loading");
    try { await api("/api/reset", { method: "POST", body: "{}" }); journey = null; selected = false; setState("reset"); }
    catch (error) { console.error("Unable to reset local journey.", error); setState("failure"); }
    return;
  }
  ++loadGeneration;
  journey = null;
  selected = false;
  setState("reset");
});

elements["retry-button"].addEventListener("click", () => new URLSearchParams(location.search).has("preview") ? loadFixtures() : initializeJourney());
elements["restore-button"].addEventListener("click", () => new URLSearchParams(location.search).has("preview") ? loadFixtures() : initializeJourney());
elements["concept-node"].addEventListener("click", () => {
  selected = true;
  setState("mapped", "선택한 항목의 개인 관측과 원문 근거를 표시합니다.");
  document.getElementById("observation-claim").scrollIntoView({ behavior: "smooth", block: "center" });
  document.getElementById("observation-claim").focus?.();
});

document.getElementById("question-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!apiReady || !journey) return;
  const question = document.getElementById("question-input").value.trim();
  const button = document.getElementById("answer-button");
  const card = document.getElementById("answer-card");
  button.disabled = true; card.hidden = false; setText("answer-title", "답변을 확인하고 있습니다.");
  setText("answer-copy", ""); show("answer-evidence", false); setText("answer-evidence", ""); setText("answer-source", "");
  try {
    const result = await api("/api/answer", { method: "POST", body: JSON.stringify({ question }) });
    setText("answer-title", result.status === "answered" ? "근거에 연결된 답변" : "답변을 보류했습니다");
    setText("answer-copy", result.answer ?? result.reason ?? "일치하는 근거가 없습니다.");
    if (result.status === "answered" && result.evidence?.exact_text) {
      show("answer-evidence", true); setText("answer-evidence", `“${result.evidence.exact_text}”`);
      setText("answer-source", `Message ${result.evidence.message_id} · [${result.evidence.start_offset}, ${result.evidence.end_offset}) · time ${JSON.stringify(result.evidence.event_time ?? null)}`);
    }
  } catch (error) { setText("answer-title", "질문을 처리하지 못했습니다"); setText("answer-copy", error.message); }
  finally { button.disabled = false; }
});

if (new URLSearchParams(location.search).has("preview")) {
  elements["demo-state-control"].hidden = false;
  loadFixtures();
} else {
  elements["demo-state-control"].hidden = true;
  loadApiState();
}
