// One shared motion contract for the fixed viewport and its content.
export const AXIS_MOTION_MS=260;
export const AXIS_MOTION_EASING="cubic-bezier(.2,.8,.25,1)";

export function axisMotionPlan(previous,next) {
  const moves=new Map();
  for(const [id,newBox] of next){
    const oldBox=previous.get(id);
    if(oldBox)moves.set(id,{x:oldBox.x-newBox.x,y:oldBox.y-newBox.y});
  }
  const shift=[...moves.values()].find(v=>Math.abs(v.x)+Math.abs(v.y)>1);
  if(!shift)return {moves,entering:[],exiting:[],shift:null};
  return {moves,shift,entering:[...next.keys()].filter(id=>!previous.has(id)),
    exiting:[...previous.entries()].filter(([id])=>!next.has(id))};
}
