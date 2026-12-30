import test from "node:test";
import assert from "node:assert/strict";
import {galleryLayoutFactors,balancedGalleryAction,GALLERY_COMPACT_MAX} from "../src/moonphase/gallery-layout.js";
test("shared responsive factors are monotonic and clamp at boundaries",()=>{
 assert.deepEqual(galleryLayoutFactors(393),{compact:0,middle:0});
 assert.deepEqual(galleryLayoutFactors(GALLERY_COMPACT_MAX),{compact:1,middle:0});
 assert.deepEqual(galleryLayoutFactors(840),{compact:1,middle:1});
});
test("shared action calculation balances visible edges within viewport",()=>{
 assert.equal(balancedGalleryAction({viewportHeight:800,navBottom:52,moonTop:94,moonBottom:708,actionTop:720,actionHeight:44,inset:0,textInset:10}),20);
});
