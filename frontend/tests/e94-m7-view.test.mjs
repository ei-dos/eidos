import { readStyleSource } from "../style-source.mjs";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { axisIdForSlot, orderedProfileAxisIds, updateApprovedSlotCoordinates } from "../src/moonphase/view.js";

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

test("the approved semantic catalog still validates 10,800 addresses without rendering them",()=>{
 const geometry=approvedGeometry(),known=new Map();assert.equal(updateApprovedSlotCoordinates(known,null,geometry),geometry.geometry_version);assert.equal(known.size,10800);
});

test("E94 profile navigation preserves the API snapshot order", () => {
  const apiOrder = [...axisIds].reverse();
  const profiles = apiOrder.map((axis_id) => ({ axis_id, name: axis_id, animal: axis_id, active: false }));
  assert.deepEqual(orderedProfileAxisIds(profiles), apiOrder);
});

test("personal moon does not render center-cell SVGs as fallback",()=>{
 assert.doesNotMatch(panel,/MoonParticles|activeSvgTargets|sphere-slots|buildMoonphaseMarkers/);
 assert.match(panel,/expressionDetails\.positionCount/);
});

test("E94 loads approved geometry and API profiles without activating inactive-slot evidence", () => {
  assert.match(explorer, /fetch\(["']\/v1\/moonphase\/geometry/);
  assert.match(explorer, /geometry\.slots\.length !== 10_800/);
  assert.match(explorer, /credentials:\s*["']same-origin["']/);
  assert.match(panel, /snapshot\?\.profiles/);
  assert.match(panel, /orderedProfileAxisIds\(snapshot\?\.profiles\)/);
  assert.match(panel, /updateApprovedSlotCoordinates/);
  assert.match(panel, /profile\.active_cell_count/);
  assert.match(panel, /Aggregated brightness · raw/);
  assert.doesNotMatch(panel, /role=\{active && interactive|tabIndex=\{active && interactive/);
  assert.doesNotMatch(panel, /useFallback|sphere-slots/);
  assert.match(panel, /<AxisGrid id="axis-nav" ids=\{personalGalleryOrbit.ids\} current=\{effectiveAxis\} onSelect=\{exploreAxis\}/m);
  assert.doesNotMatch(panel, /buildMoonphaseMarkers/);
});

test("current mobile gallery uses only the top navigation, without stale bottom bar spacing", () => {
  assert.match(styles, /\.gallery-frame \.sphere-section \.moonphase-sphere \{\s*width:var\(--gallery-diameter\)/);
  assert.match(styles, /\.axis-item\s*\{[^}]*min-height:/);
  assert.doesNotMatch(index, /class="mobile-nav"/);
  assert.doesNotMatch(styles, /\.mobile-nav|calc\(110px \+ env\(safe-area-inset-bottom\)\)/);
  assert.match(index, /id="navigation-root"/);
  assert.match(navigation, /id:"moonphase"[\s\S]*id: "moon", href: "#main", label: "Lumen"[\s\S]*id: "journey", href: "#journey", label: "Moonphase"[\s\S]*data-screen-link="account"/);
});
