// Original value asterisms: irregular spans and unequal star magnitudes,
// inspired by the morphology of real night-sky patterns (cross, W, dipper,
// arc, triangle and hourglass), rather than imitation of animal silhouettes.
const chain=n=>Array.from({length:n-1},(_,i)=>[i,i+1]);
const shape=(stars,edges=chain(stars.length))=>Object.freeze({stars,edges});
export const constellations=Object.freeze({
 interest_topics:shape([[-.82,.12,2],[-.43,.49,1],[.03,.24,3],[.36,.56,1],[.76,.12,2],[.34,-.48,1],[-.16,-.65,2]],[[0,1],[1,2],[2,3],[3,4],[2,5],[5,6]]),
 inquiry_depth:shape([[-.77,-.25,2],[-.47,.44,3],[-.08,.15,1],[.31,.65,2],[.68,.12,3],[.45,-.57,1]]),
 preferences:shape([[-.69,.48,2],[-.45,-.35,1],[.20,-.68,2],[.71,-.11,1],[.49,.55,3],[-.02,.25,2]],[[0,1],[1,2],[2,3],[3,4],[4,0],[4,5]]),
 aesthetics_expression:shape([[-.80,-.28,2],[-.46,.30,1],[-.16,.62,3],[.13,.09,2],[.57,.51,1],[.78,-.16,2],[.34,-.61,1]],[[0,1],[1,2],[2,3],[3,4],[4,5],[3,6]]),
 core_values:shape([[-.56,.58,2],[.35,.65,1],[-.10,.12,3],[.16,-.15,2],[-.57,-.63,2],[.65,-.55,3],[.02,-.47,1]],[[0,2],[1,2],[2,3],[3,4],[3,5],[4,6],[6,5]]),
 decision_criteria:shape([[-.81,.13,2],[-.35,-.23,1],[.03,.19,3],[.42,-.32,1],[.78,.16,2],[-.08,.74,2],[-.08,-.69,1]],[[0,1],[1,2],[2,3],[3,4],[2,5],[2,6]]),
 goals_aspirations:shape([[-.70,-.51,1],[-.32,-.32,2],[-.10,.05,1],[.38,.24,2],[.64,.55,3],[.72,-.13,1],[-.27,.55,2]],[[0,1],[1,2],[2,3],[3,4],[3,5],[2,6]]),
 motivation_drivers:shape([[-.68,-.53,2],[-.42,-.09,1],[-.64,.45,2],[-.04,.70,3],[.34,.34,1],[.70,.12,3],[.38,-.61,2]],[[0,1],[1,2],[2,3],[3,4],[4,5],[4,6]]),
 thinking_style:shape([[-.73,.38,1],[-.29,.60,2],[.02,.14,3],[.54,.48,1],[.79,-.08,2],[.32,-.67,2],[-.25,-.46,1]],[[0,1],[1,2],[2,3],[3,4],[4,5],[5,6],[6,2]]),
 emotional_responses:shape([[-.81,-.18,1],[-.49,.45,2],[-.13,.57,3],[.12,.08,1],[.43,-.48,3],[.76,-.26,2],[.63,.44,1]],[[0,1],[1,2],[2,3],[3,4],[4,5],[5,6]]),
 behavior_patterns:shape([[-.64,.52,2],[-.18,.68,1],[.49,.44,2],[.69,-.15,3],[.23,-.64,1],[-.47,-.49,2],[-.33,.03,1]],[[0,1],[1,2],[2,3],[3,4],[4,5],[5,6],[6,0]]),
 relationship_style:shape([[-.75,.42,2],[-.65,-.43,1],[-.12,-.05,3],[.34,.47,1],[.76,.17,3],[.37,-.55,2],[.06,.68,1]],[[0,2],[1,2],[2,3],[3,4],[2,5],[5,4],[3,6]]),
});
export const constellationIds=Object.keys(constellations);
// Each star is formed from fixed-size lunar particles, never a larger pixel.
export function constellationSamples(id,connected=false){
 const shape=constellations[id];if(!shape)return [];
 const result=[];
 for(const [starIndex,[x,y,size]] of shape.stars.entries()){
  // Unequal apparent magnitudes; a golden-angle microcluster gives the larger
  // stars a bright nucleus and smooth, non-ringed falloff. All grains retain
  // the same renderer diameter. Nothing moves or twinkles per frame.
  const core=[.48,.76,1][size-1];
  result.push({x,y,light:core,kind:"star"});
  const count=[2,12,36][size-1],radius=[.018,.046,.076][size-1],goldenAngle=Math.PI*(3-Math.sqrt(5));
  const phase=(starIndex+1)*.73;
  for(let i=1;i<=count;i++){
   const t=Math.sqrt(i/count),r=radius*t,theta=phase+i*goldenAngle;
   result.push({x:x+r*Math.cos(theta),y:y+r*Math.sin(theta),light:core*.9*Math.exp(-4.4*t*t),kind:"star"});
  }
  // Only the brightest stars acquire a delicate optical-diffraction accent.
  // These are real fixed-size presentation grains, not a separate sprite.
  if(size===3)for(const [dx,dy] of [[1,0],[-1,0],[0,1],[0,-1]])for(let i=1;i<=3;i++){
   const r=radius*(.47+i*.19);result.push({x:x+dx*r,y:y+dy*r,light:.20*Math.exp(-i*.54),kind:"star"});
  }
 }
 if(connected)for(const [a,b] of shape.edges){const [x,y]=shape.stars[a],[xx,yy]=shape.stars[b];const length=Math.hypot(xx-x,yy-y),n=Math.ceil(length/.012);for(let i=2;i<n-1;i++){const f=i/n;result.push({x:x+(xx-x)*f,y:y+(yy-y)*f,light:.10,kind:"line"});}}
 return result;
}
