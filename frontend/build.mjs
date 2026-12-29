import { cp, mkdir, rm, readFile } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";
import { centerClearance } from "./src/moonphase/center-clearance.js";

const root = dirname(fileURLToPath(import.meta.url));
const source = resolve(root, "src");
const output = resolve(root, "dist");

// Include only the compact public approved coordinates needed by the welcome
// screen. Do not bundle IDs, meanings, user data or personal brightness.
const guideCellsPlugin = {
  name: "public-guide-coordinates",
  setup(builder) {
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
