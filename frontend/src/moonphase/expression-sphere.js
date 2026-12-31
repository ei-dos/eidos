// First-principles equal-area spherical placement. No semantic grouping,
// source data, animals, region masks, brightness transforms or colors.
export const CELL_COUNT=1_080_000;
export const ANGULAR_PITCH=Math.sqrt(4*Math.PI/CELL_COUNT);
export function fibonacciSphere(n=CELL_COUNT){
 if(!Number.isInteger(n)||n<1)throw new RangeError("positive integer count required");
 const points=new Float32Array(n*3),goldenAngle=Math.PI*(3-Math.sqrt(5));
 for(let i=0;i<n;i++){
  const z=1-2*(i+0.5)/n,r=Math.sqrt(Math.max(0,1-z*z)),a=i*goldenAngle;
  points[3*i]=r*Math.cos(a);points[3*i+1]=r*Math.sin(a);points[3*i+2]=z;
 }
 return points;
}

// Exact shared camera coordinates for both authoritative cells and visual references.
export function expressionCameraPositions(n=CELL_COUNT){const points=fibonacciSphere(n),sqrt2=Math.SQRT2,sqrt6=Math.sqrt(6),sqrt3=Math.sqrt(3);for(let i=0;i<points.length;i+=3){const x=points[i],y=points[i+1],z=points[i+2];points[i]=(x-y)/sqrt2;points[i+1]=(x+y-2*z)/sqrt6;points[i+2]=(x+y+z)/sqrt3;}return points;}
