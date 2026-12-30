import { readStyleSource } from "../style-source.mjs";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { axisIdForSlot, buildMoonphaseMarkers, orderedProfileAxisIds, partitionMoonphaseMarkers, updateApprovedSlotCoordinates } from "../src/moonphase/view.js";

const axisIds = [
  "interest_topics", "inquiry_depth", "preferences", "aesthetics_expression", "core_values", "decision_criteria",
  "goals_aspirations", "motivation_drivers", "thinking_style", "emotional_responses", "behavior_patterns", "relationship_style",
];
const panel = await readFile(new URL("../src/moonphase/panel.jsx", import.meta.url), "utf8");
const explorer = await readFile(new URL("../src/components/evidence-explorer.jsx", import.meta.url), "utf8");
const styles = await readStyleSource();
const index = await readFile(new URL("../src/index.html", import.meta.url), "utf8");
const navigation = await readFile(new URL("../src/components/gallery-navigation.jsx", import.meta.url), "utf8");

function approvedGeometry() {
  const slots = [];
  for (const axis_id of axisIds) {
    for (let region_number = 1; region_number <= 9; region_number += 1) {
      for (let slot_number = 1; slot_number <= 100; slot_number += 1) {
        const raw = [((slots.length % 11) / 5) - 1, ((slots.length % 13) / 6) - 1, ((slots.length % 17) / 8) - 1];
        const norm = Math.hypot(...raw);
        slots.push({
          axis_id, region_number, slot_number,
          slot_id: `pdm:v0.7-m4/${axis_id}/r${String(region_number).padStart(2, "0")}/m${String(slot_number).padStart(3, "0")}`,
        coordinates: norm ? raw.map(value => value / norm) : [0, 0, 1],
        });
      }
    }
  }
  return { status: "approved", map_version: "approved-map", geometry_version: "approved-geometry", slots };
}

test("E94 renders all 10,800 fixed positions with dim inactive and API-derived active brightness", () => {
  const geometry = approvedGeometry();
  const knownSlots = new Map();
  updateApprovedSlotCoordinates(knownSlots, null, geometry);
  assert.equal(knownSlots.size, 10_800);

  const activeId = geometry.slots[0].slot_id;
  const emptyPeriod = buildMoonphaseMarkers(knownSlots, []);
  assert.equal(emptyPeriod.markers.length, 10_800);
  assert.ok(emptyPeriod.markers.every((marker) => marker.brightness === null && marker.opacity === 0.18 && marker.radius === 2.5));

  const { markers } = buildMoonphaseMarkers(knownSlots, [{
    slot_id: activeId, coordinates: [0, 0, 1], display_brightness: 67, brightness: 0.674, observation_count: 2,
  }]);
  assert.equal(markers.length, 10_800);
  const active = markers.find((marker) => marker.slotId === activeId);
  const inactive = markers.find((marker) => marker.slotId !== activeId);
  assert.deepEqual({ brightness: active.brightness, opacity: active.opacity, radius: active.radius }, { brightness: 67, opacity: 0.67, radius: 2.5 });
  assert.deepEqual({ brightness: inactive.brightness, opacity: inactive.opacity, radius: inactive.radius }, { brightness: null, opacity: 0.18, radius: 2.5 });
});

test("E94 profile navigation preserves the API snapshot order", () => {
  const apiOrder = [...axisIds].reverse();
  const profiles = apiOrder.map((axis_id) => ({ axis_id, name: axis_id, animal: axis_id, active: false }));
  assert.deepEqual(orderedProfileAxisIds(profiles), apiOrder);
});

test("E94 axis focus emphasizes one axis without removing any of the 10,800 positions", () => {
  const geometry = approvedGeometry();
  const knownSlots = new Map();
  updateApprovedSlotCoordinates(knownSlots, null, geometry);
  const selectedCell = geometry.slots.find((slot) => slot.axis_id === "preferences");
  const otherCell = geometry.slots.find((slot) => slot.axis_id === "goals_aspirations");
  const activeCells = [selectedCell, otherCell].map((slot) => ({
    slot_id: slot.slot_id, coordinates: slot.coordinates, display_brightness: 67, brightness: 0.674, observation_count: 1,
  }));

  const focused = buildMoonphaseMarkers(knownSlots, activeCells, "preferences");
  assert.equal(focused.markers.length, 10_800);
  const selected = focused.markers.find((marker) => marker.slotId === selectedCell.slot_id);
  const other = focused.markers.find((marker) => marker.slotId === otherCell.slot_id);
  assert.equal(selected.brightness, 67);
  assert.equal(other.brightness, 67);
  assert.equal(selected.emphasized, true);
  assert.equal(other.emphasized, false);
  assert.ok(other.opacity < selected.opacity, "the selected axis is visually emphasized and other axes remain dim");
  const differentBrightness = buildMoonphaseMarkers(knownSlots, activeCells.map((cell) => ({ ...cell, display_brightness: 20 })), "preferences");
  const stableSelected = differentBrightness.markers.find((marker) => marker.slotId === selectedCell.slot_id);
  const stableOther = differentBrightness.markers.find((marker) => marker.slotId === otherCell.slot_id);
  assert.deepEqual([selected.cx, selected.cy, selected.radius], [stableSelected.cx, stableSelected.cy, stableSelected.radius]);
  assert.deepEqual([other.cx, other.cy, other.radius], [stableOther.cx, stableOther.cy, stableOther.radius]);

  const overview = buildMoonphaseMarkers(knownSlots, activeCells, null);
  assert.deepEqual(focused.markers.map(({cx,cy,radius}) => [cx,cy,radius]), overview.markers.map(({cx,cy,radius}) => [cx,cy,radius]), "axis emphasis preserves whole-moon positions");
  assert.equal(overview.markers.find(marker => marker.slotId === otherCell.slot_id).opacity, .67);
  assert.match(panel, /모든 월상 빛/);
  assert.match(panel, /onClick=\{selectAll\}/);
  assert.match(panel, /aria-pressed=\{allLightsOn\}/);
  assert.ok(focused.markers.every((marker) => marker.cx >= 16 && marker.cx <= 264 && marker.cy >= 16 && marker.cy <= 264), "all fixed positions stay in view");
});

test("E94 retains inactive coordinates without decorative dots and exposes only active SVG targets", () => {
  const geometry = approvedGeometry();
  const knownSlots = new Map();
  updateApprovedSlotCoordinates(knownSlots, null, geometry);
  const activeId = geometry.slots[0].slot_id;
  const markers = buildMoonphaseMarkers(knownSlots, [{
    slot_id: activeId, coordinates: geometry.slots[0].coordinates, display_brightness: 67, brightness: 0.674, observation_count: 1,
  }]).markers;
  const { inactiveCanvasPoints, activeSvgTargets } = partitionMoonphaseMarkers(markers);
  assert.equal(inactiveCanvasPoints.length, 10_799);
  assert.equal(activeSvgTargets.length, 1);
  assert.equal(activeSvgTargets[0].slotId, activeId);
  assert.doesNotMatch(panel, /<foreignObject|moonDust|moon-dust/);
  assert.match(panel, /activeSvgTargets\.map/);
  assert.doesNotMatch(panel, /inactiveCanvasPoints\.map/);
});

test("E94 loads approved geometry and API profiles without activating inactive-slot evidence", () => {
  assert.match(explorer, /fetch\(["']\/v1\/moonphase\/geometry/);
  assert.match(explorer, /geometry\.slots\.length !== 10_800/);
  assert.match(explorer, /credentials:\s*["']same-origin["']/);
  assert.match(panel, /snapshot\?\.profiles/);
  assert.match(panel, /orderedProfileAxisIds\(snapshot\?\.profiles\)/);
  assert.match(panel, /geometryMatches \? buildMoonphaseMarkers\(knownSlots, \[\], displayAxes\)\.markers/);
  assert.match(panel, /profile\.active_cell_count/);
  assert.match(panel, /Aggregated brightness · raw/);
  assert.doesNotMatch(panel, /role=\{active && interactive|tabIndex=\{active && interactive/);
  assert.match(panel, /useFallback && <g id="sphere-slots">/);
  assert.match(panel, /<AxisGrid id="axis-nav" ids=\{profileAxisIds\} current=\{effectiveAxis\} onSelect=\{exploreAxis\}/m);
  assert.match(panel, /buildMoonphaseMarkers\(knownSlots, observed, displayAxes\)/);
});

test("current mobile gallery uses only the top navigation, without stale bottom bar spacing", () => {
  assert.match(styles, /\.results-panel > \.sphere-section \.moonphase-sphere \{ width: min\(100%, 280px\); \}/);
  assert.match(styles, /\.reflection-axis-grid > button[^{]*\{[^}]*min-height:/);
  assert.doesNotMatch(index, /class="mobile-nav"/);
  assert.doesNotMatch(styles, /\.mobile-nav|calc\(110px \+ env\(safe-area-inset-bottom\)\)/);
  assert.match(index, /id="navigation-root"/);
  assert.match(navigation, /id: "moonphase"[\s\S]*id: "moon"[\s\S]*data-screen-link="account"/);
});
