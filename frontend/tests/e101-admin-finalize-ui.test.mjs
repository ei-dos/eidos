import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const explorer = await readFile(new URL("../src/components/evidence-explorer.jsx", import.meta.url), "utf8");
const styles = await readFile(new URL("../src/styles.css", import.meta.url), "utf8");

test("completed Admin jobs can finalize a dated local snapshot and show API outcome", () => {
  assert.match(explorer, /job\.state === "completed"/);
  assert.match(explorer, /Finalize local snapshot/);
  assert.match(explorer, /type="date"/);
  assert.match(explorer, /timezone_name/);
  assert.match(explorer, /\/finalize/);
  assert.match(explorer, /start_date: finalizeStartDate/);
  assert.match(explorer, /end_date: finalizeEndDate/);
  assert.match(explorer, /timezone_name: finalizeTimezone/);
  assert.match(explorer, /<option value="UTC">UTC<\/option>/);
  assert.match(explorer, /response\.summary\?\.active_cell_count/);
  assert.match(explorer, /response\.summary\?\.unknown_time_observation_count/);
  assert.match(explorer, /response\.summary\?\.unassigned_count/);
  assert.match(explorer, /replayed/);
  assert.doesNotMatch(explorer, /finalizeResult\.response\.stored_snapshot_id/);
});

test("finalize exposes pending, result, error, and job counts without stale Admin data after auth loss", () => {
  assert.match(explorer, /Finalizing local snapshot/);
  assert.match(explorer, /Snapshot finalization failed/);
  assert.match(explorer, /clearAdminAccess\([\s\S]{0,160}setJobs\(\[\]\)/);
  assert.match(explorer, /const \[finalizeFeedbackByJob, setFinalizeFeedbackByJob\] = useState\(\{\}\)/);
  assert.match(explorer, /const finalizeFeedback = finalizeFeedbackByJob\[job\.job_id\]/);
  assert.match(explorer, /\[job\.job_id\]: \{ kind: "pending"/);
  assert.match(explorer, /\[job\.job_id\]: \{ kind: "error"/);
  assert.match(explorer, /\[job\.job_id\]: \{\n\s+kind: "result", response: result/);
  assert.doesNotMatch(explorer, /const \[finalize(?:Message|Error|Result),/);
  assert.match(explorer, /\[401, 403, 404\]\.includes\(finalizeRequestError\.status\)/);
  assert.match(explorer, /accepted_items/);
  assert.match(explorer, /quarantined_items/);
});

test("finalizer controls remain readable and stack on narrow screens", () => {
  assert.match(styles, /\.e101-finalize-form/);
  assert.match(styles, /@media \(max-width: 680px\)[\s\S]*?\.e101-finalize-fields, \.e101-finalize-result \{ grid-template-columns: minmax\(0, 1fr\); \}/);
});
