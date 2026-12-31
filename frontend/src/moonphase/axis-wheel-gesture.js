// A deliberate scroll travels a full distance for each axis. Excess deltas
// are discarded at each step; low-amplitude momentum cannot create a repeat.
export const AXIS_WHEEL_IDLE_MS=180;
export const AXIS_WHEEL_THRESHOLD=180;
export const AXIS_WHEEL_STEP_MS=360;
const CONTINUOUS_MIN_DELTA=12;
export const journeyZoomAllowed = ({screen,signedIn,phase}) => screen==="journey"&&signedIn===true&&["idle","done","error"].includes(phase);
export function createAxisWheelGesture() {
 let lastEvent=-Infinity, lastStep=-Infinity, total=0, advanced=false;
 return (delta, now) => {
  if(!Number.isFinite(delta)||!delta||!Number.isFinite(now)) return 0;
  if(now-lastEvent>=AXIS_WHEEL_IDLE_MS) {total=0;advanced=false;}
  lastEvent=now;
  if(now-lastStep<AXIS_WHEEL_STEP_MS) return 0;
  if(advanced && Math.abs(delta)<CONTINUOUS_MIN_DELTA) return 0;
  if(total && Math.sign(total)!==Math.sign(delta)) total=0;
  total+=delta;
  if(Math.abs(total)<AXIS_WHEEL_THRESHOLD) return 0;
  const direction=Math.sign(total);
  total=0;
  lastStep=now;
  advanced=true;
  return direction;
 };
}
