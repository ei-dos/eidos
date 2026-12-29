// Both lunar canvases use the same loss/restore event contract. A restored
// context requires fresh GPU resources; existing draw callbacks are invalid.
export function bindWebGLContext(canvas,onLost,onRestored){
 const lost=event=>{event.preventDefault();onLost();};
 const restored=()=>onRestored();
 canvas.addEventListener("webglcontextlost",lost);
 canvas.addEventListener("webglcontextrestored",restored);
 return ()=>{
  canvas.removeEventListener("webglcontextlost",lost);
  canvas.removeEventListener("webglcontextrestored",restored);
 };
}
