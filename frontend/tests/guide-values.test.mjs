import test from "node:test";
import assert from "node:assert/strict";
import { values, axisName, axisEnglishName } from "../src/moonphase/guide-values.js";
import { allAxisIds } from "../src/moonphase/view.js";

test("each stable analysis axis has one shared presentation definition", () => {
  assert.deepEqual(Object.keys(values).sort(), allAxisIds().sort());
  for (const [id, value] of Object.entries(values)) {
    for (const field of ["label", "english", "description", "question"]) {
      assert.ok(typeof value[field] === "string" && value[field].length > 0, id + ":" + field);
    }
    assert.equal(axisName(id), value.label);assert.equal(axisEnglishName(id),value.english);
  }
  assert.equal(axisName("relationship_style"), "관계");
  assert.equal(axisName("unknown"), "");
  assert.equal(axisName("motivation_drivers"), "열정");
  assert.equal(axisName("goals_aspirations"), "목적");
  assert.equal(axisName("decision_criteria"), "판단");
  assert.equal(axisName("emotional_responses"), "감정");
  assert.equal(axisName("thinking_style"), "사고");assert.equal(axisEnglishName("decision_criteria"),"Judgment");assert.equal(axisEnglishName("thinking_style"),"Thought");
});
