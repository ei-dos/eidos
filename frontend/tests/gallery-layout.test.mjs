import test from "node:test";
import assert from "node:assert/strict";
import {galleryLayoutFactors,GALLERY_COMPACT_MAX} from "../src/moonphase/gallery-layout.js";
test("shared responsive factors are monotonic and clamp at boundaries",()=>{
 assert.deepEqual(galleryLayoutFactors(393),{compact:0,middle:0});
 assert.deepEqual(galleryLayoutFactors(GALLERY_COMPACT_MAX),{compact:1,middle:0});
 assert.deepEqual(galleryLayoutFactors(840),{compact:1,middle:1});
});
test("desktop action and center width derive from the shared CSS geometry",async()=>{
 const {readFile}=await import("node:fs/promises");
 const css=await readFile(new URL("../src/styles/gallery-frame.css",import.meta.url),"utf8");
 assert.match(css,/--gallery-center-width:.*var\(--gallery-side-width\)/);
 assert.match(css,/--gallery-action-width:var\(--gallery-center-width\)/);
 assert.match(css,/--gallery-action-offset:clamp\(0px,calc\(var\(--gallery-header-height\) \+ var\(--gallery-top\) - var\(--gallery-nav-bottom\) - var\(--gallery-action-text-inset\)\)/);
 assert.doesNotMatch(css,/--gallery-action-fixed-top/);
});
test("all chrome parts use one semantic visibility selector", async()=>{
 const {readFile}=await import("node:fs/promises");
 const read=name=>readFile(new URL("../src/"+name,import.meta.url),"utf8");
 const [nav,frame,controller,css]=await Promise.all(["components/gallery-navigation.jsx","moonphase/gallery-frame.jsx","moonphase/gallery-chrome.js","styles/gallery-navigation.css"].map(read));
 assert.match(nav,/data-gallery-chrome-part="navigation"/);
 assert.match(frame,/data-gallery-chrome-part="footer"/);
 assert.match(frame,/data-gallery-chrome-part="lunar-toggle"/);
 assert.match(controller,/const CHROME="\[data-gallery-chrome-part\]"/);
 assert.match(css,/html\[data-gallery-chrome="hidden"\] \[data-gallery-chrome-part\]/);
});
