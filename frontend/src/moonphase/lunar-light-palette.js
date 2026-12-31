import {paletteGLSL} from "../theme-palette.js";
const c=paletteGLSL;
export const LUNAR_GOLD_GLSL=`mix(${c("gold-glow")},${c("gold")},core)`;
export const LUNAR_TERRAIN_LOW_GLSL=`mix(${c("space")},${c("dim")},.27)`;
export const LUNAR_TERRAIN_HIGH_GLSL=`mix(${c("space")},${c("white")},.72)`;
