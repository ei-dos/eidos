import test from "node:test";
import assert from "node:assert/strict";
import {
  createAutoQualityController,
  loadDisplayQuality,
  resolveRenderDpr,
  saveDisplayQuality,
} from "../src/moonphase/display-quality.js";

function memoryStorage() {
  const values = new Map();
  return {
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, String(value)),
    keys: () => [...values.keys()],
  };
}

test("display quality is account scoped, persistent, and Auto by default", () => {
  const storage = memoryStorage();
  const alice = { userId: "alice-fixture" };
  const bob = { userId: "bob-fixture" };
  assert.equal(loadDisplayQuality(alice, storage), "auto");
  assert.equal(saveDisplayQuality(alice, "high", storage), "high");
  assert.equal(loadDisplayQuality(alice, storage), "high");
  assert.equal(loadDisplayQuality(bob, storage), "auto");
  assert.equal(loadDisplayQuality(null, storage), "auto");
  assert.equal(saveDisplayQuality(null, "high", storage), "auto");
  assert.equal(storage.keys().length, 1);
  assert.equal(storage.keys()[0].includes("alice-fixture"), false, "local preference key does not expose the account ID");
});

test("High requests supported full DPR while Auto starts lower and obeys the pixel budget", () => {
  const common = { nativeDpr: 1.5, width: 800, height: 600, hasParticles: true };
  const auto = resolveRenderDpr({ ...common, quality: "auto" });
  const high = resolveRenderDpr({ ...common, quality: "high" });
  assert.ok(auto.dpr < high.dpr);
  assert.equal(high.quality, "high");
  assert.ok(high.dpr <= Math.sqrt(4_200_000 / (common.width * common.height)));
  assert.equal(resolveRenderDpr({ ...common, quality: "unknown" }).quality, "auto");
});

test("Auto governor lowers resolution after sustained slow frames and High stays fixed", () => {
  const governor = createAutoQualityController();
  let scale = 1;
  for (let i = 0; i < 8; i++) scale = governor.observeFrameInterval(34, "auto");
  assert.ok(scale < 1);
  const highScale = governor.observeFrameInterval(50, "high");
  assert.equal(highScale, 1);
  assert.equal(governor.observeFrameInterval(16, "auto"), scale);
});
