import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const explorer = await readFile(new URL("../src/components/evidence-explorer.jsx", import.meta.url), "utf8");
const styles = await readFile(new URL("../src/styles.css", import.meta.url), "utf8");
const importProgress = await readFile(new URL("../src/components/pilot-import-progress.jsx", import.meta.url), "utf8");
let deletionPanel;
try {
  deletionPanel = await readFile(new URL("../src/components/pilot-deletion-panel.jsx", import.meta.url), "utf8");
} catch {
  deletionPanel = "";
}

test("issued users can preview file and all-data impact before explicit confirmation", () => {
  assert.match(explorer, /<PilotDeletionPanel/);
  assert.match(deletionPanel, /\/v1\/pilot\/deletion\/files/);
  assert.match(deletionPanel, /\/preview/);
  assert.match(deletionPanel, /all-data\/preview/);
  assert.match(deletionPanel, /confirmation_generation/);
  assert.match(deletionPanel, /all-data\/confirm/);
  assert.match(deletionPanel, /\/confirm/);
  for (const field of ["file_count", "request_count", "request_item_count", "import_count", "retained_import_count", "quarantine_count", "active_item_count", "job_count", "pending_outbox_count"]) {
    assert.ok(deletionPanel.includes(field), `missing preview impact field ${field}`);
  }
  assert.match(deletionPanel, /I understand/);
  assert.match(deletionPanel, /credentials: "same-origin"/);
});

test("stale or denied preview clears confirmation and refreshes remaining pilot records after deletion", () => {
  assert.match(deletionPanel, /previewError\.status === 409/);
  assert.match(deletionPanel, /onDeletionComplete/);
  assert.match(deletionPanel, /await onDeletionComplete\(\);\s*await loadFiles\(\);/);
  assert.match(deletionPanel, /quiet = false/);
  assert.match(deletionPanel, /confirmDeletion/);
  assert.match(explorer, /async function refreshAfterDeletion/);
  assert.match(explorer, /loadIdentityOptions\(identityGeneration\.current, "pilot"\)/);
  assert.match(explorer, /clearSelection\(/);
  assert.match(styles, /\.e103-deletion-panel/);
  assert.match(styles, /@media \(max-width: 680px\)[\s\S]*?\.e103-impact-grid/);
});

test("confirmed deletion immediately remounts partial progress and a stale file 404 refreshes files without logging out", () => {
  assert.match(explorer, /setPilotDataGeneration\(\(current\) => current \+ 1\)/);
  assert.match(explorer, /<PilotImportProgress key=\{pilotDataGeneration\} \/>/);
  assert.match(importProgress, /setPreview\(committedPreview\?\.status === "partial" \? committedPreview : null\)/);
  assert.match(deletionPanel, /previewError\.status === 404 && scope === "file"[\s\S]*?await loadFiles\(\{ quiet: true \}\)/);
  assert.match(deletionPanel, /confirmError\.status === 404 && scope === "file"[\s\S]*?await loadFiles\(\{ quiet: true \}\)/);
  assert.match(deletionPanel, /\[401, 403\]\.includes\(previewError\.status\)/);
  assert.match(deletionPanel, /\[401, 403\]\.includes\(confirmError\.status\)/);
});
