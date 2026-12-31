import test from "node:test";
import assert from "node:assert/strict";
import {EIDOS_PALETTE,paletteCss,paletteGLSL} from "../src/theme-palette.js";
import {LUNAR_GOLD_GLSL,LUNAR_TERRAIN_HIGH_GLSL} from "../src/moonphase/lunar-light-palette.js";
test("exactly eight source RGB colors are shared by the UI and light shaders",()=>{
 assert.deepEqual(Object.keys(EIDOS_PALETTE),["space","surface","white","dim","gold","gold-glow","error","success"]);
 assert.equal(new Set(Object.values(EIDOS_PALETTE).map(v=>v.join(","))).size,8);
 for(const [name,rgb] of Object.entries(EIDOS_PALETTE)){assert.ok(paletteCss().includes(`--eidos-${name}-rgb:${rgb.join(" ")};`));assert.ok(rgb.every(v=>Number.isInteger(v)&&v>=0&&v<=255));}
 assert.ok(LUNAR_GOLD_GLSL.includes(paletteGLSL("gold")));assert.ok(LUNAR_TERRAIN_HIGH_GLSL.includes(paletteGLSL("white")));
});
