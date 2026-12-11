import { cp, mkdir, rm } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

const root = dirname(fileURLToPath(import.meta.url));
const source = resolve(root, "src");
const output = resolve(root, "dist");

await rm(output, { recursive: true, force: true });
await mkdir(output, { recursive: true });
await cp(source, output, { recursive: true, filter: (path) => !path.endsWith("/app.js") && !path.endsWith("/main.jsx") });
await build({
  entryPoints: [resolve(source, "main.jsx")],
  outfile: resolve(output, "app.js"),
  bundle: true,
  minify: true,
  format: "esm",
  target: ["es2022"],
  jsx: "automatic",
});
console.log("Built static UI assets into ignored frontend/dist.");
