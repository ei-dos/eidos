import assert from "node:assert/strict";
import test from "node:test";
import {readFile} from "node:fs/promises";
import {identity,cameraVector,rotate,alignAxis,dragRotation,projectAxis,interpolate,buildDodecahedron,guideInitial} from "../src/moonphase/guide-geometry.js";
const source=JSON.parse(await readFile(new URL("../../src/eidos/moonphase/geometry-approved.json",import.meta.url)));
test("public animal guide reuses all twelve approved axes with unchanged starting projection",()=>{
 assert.equal(source.axis_centers.length,12);
 for (const {coordinates:c} of source.axis_centers) {
  const [x,y]=cameraVector(c),p=projectAxis(identity,c);
  assert.ok(Math.abs(p.x-(50+x*42.857))<1e-8);
  assert.ok(Math.abs(p.y-(50-y*42.857))<1e-8);
  const q=alignAxis(identity,c),v=rotate(q,cameraVector(c));
  assert.ok(Math.abs(v[0])<1e-7&&Math.abs(v[1])<1e-7&&v[2]>.999999);
 }
});
test("drag and selected-axis alignment retain unit directions and finite interpolation",()=>{
 const q=dragRotation(identity,65,-31);
 for (const {coordinates:c} of source.axis_centers){
  const end=alignAxis(q,c);
  const mid=interpolate(q,end,.5);
  assert.ok(Math.abs(Math.hypot(...mid)-1)<1e-8);
  assert.ok(projectAxis(end,c).depth>.999999);
 }
});

test("the guide draws a true regular dodecahedron from approved faces",()=>{
 const mesh=buildDodecahedron(source.voronoi_cells);
 assert.equal(mesh.centers.size,12);assert.equal(mesh.vertices.length,20);assert.equal(mesh.edges.length,30);
 const lengths=mesh.edges.map(e=>Math.hypot(...e.a.map((n,i)=>n-e.b[i])));
 assert.ok(Math.max(...lengths)-Math.min(...lengths)<1e-8);
 assert.ok(mesh.edges.every(e=>e.faces.length===2));
 for(const a of source.axis_centers){const c=mesh.centers.get(a.axis_id);const length=Math.hypot(...c);assert.ok(a.coordinates.every((n,i)=>Math.abs(n-c[i]/length)<1e-8));}
 const points=[...mesh.centers.values()].map(v=>projectAxis(guideInitial,v));
 assert.ok(points.every(p=>Number.isFinite(p.x)&&Number.isFinite(p.y)));
});
