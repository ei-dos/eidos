import { cp, mkdir, rm, readFile } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";
import { createHash } from "node:crypto";
import { centerClearance } from "./src/moonphase/center-clearance.js";

const root = dirname(fileURLToPath(import.meta.url));
const source = resolve(root, "src");
const output = resolve(root, "dist");

// Include only the compact public approved coordinates needed by the welcome
// screen. Do not bundle IDs, meanings, user data or personal brightness.
const guideCellsPlugin = {
  name: "public-guide-coordinates",
  setup(builder) {
    // Public approved labels only, compact per-axis order. Never bundle private evidence.
    builder.onResolve({filter:/^eidos:meaning-labels$/},()=>({path:"meaning-labels",namespace:"public-meanings"}));
    builder.onLoad({filter:/.*/,namespace:"public-meanings"},async()=>{
      const base=resolve(root,"../docs/ontology/base-meanings");
      const approval=JSON.parse(await readFile(resolve(base,"approval-manifest.json"),"utf8"));
      const geometry=JSON.parse(await readFile(resolve(root,"../src/eidos/moonphase/geometry-approved.json"),"utf8"));
      if(approval.map_version!==geometry.source_map_version||approval.approved_count!==10800||approval.meanings.length!==10800)throw new Error("Approved meaning map mismatch");
      const approved=new Map(approval.meanings.map(m=>[m.production_id,m])),labels={};
      for(const {axis_id:id} of geometry.axis_centers){
        const catalog=JSON.parse(await readFile(resolve(base,id,"catalog.json"),"utf8"));
        const values=Array(900).fill(null);
        for(const region of catalog.regions)for(const item of region.meanings){
          const key="pdm:v0.7-m4/"+id+"/r"+String(region.region_number).padStart(2,"0")+"/m"+String(item.slot).padStart(3,"0");
          const entry=approved.get(key),index=(region.region_number-1)*100+item.slot-1;
          if(!entry||entry.draft_id!==item.draft_id||entry.definition_sha256!==createHash("sha256").update(item.definition,"utf8").digest("hex")||typeof item.label!=="string"||values[index]!==null)throw new Error("Approved meaning label identity mismatch");
          values[index]=item.label;
        }
        if(values.some(x=>!x))throw new Error("Incomplete approved meaning labels");
        labels[id]=values;
      }
      return {contents:"export const mapVersion="+JSON.stringify(approval.map_version)+";export default "+JSON.stringify(labels)+";",loader:"js"};
    });
    builder.onResolve({ filter: /^eidos:guide-cells$/ }, () => ({path:"guide-cells",namespace:"public-geometry"}));
    builder.onLoad({ filter: /.*/, namespace: "public-geometry" }, async () => {
      const catalog=JSON.parse(await readFile(resolve(root,"../src/eidos/moonphase/geometry-approved.json"),"utf8"));
      if(!Array.isArray(catalog.rows)||catalog.rows.length!==10800)throw new Error("Approved guide geometry must contain 10,800 coordinates");
      const packed=Buffer.alloc(10800*3*4);
      for(const [i,row] of catalog.rows.entries()){
        if(!Array.isArray(row.coordinates)||row.coordinates.length!==3||!row.coordinates.every(Number.isFinite))throw new Error("Invalid public guide coordinate");
        row.coordinates.forEach((v,j)=>packed.writeFloatLE(v,(i*3+j)*4));
      }
      const data=packed.toString("base64");
      const clearance=centerClearance(catalog.axis_centers,catalog.rows);
      return {contents:'const raw=atob('+JSON.stringify(data)+');const bytes=Uint8Array.from(raw,c=>c.charCodeAt(0));const view=new DataView(bytes.buffer);const result=new Float32Array(bytes.length/4);for(let i=0;i<result.length;i++)result[i]=view.getFloat32(i*4,true);export const axisClearance='+JSON.stringify(clearance)+';export default result;',loader:"js"};
    });
  }
};
await rm(output, { recursive: true, force: true });
await mkdir(output, { recursive: true });
await cp(resolve(source, "index.html"), resolve(output, "index.html"));
await cp(resolve(source, "styles.css"), resolve(output, "styles.css"));
await build({
  entryPoints: [resolve(source, "main.jsx")],
  outfile: resolve(output, "app.js"),
  bundle: true,
  plugins: [guideCellsPlugin],
  loader: {".jpg":"dataurl"},
  minify: true,
  format: "esm",
  target: ["es2022"],
  jsx: "automatic",
});
console.log("Built static UI assets into ignored frontend/dist.");
