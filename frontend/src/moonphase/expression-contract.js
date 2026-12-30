// Public layout and authorized current/Journey response contract.
export function decodeExpressionValues(expression,manifest){
 if(!expression||expression.layout_version!==manifest.version||!Array.isArray(expression.current))return null;
 const ids=manifest.meaning_ids;
 if(!Array.isArray(ids)||ids.length!==10800||new Set(ids).size!==ids.length)return null;
 const index=new Map(ids.map((id,i)=>[id,i])),values=Array.from({length:ids.length},()=>[0,0]),seen=new Set();
 for(const row of expression.current){
  const i=index.get(row.meaning_id),n=row.active_count,b=row.brightness;
  if(i===undefined||seen.has(i)||!Number.isInteger(n)||n<0||n>100||!Number.isInteger(b)||b<0||b>100||!Number.isInteger(row.evidence_count)||row.evidence_count<0)return null;
  if((row.evidence_count===0)!==(n===0)||n===0&&b!==0)return null;
  seen.add(i);values[i]=[n,b];
 }
 return values;
}
export async function verifyExpressionMap(mapping,manifest){
 if(!(mapping instanceof ArrayBuffer)||mapping.byteLength!==3240000||!globalThis.crypto?.subtle)return false;
 const hash=Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256",mapping)),b=>b.toString(16).padStart(2,"0")).join("");
 return hash===manifest.packed_sha256;
}
