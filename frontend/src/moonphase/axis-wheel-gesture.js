// A wheel burst represents one selection gesture, including its inertia.
// A genuinely new gesture begins only after the input stream falls quiet.
export const AXIS_WHEEL_IDLE_MS=180;
export const AXIS_WHEEL_THRESHOLD=90;
export function createAxisWheelGesture() {
 let lastEvent=-Infinity, total=0, consumed=false;
 return (delta, now) => {
  if(!Number.isFinite(delta)||!delta||!Number.isFinite(now)) return 0;
  if(now-lastEvent>=AXIS_WHEEL_IDLE_MS) {total=0;consumed=false;}
  lastEvent=now;
  if(consumed) return 0;
  if(total && Math.sign(total)!==Math.sign(delta)) total=0;
  total+=delta;
  if(Math.abs(total)<AXIS_WHEEL_THRESHOLD) return 0;
  consumed=true;
  return Math.sign(total);
 };
}
