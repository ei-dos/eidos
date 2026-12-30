// Presentation-only city light contrast. Actual evidence similarity and counts remain unchanged.
export const URBAN_BRIGHTNESS_PROFILE="urban-density-v1";
const SIDE=48, LENGTH=SIDE**3;
const gridCoordinate=x=>Math.max(0,Math.min(SIDE-1,(x+1)*(SIDE-1)/2));
const index=(x,y,z)=>(z*SIDE+y)*SIDE+x;
function smoothGrid(input){
 let current=input;
 for(const stride of [1,SIDE,SIDE*SIDE]){
  const out=new Float32Array(LENGTH);
  for(let i=0;i<LENGTH;i++){
   const c=Math.floor(i/stride)%SIDE;
   out[i]=(2*current[i]+(c>0?current[i-stride]:0)+(c<SIDE-1?current[i+stride]:0))*.25;
  }
  current=out;
 }
 return current;
}
function sample(grid,x,y,z){
 const a=Math.floor(x),b=Math.floor(y),c=Math.floor(z);
 const u=x-a,v=y-b,w=z-c;let total=0;
 for(let dz=0;dz<2;dz++)for(let dy=0;dy<2;dy++)for(let dx=0;dx<2;dx++){
  if(a+dx>=SIDE||b+dy>=SIDE||c+dz>=SIDE)continue;
  total+=grid[index(a+dx,b+dy,c+dz)]*(dx?u:1-u)*(dy?v:1-v)*(dz?w:1-w);
 }
 return total;
}
export function cityLightBrightness(brightness,density){
 if(brightness<=0)return 0;
 const t=Math.max(0,Math.min(1,(density-.04)/.30));
 const s=t*t*(3-2*t);
 // Linear interpolation between rural .55B and urban .40B+60.
 return Math.max(1,Math.min(100,Math.round(.55*brightness+(60-.15*brightness)*s)));
}
export function urbanDisplayBrightness(state,values){
 // Density derives from actual positive evidence cells, not from arbitrary glow.
 // Use all active axes, so toggling an axis does not change other brightness.
 if(state.urbanCache?.values===values)return state.urbanCache.brightness;
 const total=new Float32Array(LENGTH),lit=new Float32Array(LENGTH);
 for(let i=0;i<state.positionCount;i++){
  const j=i*3;
  const k=index(Math.round(gridCoordinate(state.positions[j])),Math.round(gridCoordinate(state.positions[j+1])),Math.round(gridCoordinate(state.positions[j+2])));
  total[k]++;
  const [n,b]=values[state.meaning[i]];
  if(b>0&&state.rank[i]<n)lit[k]++;
 }
 const denominator=smoothGrid(total),numerator=smoothGrid(lit),brightness=new Uint8Array(state.positionCount);
 for(let i=0;i<state.positionCount;i++){
  const [n,b]=values[state.meaning[i]];if(b<=0||state.rank[i]>=n)continue;
  const j=i*3,x=gridCoordinate(state.positions[j]),y=gridCoordinate(state.positions[j+1]),z=gridCoordinate(state.positions[j+2]);
  const density=sample(numerator,x,y,z)/Math.max(1e-6,sample(denominator,x,y,z));
  brightness[i]=cityLightBrightness(b,density);
 }
 state.urbanCache={values,brightness};
 return brightness;
}
