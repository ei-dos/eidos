// Only current authorized positive cells; no original quotations or inferred traits.
export function representativeContextEntries(cells,labels,limit=1){
 const ranked=cells.filter(c=>Number.isInteger(c.observation_count)&&c.observation_count>0&&Number.isInteger(c.display_brightness)&&c.display_brightness>0).slice().sort((a,b)=>(Number.isFinite(b.brightness)?b.brightness:b.display_brightness/100)-(Number.isFinite(a.brightness)?a.brightness:a.display_brightness/100)||b.observation_count-a.observation_count||a.slot_id.localeCompare(b.slot_id));
 const found=[],seen=new Set();
 for(const cell of ranked){
  const match=/^pdm:v0\.7-m4\/([a-z_]+)\/r([0-9]{2})\/m([0-9]{3})$/.exec(cell.slot_id);
  if(!match)continue;
  const region=Number(match[2]),slot=Number(match[3]);
  if(region<1||region>9||slot<1||slot>100)continue;
  const label=labels[match[1]]?.[(region-1)*100+slot-1];
  if(!label||seen.has(label))continue;
  seen.add(label);found.push({label,slotId:cell.slot_id});if(found.length>=limit)break;
 }
 return found;
}

export function representativeContexts(cells,labels,limit=1){return representativeContextEntries(cells,labels,limit).map(item=>item.label);}

// The service summary is a counter summary; only its authorized claims are actual detail.
export function conciseObservationDetail(response) {
  if (!["generated", "fallback"].includes(response?.status) || !Array.isArray(response.claims)) return [];
  const texts = response.claims.map(claim => typeof claim?.text === "string" ? claim.text.trim() : "").filter(Boolean);
  const observedPrefix = "Observed meaning: ";
  return [...new Set(texts)].slice(0, 3).map(text => response.status === "fallback" && text.startsWith(observedPrefix)
    ? `‘${text.slice(observedPrefix.length)}’에 가까운 표현이 관찰되었습니다.` : text);
}
