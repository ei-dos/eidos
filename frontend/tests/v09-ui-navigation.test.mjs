import { readStyleSource } from "../style-source.mjs";
import assert from "node:assert/strict";
import test from "node:test";
import {readFile} from "node:fs/promises";
const [panel,guide,styles,registration,account,stepper,grid] = await Promise.all(["moonphase/panel.jsx","components/welcome-guide.jsx","styles.css","components/record-registration-guide.jsx","components/account-shell.jsx","moonphase/axis-stepper.jsx","moonphase/axis-grid.jsx"].map(path=>path==="styles.css"?readStyleSource():readFile(new URL("../src/"+path,import.meta.url),"utf8")));
test("public and personal views share gesture-based axis navigation with no independent lighting toggle",()=>{
  assert.match(panel,/<AxisObservation current=\{effectiveAxis\}/);
  assert.match(guide,/<AxisObservation current=\{displayed\}/);
  assert.match(stepper,/useAxisStepper\(region,\{ids,current,onSelect\}\)/);
  assert.doesNotMatch(grid,/useAxisStepper/);
  assert.doesNotMatch(panel,/axis-light-toggle|toggleAxisSelection|data-axis-toggle/);
  assert.match(panel,/<GalleryLightToggle visible=\{allLightsOn\} subject="모든 월상 빛" onToggle=\{selectAll\}/);
  assert.match(panel,/setSelectedAxes\(current => revealExploredAxis\(current,axisId\)\)/);
  assert.match(styles,/\.axis-stepper \{display:grid;/);
  assert.match(stepper,/addEventListener\("wheel", wheel/);
  assert.match(stepper,/addEventListener\("touchmove", moveTouch/);
  assert.doesNotMatch(stepper,/axis-scroll-track/);
  assert.doesNotMatch(grid,/axis-scroll-track|axis-scroll-thumb/);
  assert.doesNotMatch(stepper,/<button/);
  assert.match(panel,/<AxisObservation current=\{effectiveAxis\}[\s\S]*?<AxisDetail[\s\S]*?<\/AxisObservation>/);
  assert.match(guide,/<AxisObservation current=\{displayed\}[\s\S]*?GalleryCopy[\s\S]*?<\/AxisObservation>/);
  assert.match(panel,/AccountCoverage snapshot=\{snapshot\} cells=\{observedCells\}/);
});
test("public moon no longer renders decorative catalog boundaries, preserving animal GPU anchor and real evidence",()=>{
  assert.doesNotMatch(guide,/GuideDots/);
  assert.match(guide,/LunarPointCanvas/);
  assert.doesNotMatch(guide,/<AxisGlyph|!constellationGpuReady\s*&&/);
  assert.match(guide,/constellationGpuReady===false\s*&&<p className="gallery-lunar-render-status"/);
  assert.match(panel,/PersonalMoonScene expressionGeometry=/);
  assert.doesNotMatch(panel,/MoonParticles|sphere-slots|개 중심 셀 관측/);
  assert.match(panel,/expressionCurrent=\{viewingCurrent\}/);
  assert.doesNotMatch(panel,/emptySlotPath\(markers\)|empty-slot-grid/);
});
test("record guide does not accept or send unsupported participant data",()=>{
  assert.match(panel,/displayRecordState==="empty"/);
  assert.match(account,/RecordRegistrationGuide/);
  assert.match(registration,/파일을 선택하거나 전송하지 않습니다/);
  assert.doesNotMatch(registration,/type="file"|fetch\(|localStorage|FormData/);
});

test("public and personal Reflection use one shared six-axis cyclic atlas with one step per gesture",()=>{
  assert.doesNotMatch(styles,/\.reflection-axis-grid \{grid-template-columns:repeat\(4,/);
  assert.match(styles,/--gallery-grid-areas:"axes moon copy" "axes action copy"/);
  assert.match(styles,/--gallery-grid-areas:"moon" "content" "action"/);
  assert.doesNotMatch(styles,/grid-template-areas:"axes orbit guide"|"orbit" "guide" "axes"|"moon" "detail" "axes"/);
  assert.match(grid,/reflection-axis-value/);
  assert.match(panel,/<AxisGrid id="axis-nav" ids=\{personalGalleryOrbit.ids\}/);
  assert.match(guide,/<AxisGrid ids=\{orbit.ids/);
  assert.match(grid,/visible.map\(\(axisId,index\)/);
  assert.match(grid,/compact \? pairedAxisWindow\(ids,current\) : axisWindow\(ids,current,2\)/);
  assert.doesNotMatch(panel,/function AxisNavigation/);
  assert.doesNotMatch(guide,/<nav className="guide-axis-nav"/);
  assert.match(stepper,/createAxisWheelGesture\(\)/);
  assert.match(grid,/function AxisItem/);
  assert.match(grid,/className="axis-item-content"/);
  assert.doesNotMatch(styles,/\.axis-carousel[^{}]*\.axis-glyph[^{}]*\{[^}]*position:absolute/);
  assert.match(styles,/grid-template-columns:repeat\(3,minmax\(0,1fr\)\)/);
});

test("Reflection observation and glyph sizes have stable responsive bounds",()=>{
  assert.match(styles,/--gallery-copy-height:clamp\(220px,42svh,400px\)/);
  assert.match(styles,/height:var\(--gallery-copy-height\)/);
  assert.doesNotMatch(styles,/--reflection-copy-height|--reflection-height|--shared-moon-size|--mobile-moon-width/);
  assert.match(styles,/--axis-rail-width:min\(var\(--gallery-shell-width\),var\(--axis-compact-max\)\)/);
  assert.match(stepper,/panel.scrollTop = 0/);
});

test("Moonphase quote and animal captions share one editorial component and typography",()=>{
  assert.match(guide,/<GalleryCopy philosophical headlineAs="p"[^>]+captionAs="cite"/);
  assert.match(panel,/<GalleryCopy philosophical captionItalic=/);
  assert.match(styles,/\.gallery-copy-content \.gallery-copy-caption \{font:500 var\(--reflection-caption-size\)[^}]+color:var\(--reflection-caption-ink\)/);
  assert.match(styles,/\.gallery-copy-content\[data-philosophical="true"\] \.gallery-copy-headline \{font-style:italic;font-family:var\(--font-philosophy\)/);
});

test("Reflection description remains centered in the stable observation frame",()=>{
  assert.match(styles,/\.axis-stepper \{min-height:100%;align-items:center;\}/);
  assert.match(styles,/\.axis-stepper-copy \{text-align:center;\}/);
});

test("all four gallery destinations reuse one frame and common moon anchor",()=>{
  assert.equal([...guide.matchAll(/<GalleryFrame /g)].length,1);
  assert.match(guide,/<GalleryFrame content=\{galleryContent\} mode=\{reflection\?"reflection":screen\}/);
  assert.equal([...guide.matchAll(/<GuideMoonSurface /g)].length,1);
  assert.match(panel,/<GalleryFrame as="section" content=\{galleryContent\} axisControls=/);
  assert.match(styles,/--gallery-grid-rows:var\(--gallery-diameter\) var\(--gallery-action-height\)/);
  assert.match(styles,/--gallery-grid-areas:"moon" "content" "action"/);
});

test("narrow galleries reserve the same action slot below the animal atlas",()=>{
  assert.match(styles,/--gallery-grid-areas:"moon" "content" "action"/);
  assert.match(styles,/--gallery-grid-rows:var\(--gallery-diameter\) var\(--gallery-content-height\) var\(--gallery-action-height\)/);
  assert.match(styles,/--gallery-atlas-height:calc\(var\(--axis-cell\)\*2 \+ 2 \* var\(--gallery-atlas-top\)\)/);
});

test("middle gallery keeps compact one-column axis list, only narrow uses three columns",()=>{
  assert.match(styles,/--gallery-side-width:clamp\(var\(--gallery-middle-rail-min\),14.5vw,152px\)/);
  assert.match(styles,/--gallery-grid-columns:var\(--gallery-side-width, minmax\(180px,238px\)\) minmax\(0,1fr\) var\(--gallery-side-width, minmax\(180px,238px\)\)/);
  assert.match(styles,/\[data-gallery-slot="axes"\] \{\s*grid-area:axes;/);
  assert.match(styles,/--axis-glyph-to-label:3\.1;/);
  assert.match(styles,/--axis-icon-width:calc\(var\(--axis-value-size\)\*var\(--axis-glyph-to-label\)\)/);
});

test("one wide, middle and narrow/mobile breakpoint contract",()=>{
  const thresholds = [...styles.matchAll(/@media[^{}]+/g)].flatMap(match=>[...match[0].matchAll(/(?:min|max)-width:\s*(\d+)px/g)].map(value=>Number(value[1])));
  assert.deepEqual([...new Set(thresholds)].sort((a,b)=>a-b),[720,721,1079]);
});

test("narrow animal atlas centers every glyph and value within its three-column grid",()=>{
  assert.match(styles,/--axis-rail-width:min\(var\(--gallery-shell-width\),var\(--axis-compact-max\)\)/);
  assert.match(styles,/\.axis-item \{\s*position:relative;display:flex;align-items:center;justify-content:center;[^}]+text-align:center;/);
});

test("reveal uses the left atlas rail for introduction, with no internal scroll or pilot note",()=>{
  assert.match(guide,/data-intro=\{screen==="journey"\}/);
  assert.match(guide,/screen==="journey" \? <GalleryRail className="guide-intro-lead"/);
  assert.doesNotMatch(guide,/guide-pilot-note/);
  assert.match(styles,/\[data-gallery-slot="copy"\] \{\s*grid-area:copy/);
  assert.match(guide,/<GalleryRail slot="axes" variant="onboarding"/);
  assert.match(styles,/\[data-gallery-rail="onboarding"\] \{\s*height:var\(--gallery-copy-height\);max-height:none;overflow:visible/);
});

test("public and personal galleries share the action slot and button component",()=>{
  assert.match(guide,/<GalleryAction(?:>| secondaryAction=)/);
  assert.match(guide,/<GalleryActionControl href="#journey">마주하기/);
  assert.match(guide,/<GalleryLightToggle visible=\{!constellationsMuted\}/);
  assert.match(panel,/<GalleryAction>/);
  assert.match(panel,/<GalleryActionControl/);
  assert.match(styles,/\.gallery-action-control \{min-width:76px;margin:0;padding:0;/);
});

test("Journey uses the common gallery typography and user-facing introduction",()=>{
  assert.match(guide,/나의 여정 확인/);
  assert.match(guide,/<GalleryCopy philosophical headline="당신의 모습을 마주할 준비가 되었나요\?"/);
  assert.match(styles,/\.gallery-copy-content \.gallery-copy-headline \{font:400 var\(--reflection-question-size\)/);
  assert.match(styles,/--gallery-copy-size:clamp/);
});

test("all interface colors derive from the shared lunar palette",()=>{
  const declarations=[...styles.matchAll(/(?:[;{]\s*)(?:--[\w-]+|[\w-]+)\s*:\s*([^;{}]+)/g)].map(m=>m[1]);
  assert.equal([...styles.matchAll(/--eidos-[\w-]+-rgb:\d+ \d+ \d+;/g)].length,8);
  assert.doesNotMatch(declarations.join(" "),/#(?:[\da-f]{8}|[\da-f]{6}|[\da-f]{4}|[\da-f]{3})(?![\da-f])/i);
  assert.doesNotMatch(styles,/--moon-particle-gold|\.guide-constellation\s+\.axis-glyph/);
  assert.match(styles,/--reflection-question-ink:var\(--eidos-ivory\)/);
  assert.doesNotMatch(panel,/sphere-halo|moonphase-sphere-glow/);
});

test("Reflection navigation never replays an explicit axis rotation",async()=>{
  const scene=await readFile(new URL("../src/moonphase/personal-moon-scene.jsx",import.meta.url),"utf8");
  assert.match(panel,/if\(next!=="moon"\)\{setFocusRequest\(null\);setSelectedAxis\(null\);setAutoAxis\(null\);/);
  assert.match(panel,/focusRequest=\{screen==="moon"&&!replayBusy\?focusRequest:null\}/);
  assert.match(scene,/consumedFocus\.current===focusRequest/);
  assert.match(scene,/consumedFocus\.current=focusRequest/);
  assert.match(scene,/<GuideMoonSurface rotation=\{rotation\}/);
});
