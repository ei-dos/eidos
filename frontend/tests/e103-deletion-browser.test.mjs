import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { spawn } from "node:child_process";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";

// Run only after npm ci with EIDOS_E103_BROWSER_PROOF=1. The journey seeds and
// cleans one tenant in the fixed disposable E103 PostgreSQL database.
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const enabled = process.env.EIDOS_E103_BROWSER_PROOF === "1";

function localDatabaseUrl() {
  let configPath = null;
  for (let directory = root; ; directory = path.dirname(directory)) {
    const candidate = path.join(directory, ".runtime/eidos-103-synthetic-pg/.env");
    try {
      readFileSync(candidate, "utf8");
      configPath = candidate;
      break;
    } catch {
      if (path.dirname(directory) === directory) break;
    }
  }
  assert.ok(configPath, "E103 disposable PostgreSQL config must exist in a workspace ancestor");
  const raw = readFileSync(configPath, "utf8");
  const values = Object.fromEntries(raw.split(/\r?\n/).filter((line) => line.includes("=") && !line.trimStart().startsWith("#"))
    .map((line) => line.split(/=(.*)/s).slice(0, 2)));
  const url = new URL(values.EIDOS_DATABASE_URL || "");
  assert.equal(values.EIDOS_DB_NAME, "eidos_m7_e103_test", "browser proof must use the E103 disposable DB");
  assert.equal(values.EIDOS_DB_USER, "eidos_m7_e103_app", "browser proof must use the non-superuser app role");
  assert.equal(values.EIDOS_DB_PORT, "55442", "browser proof must use the fixed E103 loopback port");
  assert.equal(url.protocol, "postgresql:");
  assert.equal(url.hostname, "127.0.0.1");
  assert.equal(url.port, "55442");
  assert.equal(url.pathname, "/eidos_m7_e103_test");
  assert.equal(decodeURIComponent(url.username), "eidos_m7_e103_app");
  return values.EIDOS_DATABASE_URL.replace(/^postgresql:\/\//, "postgresql+psycopg://");
}

function run(command, args, options = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, { ...options, stdio: ["ignore", "pipe", "pipe"] });
    let stdout = "";
    let stderr = "";
    child.stdout.setEncoding("utf8").on("data", (chunk) => { stdout += chunk; });
    child.stderr.setEncoding("utf8").on("data", (chunk) => { stderr += chunk; });
    child.once("error", reject);
    child.once("close", (code) => code === 0
      ? resolve(stdout)
      : reject(new Error(`${command} failed (${code}): ${stderr.slice(-1600)}`)));
  });
}

async function unusedPort() {
  const server = net.createServer();
  await new Promise((resolve, reject) => server.once("error", reject).listen(0, "127.0.0.1", resolve));
  const { port } = server.address();
  await new Promise((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
  return port;
}

async function waitFor(check, message, timeoutMs = 20_000) {
  const deadline = Date.now() + timeoutMs;
  let lastError;
  while (Date.now() < deadline) {
    try {
      const value = await check();
      if (value) return value;
    } catch (error) {
      lastError = error;
    }
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error(`${message}${lastError ? `: ${lastError.message}` : ""}`);
}

function cdpClient(webSocketUrl) {
  const socket = new WebSocket(webSocketUrl);
  const pending = new Map();
  let sequence = 0;
  const opened = new Promise((resolve, reject) => {
    socket.addEventListener("open", resolve, { once: true });
    socket.addEventListener("error", reject, { once: true });
  });
  socket.addEventListener("message", (event) => {
    const data = JSON.parse(event.data);
    if (!data.id) return;
    const request = pending.get(data.id);
    if (!request) return;
    pending.delete(data.id);
    if (data.error) request.reject(new Error(data.error.message));
    else request.resolve(data.result || {});
  });
  return {
    async send(method, params = {}) {
      await opened;
      const id = ++sequence;
      const result = new Promise((resolve, reject) => pending.set(id, { resolve, reject }));
      socket.send(JSON.stringify({ id, method, params }));
      return result;
    },
    async evaluate(expression) {
      const result = await this.send("Runtime.evaluate", {
        expression, awaitPromise: true, returnByValue: true, userGesture: true,
      });
      if (result.exceptionDetails) throw new Error("Browser evaluation failed");
      return result.result?.value;
    },
    async close() {
      if (socket.readyState === WebSocket.OPEN) socket.close();
    },
  };
}

const seedPython = String.raw`
import hashlib, json, os
from pathlib import Path
from sqlalchemy import create_engine, text
from eidos.ingestion.native import parse_native_exports
from eidos.storage import NativeRequestItem, PostgresRepository
from eidos.storage.external_deletion_ledger import ExternalDeletionLedger
from eidos.storage.pilot_identity import APPROVED_PILOT_PROFILE_ID, _password_hash

engine = create_engine(os.environ["EIDOS_DATABASE_URL"], pool_pre_ping=True)
tenant = os.environ["EIDOS_E103_TENANT"]
user = os.environ["EIDOS_E103_USER"]
password = os.environ["EIDOS_E103_PASSWORD"]
request_id = os.environ["EIDOS_E103_REQUEST"]
external_ledger = Path(os.environ["EIDOS_DELETION_LEDGER_PATH"])
ExternalDeletionLedger(external_ledger).initialize()

try:
    root = Path.cwd()
    fixtures = root / "tests/ingestion/fixtures/native_chatgpt"
    raw_a = json.loads((fixtures / "export-a/conversations.json").read_bytes())[0]
    raw_b = json.loads((fixtures / "export-b/conversations.json").read_bytes())[0]
    payload_a = json.dumps([raw_a, raw_b], ensure_ascii=False, separators=(",", ":")).encode()
    payload_b = json.dumps([raw_b], ensure_ascii=False, separators=(",", ":")).encode()
    batch = parse_native_exports(
        [("synthetic-a.json", payload_a), ("synthetic-b.json", payload_b)],
        export_namespace="eidos-103-browser-proof",
        import_intent="disposable-synthetic-a-b-browser-journey",
    )
    items = []
    for order, outcome in enumerate(batch.outcomes):
        conversation = outcome.conversation
        assert conversation is not None
        provenance = conversation.provenance
        items.append(NativeRequestItem(
            item_order=order, disposition=outcome.status, source_id=outcome.source_id,
            source_revision=outcome.source_revision, source_sha256=outcome.source_sha256_utf8,
            source_locator=outcome.source_locator, import_intent=provenance.import_intent,
            parser_version=provenance.parser_version, contract_version=provenance.contract_version,
            conversation=conversation,
        ))

    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        connection.execute(text(
            "INSERT INTO eidos_pilot_users (tenant_id,user_id,profile_id,role,password_hash) "
            "VALUES (:tenant,:user,:profile,'user',:password_hash)"
        ), {"tenant": tenant, "user": user, "profile": APPROVED_PILOT_PROFILE_ID,
            "password_hash": _password_hash(password)})
        connection.execute(text(
            "INSERT INTO eidos_pilot_login_index (user_id,tenant_id,profile_id) "
            "VALUES (:user,:tenant,:profile)"
        ), {"tenant": tenant, "user": user, "profile": APPROVED_PILOT_PROFILE_ID})

    repository = PostgresRepository(engine)
    repository.prepare_native_request(tenant, request_id, tuple(items))
    result = repository.process_native_request(tenant, request_id, tuple(items))
    assert result.status == "completed", "synthetic A/B import must complete"
    repository.set_active_import_selection(
        tenant, [(request_id, item.item_order) for item in items],
    )
finally:
    engine.dispose()
`;

const cleanupPython = String.raw`
import os
from sqlalchemy import create_engine, text
engine = create_engine(os.environ["EIDOS_DATABASE_URL"], pool_pre_ping=True)
tenant = os.environ["EIDOS_E103_TENANT"]
try:
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('eidos.tenant_id',:tenant,true)"), {"tenant": tenant})
        for table in (
            "eidos_active_import_selection_refs", "eidos_active_import_selections",
            "eidos_import_jobs", "eidos_import_outbox", "eidos_import_request_items",
            "eidos_import_requests", "eidos_parser_quarantine_records", "eidos_imports",
            "eidos_source_identity_fences", "eidos_deletion_ledger", "eidos_pilot_sessions",
            "eidos_pilot_login_index", "eidos_pilot_users",
        ):
            connection.execute(text(f"DELETE FROM {table} WHERE tenant_id=:tenant"), {"tenant": tenant})
        for table in (
            "eidos_active_import_selection_refs", "eidos_active_import_selections",
            "eidos_import_jobs", "eidos_import_outbox", "eidos_import_request_items",
            "eidos_import_requests", "eidos_parser_quarantine_records", "eidos_imports",
            "eidos_source_identity_fences", "eidos_deletion_ledger", "eidos_pilot_sessions",
            "eidos_pilot_login_index", "eidos_pilot_users",
        ):
            remaining = connection.execute(
                text(f"SELECT count(*) FROM {table} WHERE tenant_id=:tenant"), {"tenant": tenant},
            ).scalar_one()
            assert remaining == 0, f"synthetic cleanup left rows in {table}"
finally:
    engine.dispose()
`;

test("opt-in local browser: issued user previews A+B, confirms A, and reads back B", {
  skip: !enabled,
}, async () => {
  const databaseUrl = localDatabaseUrl();
  const tempDir = await mkdtemp(path.join(os.tmpdir(), "eidos-e103-browser-"));
  const suffix = crypto.randomUUID().replaceAll("-", "");
  const tenant = `eidos-v08-user-e103-browser-${suffix}`;
  const user = `e103-browser-${suffix}`;
  const password = `synthetic-browser-${crypto.randomUUID()}-only`;
  const requestId = `e103-browser-${suffix}`;
  const token = crypto.randomUUID() + crypto.randomUUID();
  const apiPort = await unusedPort();
  const cdpPort = await unusedPort();
  const baseUrl = `http://127.0.0.1:${apiPort}`;
  const ledgerPath = path.join(tempDir, "deletion-ledger.json");
  const browserDir = path.join(tempDir, "browser-profile");
  const childEnv = { ...process.env };
  for (const key of [
    "EIDOS_API_DEMO_SESSION_TOKEN", "EIDOS_API_DEMO_TENANT", "EIDOS_ANALYTICS_TOKENS_JSON",
    "EIDOS_QWEN_SNAPSHOT", "EIDOS_SYNTHETIC_RIGHTS_MANIFEST", "EIDOS_OWNER_LOCAL_RIGHTS_PATH",
    "EIDOS_OWNER_LOCAL_RIGHTS_SHA256", "EIDOS_OWNER_PILOT_TENANT_ID",
  ]) delete childEnv[key];
  Object.assign(childEnv, {
    EIDOS_DATABASE_URL: databaseUrl,
    EIDOS_API_PRINCIPALS_JSON: JSON.stringify({ [token]: tenant }),
    EIDOS_SEARCH_METRICS_ENABLED: "false",
    EIDOS_DELETION_LEDGER_PATH: ledgerPath,
    EIDOS_E103_TENANT: tenant,
    EIDOS_E103_USER: user,
    EIDOS_E103_PASSWORD: password,
    EIDOS_E103_REQUEST: requestId,
    PYTHONPATH: [path.join(root, "src"), process.env.PYTHONPATH].filter(Boolean).join(path.delimiter),
  });
  const python = process.env.EIDOS_PYTHON_BIN || "python3";
  let api;
  let chrome;
  let browser;
  try {
    await run("npm", ["run", "build"], { cwd: path.join(root, "frontend"), env: childEnv });
    await run(python, ["-c", seedPython], { cwd: root, env: childEnv });
    api = spawn(python, [
      "-m", "uvicorn", "eidos.api.app:app", "--host", "127.0.0.1",
      "--port", String(apiPort), "--no-access-log",
    ], { cwd: root, env: childEnv, stdio: "ignore" });
    const ready = await waitFor(async () => {
      if (api.exitCode != null) throw new Error(`local API exited with ${api.exitCode}`);
      const response = await fetch(`${baseUrl}/ui/`);
      return response.ok;
    }, "local API did not become ready");
    assert.equal(ready, true);

    const chromePath = process.env.EIDOS_CHROME_BIN || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
    chrome = spawn(chromePath, [
      "--headless=new", "--no-sandbox", "--disable-gpu", "--no-first-run",
      "--no-default-browser-check", "--disable-background-networking", "--disable-component-update",
      "--remote-debugging-address=127.0.0.1", `--remote-debugging-port=${cdpPort}`,
      `--user-data-dir=${browserDir}`, "about:blank",
    ], { stdio: "ignore" });
    const targets = await waitFor(async () => {
      if (chrome.exitCode != null) throw new Error(`headless Chrome exited with ${chrome.exitCode}`);
      const response = await fetch(`http://127.0.0.1:${cdpPort}/json/list`);
      if (!response.ok) return false;
      const pages = (await response.json()).filter((item) => item.type === "page" && item.webSocketDebuggerUrl);
      return pages.length ? pages : false;
    }, "headless Chrome DevTools did not become ready");
    browser = cdpClient(targets[0].webSocketDebuggerUrl);
    await browser.send("Page.enable");
    await browser.send("Runtime.enable");
    await browser.send("Page.navigate", { url: `${baseUrl}/ui/` });
    await waitFor(() => browser.evaluate("document.readyState === 'complete'"), "UI did not load");

    const setInput = async (selector, value) => browser.evaluate(`(() => {
      const input = document.querySelector(${JSON.stringify(selector)});
      if (!input) return false;
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
      setter.call(input, ${JSON.stringify(value)});
      input.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: ${JSON.stringify(value)} }));
      return true;
    })()`);
    assert.equal(await setInput("#e98-user-id", user), true, "pilot user input must be present");
    assert.equal(await setInput("#e98-password", password), true, "pilot password input must be present");
    await waitFor(async () => browser.evaluate("!document.querySelector('.e98-login button[type=submit]')?.disabled"), "sign-in did not become available");
    await browser.evaluate("document.querySelector('.e98-login button[type=submit]').click()");
    await waitFor(async () => browser.evaluate(
      "document.querySelector('.e103-deletion-panel')?.innerText.includes('synthetic-a.json') && document.querySelector('.e103-deletion-panel')?.innerText.includes('synthetic-b.json')",
    ), "authenticated A/B file list did not render");

    const ids = await browser.evaluate(`(async () => {
      const response = await fetch('/v1/pilot/deletion/files', { credentials: 'same-origin', cache: 'no-store' });
      const result = await response.json();
      const a = result.files.find((file) => file.display_name === 'synthetic-a.json');
      const b = result.files.find((file) => file.display_name === 'synthetic-b.json');
      return { status: response.status, a: a?.file_id, b: b?.file_id };
    })()`);
    assert.equal(ids.status, 200);
    assert.ok(ids.a && ids.b && ids.a !== ids.b, "both isolated synthetic files must be present");
    await browser.evaluate(`(() => {
      const row = [...document.querySelectorAll('.e103-file-row')].find((item) => item.innerText.includes('synthetic-a.json'));
      row?.querySelector('button')?.click();
    })()`);
    const impact = await waitFor(async () => browser.evaluate(`(() => {
      const panel = document.querySelector('.e103-impact');
      return panel ? panel.innerText : false;
    })()`), "file A impact preview did not render");
    assert.match(impact, /File deletion impact.*synthetic-a\.json/);
    assert.match(impact, /Request items\s+2/);
    assert.doesNotMatch(impact, /[a-f0-9]{64}/i, "confirmation generation must not be exposed");
    await browser.evaluate("document.querySelector('.e103-confirm-choice input')?.click()");
    await waitFor(async () => browser.evaluate("!document.querySelector('.e103-confirm-button')?.disabled"), "explicit confirmation must enable");
    await browser.evaluate("document.querySelector('.e103-confirm-button')?.click()");
    await waitFor(async () => browser.evaluate(`(() => {
      const panel = document.querySelector('.e103-deletion-panel');
      const rows = [...document.querySelectorAll('.e103-file-row')].map((row) => row.innerText);
      return panel && !document.querySelector('.e103-impact') && rows.length === 1
        && rows[0].includes('synthetic-b.json') && !rows[0].includes('synthetic-a.json')
        && document.body.innerText.includes('Signed in');
    })()`), "confirmed deletion did not refresh the signed-in file list to B only");

    const readback = await browser.evaluate(`(async () => {
      const list = await fetch('/v1/pilot/deletion/files', { credentials: 'same-origin', cache: 'no-store' });
      const files = await list.json();
      const staleA = await fetch('/v1/pilot/deletion/files/${ids.a}/preview', { method: 'POST', credentials: 'same-origin', cache: 'no-store' });
      const retainedB = await fetch('/v1/pilot/deletion/files/${ids.b}/preview', { method: 'POST', credentials: 'same-origin', cache: 'no-store' });
      return { listStatus: list.status, names: files.files.map((file) => file.display_name), staleA: staleA.status, retainedB: retainedB.status };
    })()`);
    assert.deepEqual(readback, {
      listStatus: 200, names: ["synthetic-b.json"], staleA: 404, retainedB: 200,
    });
  } finally {
    await browser?.close().catch(() => {});
    for (const child of [chrome, api]) {
      if (!child || child.exitCode != null) continue;
      child.kill("SIGTERM");
      await Promise.race([
        new Promise((resolve) => child.once("exit", resolve)),
        new Promise((resolve) => setTimeout(resolve, 3000)),
      ]);
      if (child.exitCode == null) child.kill("SIGKILL");
    }
    try {
      await run(python, ["-c", cleanupPython], { cwd: root, env: childEnv });
    } finally {
      await rm(tempDir, { recursive: true, force: true });
    }
  }
});
