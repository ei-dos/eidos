import test from "node:test";
import assert from "node:assert/strict";
import { values, axisName } from "../src/moonphase/guide-values.js";
import { allAxisIds } from "../src/moonphase/view.js";

test("each stable analysis axis has one shared presentation definition", () => {
  assert.deepEqual(Object.keys(values).sort(), allAxisIds().sort());
  for (const [id, value] of Object.entries(values)) {
    for (const field of ["label", "animal", "description", "question"]) {
      assert.ok(typeof value[field] === "string" && value[field].length > 0, id + ":" + field);
    }
    assert.equal(axisName(id), value.animal + " · " + value.label);
  }
  assert.equal(axisName("relationship_style"), "늑대 · 관계");
  assert.equal(axisName("unknown"), "");
  assert.equal(axisName("motivation_drivers"), "말 · 열정");
  assert.equal(axisName("goals_aspirations"), "바다거북 · 목적");
  assert.equal(axisName("decision_criteria"), "코끼리 · 판단");
  assert.equal(axisName("emotional_responses"), "사슴 · 감정");
  assert.equal(axisName("thinking_style"), "올빼미 · 사고");
});
