// Only current authorized positive cells; no original quotations or inferred traits.
export function representativeContexts(cells,labels,limit=3){
 const ranked=cells.filter(c=>Number.isInteger(c.observation_count)&&c.observation_count>0&&Number.isInteger(c.display_brightness)&&c.display_brightness>0).slice().sort((a,b)=>b.observation_count-a.observation_count||b.display_brightness-a.display_brightness||a.slot_id.localeCompare(b.slot_id));
 const found=[],seen=new Set();
 for(const cell of ranked){
  const match=/^pdm:v0\.7-m4\/([a-z_]+)\/r([0-9]{2})\/m([0-9]{3})$/.exec(cell.slot_id);
  if(!match)continue;
  const region=Number(match[2]),slot=Number(match[3]);
  if(region<1||region>9||slot<1||slot>100)continue;
  const label=labels[match[1]]?.[(region-1)*100+slot-1];
  if(!label||seen.has(label))continue;
  seen.add(label);found.push(label);if(found.length>=limit)break;
 }
 return found;
}
