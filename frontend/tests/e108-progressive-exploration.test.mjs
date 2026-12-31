import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { allAxisIds, axisWindow, revealExploredAxis } from "../src/moonphase/view.js";
import { journeyZoomAllowed } from "../src/moonphase/axis-wheel-gesture.js";

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
const controls = read("../src/moonphase/journey-guide.jsx");
const scene = read("../src/moonphase/personal-moon-scene.jsx");
const panel = read("../src/moonphase/panel.jsx");
const surface = read("../src/moonphase/guide-moon-surface.jsx");
const axisGrid = read("../src/moonphase/axis-grid.jsx");
const axisStyles = read("../src/styles/axis-surface.css");

test("Journey Near and Full reuse one renderer and share the same camera", () => {
  assert.match(controls, /onToggleZoom/);
  assert.match(controls, /zoom\s*>\s*1/);
  assert.equal((scene.match(/<LunarPointCanvas\b/g) || []).length, 1);
  assert.match(scene, /<GuideMoonSurface[^>]*zoom=\{zoom\}/);
  assert.match(scene, /<LunarPointCanvas[^>]*zoom=\{zoom\}/);
  assert.match(surface, /uniform float u_zoom/);
  assert.match(panel, /--moon-camera-zoom":zoom/);
  assert.match(read("../src/styles/gallery-views.css"), /transform:scale\(var\(--moon-camera-zoom,1\)\)/);
  assert.match(panel, /onToggleZoom=/);
  assert.match(scene, /zoom\s*>\s*1/);
});

test("hidden-axis preview replaces the prior focus instead of toggling stored lighting", () => {
  assert.deepEqual(revealExploredAxis(["preferences"], "goals_aspirations"), ["goals_aspirations"]);
  assert.match(panel, /setSelectedAxes\(current\s*=>\s*revealExploredAxis\(current,axisId\)\)/);
  assert.match(panel, /setFocusRequest\(\{axisId\}\)/);
  assert.doesNotMatch(panel, /toggleAxisSelection/);
});

test("axis preview keeps six desktop items, all twelve reachable, and the compact 3x2 atlas", () => {
  const ids=allAxisIds();
  assert.equal(axisWindow(ids,ids[0],2).length,6);
  assert.equal(new Set(ids.flatMap(id=>axisWindow(ids,id,2))).size,12);
  assert.match(axisGrid, /compact \? pairedAxisWindow\(ids,current\) : axisWindow\(ids,current,2\)/);
  assert.match(axisStyles, /height:calc\(var\(--axis-cell\)\*6\);max-height:none/);
  assert.match(axisStyles, /grid-template-columns:repeat\(3,minmax\(0,1fr\)\)/);
  assert.match(axisStyles, /grid-template-rows:repeat\(2,var\(--axis-cell\)\)/);
  assert.doesNotMatch(axisStyles, /grid-template-columns:repeat\(4,minmax\(0,1fr\)\)/);
});

test("Journey wheel and pinch work without mandatory replay and reset on context changes", () => {
  assert.equal(journeyZoomAllowed({screen:"journey",signedIn:true,phase:"done"}), true);
  assert.equal(journeyZoomAllowed({screen:"journey",signedIn:true,phase:"idle"}), true);
  assert.equal(journeyZoomAllowed({screen:"journey",signedIn:true,phase:"loading"}), false);
  assert.equal(journeyZoomAllowed({screen:"journey",signedIn:true,phase:"playing"}), false);
  assert.equal(journeyZoomAllowed({screen:"journey",signedIn:false,phase:"done"}), false);
  assert.equal(journeyZoomAllowed({screen:"moon",signedIn:true,phase:"done"}), false);
  assert.match(panel, /if\(!canUseJourneyZoom\)return/);
  assert.match(panel, /if\(!canUseJourneyZoom\|\|event\.pointerType!=="touch"\)return/);
  assert.match(panel, /\[screen,snapshot,signedIn,journey\.phase\]/);
  assert.match(panel, /zoomPointers\.current\.clear\(\)/);
  assert.match(panel, /pinchDistance\.current=0/);
});
