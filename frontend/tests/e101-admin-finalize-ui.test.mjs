import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const explorer = await readFile(new URL("../src/components/evidence-explorer.jsx", import.meta.url), "utf8");
const index = await readFile(new URL("../src/index.html", import.meta.url), "utf8");
const main = await readFile(new URL("../src/main.jsx", import.meta.url), "utf8");

test("E104 removes Admin finalizer web controls", () => {
  assert.doesNotMatch(explorer, /Finalize local snapshot|e101-finalize-form|AdminJobConsole/);
  assert.doesNotMatch(main, /BatchOperations|AnalyticsExplorer|developer-app|analytics-app/);
 });
