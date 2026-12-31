import { readFile } from "node:fs/promises";
import {paletteCss} from "./src/theme-palette.js";

// The manifest is the only cascade order. The build and source-level tests
// consume the same modules, so neither can inadvertently omit a component.
export async function readStyleSource() {
  const manifestUrl=new URL("./src/styles.css",import.meta.url);
  const manifest=await readFile(manifestUrl,"utf8");
  const content=manifest.replace(/\/\*[\s\S]*?\*\//g,"").trim();
  const imports=[...content.matchAll(/^@import "\.(\/styles\/[a-z-]+\.css)";$/gm)];
  if(!imports.length||content.replace(/^@import "\.\/styles\/[a-z-]+\.css";$/gm,"").trim()||new Set(imports.map(m=>m[1])).size!==imports.length)throw new Error("Invalid or duplicate local style module");
  const files=await Promise.all(imports.map(m=>readFile(new URL("."+m[1],manifestUrl),"utf8")));
  if(files.some(file=>!file.trim()||/@import\s/.test(file)))throw new Error("Empty or nested EIDOS style module");
  return paletteCss()+files.join("");
}
