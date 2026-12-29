import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const explorer = await readFile(new URL("../src/components/evidence-explorer.jsx", import.meta.url), "utf8");
const index = await readFile(new URL("../src/index.html", import.meta.url), "utf8");
const main = await readFile(new URL("../src/main.jsx", import.meta.url), "utf8");

test("E104 removes Admin and Developer web access points", () => {
  assert.doesNotMatch(explorer, /AdminJobConsole|\/v1\/admin\/jobs/);
  assert.doesNotMatch(index, /developer-tools|developer-app|analytics-app|admin-app/);
  assert.doesNotMatch(main, /AdminJobConsole|BatchOperations|AnalyticsExplorer|developer-app|analytics-app/);
 });
