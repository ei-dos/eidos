export function recordViewState({identity,phase,sessionTransition,loadingSnapshot,snapshotError,currentSnapshot,slow=false}){
 if(!identity)return null;
 if(sessionTransition||phase==="loading"||loadingSnapshot)return slow?"slow":"loading";
 if(snapshotError||phase==="error")return "error";
 if(phase==="empty")return "empty";
 if(phase==="ready"&&!currentSnapshot)return "error";
 return null;
}
export const isRecordLoading=state=>state==="loading"||state==="slow";
