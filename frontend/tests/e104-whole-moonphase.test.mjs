import assert from "node:assert/strict";
import test from "node:test";
import { wholeMoonphaseAnchor, isWholeMoonphase } from "../src/api/client.js";

test("whole view uses a real authorized alias, even when the first alias is not choice 1", () => {
  const any = {label:"Any time", start_utc:null, end_utc:null};
  assert.deepEqual(wholeMoonphaseAnchor({selection_generation:7, conversations:[{choice:4, time_options:[any]}]}), {choice:4, selectionGeneration:7, time:any});
  assert.equal(wholeMoonphaseAnchor({selection_generation:7, conversations:[]}), null);
  assert.equal(wholeMoonphaseAnchor({selection_generation:0, conversations:[{choice:4,time_options:[any]}]}), null);
});

test("only the authenticated current aggregate version is accepted", () => {
  const v4={selection_generation:7,status:"ready",crosswalk_version:"pdm-crosswalk:approved-catalog-resemblance:v4"};
  assert.equal(isWholeMoonphase(v4,7), true);
  assert.equal(isWholeMoonphase({...v4,crosswalk_version:"pdm-crosswalk:approved-catalog-resemblance:v5"},7), true);
  assert.equal(isWholeMoonphase(v4,8), false);
  assert.equal(isWholeMoonphase({...v4,crosswalk_version:"legacy"},7), false);
});
