"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const root = path.resolve(__dirname, "../..");
const html = fs.readFileSync(path.join(root, "prototypes/v04/index.html"), "utf8");
const app = fs.readFileSync(path.join(root, "prototypes/v04/app.js"), "utf8");

class FakeElement {
  constructor(tagName = "div") {
    this.tagName = tagName;
    this.children = [];
    this.listeners = new Map();
    this.dataset = {};
    this.hidden = false;
    this.disabled = false;
    this.className = "";
    this.colSpan = 1;
    this._text = "";
    this._value = undefined;
  }

  get textContent() {
    return this._text || this.children.map((child) => child.textContent).join("");
  }

  set textContent(value) {
    this._text = String(value);
    this.children = [];
  }

  get value() {
    return this._value ?? this.children[0]?.value ?? "";
  }

  set value(value) {
    const candidate = String(value);
    this._value = this.children.some((child) => child.value === candidate) ? candidate : "";
  }

  append(child) {
    this.children.push(child);
  }

  replaceChildren(...children) {
    this.children = children;
    this._text = "";
    this._value = children[0]?.value ?? "";
  }

  addEventListener(type, callback) {
    this.listeners.set(type, callback);
  }

  async dispatch(type) {
    const callback = this.listeners.get(type);
    if (callback) await callback({ target: this });
  }
}

class FakeOption {
  constructor(text, value) {
    this.textContent = String(text);
    this.value = String(value);
  }
}

function fixtureArtifact(overrides = {}) {
  return {
    release_id: "synthetic-release-v1",
    manifest_version: 1,
    analysis_period: null,
    run_key: "run-123",
    schema_version: "v04-aggregate-v1",
    transform_version: "aggregate-v1",
    engine_version: "DuckDB 2.0.1",
    parquet_checksum: "a".repeat(64),
    row_count: 3,
    published_at: "2026-11-25T10:00:00Z",
    dimensions: ["role", "time_status", "unapproved_dimension"],
    aggregate_rows: [
      { dimension: "role", bucket: "user", record_count: 2, denominator: 3 },
      { dimension: "role", bucket: "assistant", record_count: 1, denominator: 3 },
      { dimension: "time_status", bucket: "known", record_count: 2, denominator: 3 },
    ],
    caveats: ["Synthetic fixture only; not population evidence."],
    ...overrides,
  };
}

function payload({ artifacts = [fixtureArtifact()], selected = artifacts[0] ?? null, state = "succeeded", safeErrorCode = null } = {}) {
  return {
    schema_version: 1,
    latest_attempt: {
      state,
      attempt_id: "attempt-1",
      run_key: "run-123",
      safe_error_code: safeErrorCode,
      started_at: "2026-11-25T09:59:00Z",
      finished_at: "2026-11-25T10:00:00Z",
    },
    available_artifacts: artifacts,
    selected_artifact: selected,
  };
}

async function boot(initialPayload) {
  const idDeclaration = app.match(/const ids = \[(.*?)\];/s);
  assert.ok(idDeclaration, "app.js declares its required element IDs");
  const requiredIds = [...idDeclaration[1].matchAll(/"([^"]+)"/g)].map((match) => match[1]);
  const htmlIds = new Set([...html.matchAll(/\bid="([^"]+)"/g)].map((match) => match[1]));
  assert.deepEqual(requiredIds.filter((id) => !htmlIds.has(id)), [], "the screen contains every element used by app.js");

  const elements = new Map(requiredIds.map((id) => [id, new FakeElement(id === "run-select" || id === "dimension-filter" ? "select" : "div")]));
  let fetchResult = initialPayload;
  const requests = [];
  const document = {
    getElementById: (id) => elements.get(id) ?? null,
    createElement: (tagName) => new FakeElement(tagName),
  };
  const fetch = async (url) => {
    requests.push(String(url));
    if (fetchResult instanceof Error) throw fetchResult;
    const result = fetchResult;
    return { ok: true, status: 200, json: async () => result };
  };
  vm.runInNewContext(app, { document, fetch, Option: FakeOption, URLSearchParams, Date, encodeURIComponent });
  await new Promise((resolve) => setTimeout(resolve, 0));
  return { elements, requests, setFetchResult: (value) => { fetchResult = value; } };
}

test("renders safe aggregate metadata and filters rows by an available dimension", async () => {
  const artifact = fixtureArtifact();
  const { elements } = await boot(payload({ artifacts: [artifact] }));

  assert.equal(elements.get("attempt-id").textContent, "attempt-1");
  assert.equal(elements.get("attempt-run-key").textContent, "run-123");
  assert.equal(elements.get("release-id").textContent, "synthetic-release-v1");
  assert.equal(elements.get("manifest-version").textContent, "1");
  assert.match(elements.get("analysis-period").textContent, /no period dimension/);
  assert.equal(elements.get("run-key").textContent, "run-123");
  assert.equal(elements.get("schema-version").textContent, "v04-aggregate-v1");
  assert.equal(elements.get("transform-version").textContent, "aggregate-v1");
  assert.equal(elements.get("engine-version").textContent, "DuckDB 2.0.1");
  assert.equal(elements.get("checksum").textContent, "a".repeat(64));
  assert.equal(elements.get("row-count").textContent, "3");
  assert.equal(elements.get("published-at").textContent, "2026-11-25T10:00:00.000Z");
  assert.match(elements.get("caveats").textContent, /not population evidence/);

  const filter = elements.get("dimension-filter");
  assert.deepEqual(filter.children.map((option) => option.value), ["", "role", "time_status"]);
  assert.equal(elements.get("unavailable").textContent, "Unavailable: locale");
  assert.equal(elements.get("aggregate-rows").children.length, 3);

  filter.value = "role";
  await filter.dispatch("change");
  const rows = elements.get("aggregate-rows").children;
  assert.equal(rows.length, 2);
  assert.deepEqual(rows.map((row) => row.children[0].textContent), ["role", "role"]);
  assert.deepEqual(rows.map((row) => row.children[3].textContent), ["3", "3"]);
});

test("renders empty, stale, and safe error states", async () => {
  const empty = await boot(payload({ artifacts: [], selected: null, state: "not_run" }));
  assert.equal(empty.elements.get("artifact-empty").hidden, false);
  assert.equal(empty.elements.get("artifact-content").hidden, true);
  assert.equal(empty.elements.get("dimension-filter").disabled, true);

  const stale = await boot(payload({ artifacts: [fixtureArtifact()] }));
  stale.setFetchResult(payload({ artifacts: [fixtureArtifact()], selected: null }));
  await stale.elements.get("refresh").dispatch("click");
  assert.equal(stale.elements.get("notice").className, "notice stale");
  assert.match(stale.elements.get("notice").textContent, /no validated artifact/i);

  const failed = await boot(payload({ state: "failed", safeErrorCode: "PARQUET_WRITE_FAILED" }));
  assert.equal(failed.elements.get("attempt-state").textContent, "failed");
  assert.equal(failed.elements.get("attempt-error").hidden, false);
  assert.match(failed.elements.get("attempt-error").textContent, /PARQUET_WRITE_FAILED/);
  assert.equal(failed.elements.get("notice").className, "notice stale");
  assert.equal(failed.elements.get("artifact-content").hidden, false);

  stale.setFetchResult(new Error("network unavailable"));
  await stale.elements.get("refresh").dispatch("click");
  assert.equal(stale.elements.get("notice").className, "notice error");
  assert.match(stale.elements.get("notice").textContent, /network unavailable/);
});
