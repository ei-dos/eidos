import {paletteGLSL} from "../theme-palette.js";
const c=paletteGLSL;
export const LUNAR_GOLD_GLSL=`mix(${c("gold-glow")},${c("gold")},core)`;
export const LUNAR_WHITE_GLSL=`mix(mix(${c("dim")},${c("white")},.30),${c("white")},core)`;
export const LUNAR_DIM_GLSL=c("dim");
export const LUNAR_TERRAIN_LOW_GLSL=`mix(${c("space")},${c("dim")},.27)`;
export const LUNAR_TERRAIN_HIGH_GLSL=`mix(${c("space")},${c("white")},.72)`;
