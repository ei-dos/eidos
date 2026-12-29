import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import test from "node:test";
const explorer=await readFile(new URL("../src/components/evidence-explorer.jsx",import.meta.url),"utf8");
const account=await readFile(new URL("../src/components/account-shell.jsx",import.meta.url),"utf8");
const index=await readFile(new URL("../src/index.html",import.meta.url),"utf8");
const cli=await readFile(new URL("../../src/eidos/operator_cli.py",import.meta.url),"utf8");
test("operator functions do not appear in the ordinary-user web interface",()=>{
 assert.doesNotMatch(explorer,/AdminJobConsole|\/v1\/admin\/jobs/);
 assert.doesNotMatch(account,/admin-app|adminContent|canAdmin/);
 assert.doesNotMatch(index,/id="admin-app"/);
});
test("operator login, issue, register, recover and job controls use the retained authenticated API",()=>{
 for(const route of ["/v1/session/login","/v1/session/logout","/v1/admin/pilot-users","/v1/admin/jobs"]) assert.ok(cli.includes(route));
 for(const action of ["register","list","status","recover","retry","cancel","delete","finalize"]) assert.ok(cli.includes('"'+action+'"'));
 assert.ok(cli.includes("getpass.getpass"));assert.ok(cli.includes("NoRedirect"));assert.ok(cli.includes('ProxyHandler({})'));
});
