import { cp, mkdir, rm, readFile, writeFile } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";
import { createHash } from "node:crypto";
import { buildConstellationAddressLayout } from "./src/moonphase/constellation-address-layout.js";
import { readStyleSource } from "./style-source.mjs";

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
    builder.onResolve({filter:/^eidos:constellation-layout$/},()=>({path:"constellation-layout",namespace:"public-constellations"}));
    builder.onLoad({filter:/.*/,namespace:"public-constellations"},async()=>{
      const assetDir=process.env.EIDOS_CONSTELLATION_ASSET_DIR||resolve(root,"../src/eidos/moonphase");
      const catalog=JSON.parse(await readFile(resolve(root,"../src/eidos/moonphase/geometry-approved.json"),"utf8"));
      const manifest=JSON.parse(await readFile(resolve(assetDir,"expression-layout-draft.json"),"utf8"));
      const packed=await readFile(resolve(assetDir,"expression-layout-draft.bin"));
      if(createHash("sha256").update(packed).digest("hex")!==manifest.packed_sha256)throw Error("Constellation layout checksum mismatch");
      const mapping=packed.buffer.slice(packed.byteOffset,packed.byteOffset+packed.byteLength);
      const layouts=buildConstellationAddressLayout(catalog.axis_centers,manifest,mapping);
      return {contents:"export default "+JSON.stringify(layouts)+";",loader:"js"};
    });
  }
};
await rm(output, { recursive: true, force: true });
await mkdir(output, { recursive: true });
await cp(resolve(source, "index.html"), resolve(output, "index.html"));
await cp(resolve(root,"../src/eidos/moonphase/expression-layout-draft.bin"),resolve(output,"expression-map.bin"));
await writeFile(resolve(output, "styles.css"), await readStyleSource());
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
const assetVersion=createHash("sha256").update(await readFile(resolve(output,"app.js"))).update(await readFile(resolve(output,"styles.css"))).digest("hex").slice(0,16);
const index=await readFile(resolve(output,"index.html"),"utf8");
await writeFile(resolve(output,"index.html"),index.replace(/(\/ui\/(?:styles\.css|app\.js))(?:\?v=[^"']*)?/g,`$1?v=${assetVersion}`));
console.log("Built static UI assets into ignored frontend/dist.");
