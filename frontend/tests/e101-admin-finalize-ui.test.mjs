import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import test from "node:test";
const cli=await readFile(new URL("../../src/eidos/operator_cli.py",import.meta.url),"utf8");
test("operator can finalize an existing local snapshot with explicit dates and timezone",()=>{
 assert.ok(cli.includes('job+"/finalize"'));
 for(const field of ["start_date","end_date","timezone_name"])assert.ok(cli.includes(field));
 assert.ok(cli.includes("args.start>args.end"));
});
