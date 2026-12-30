import { axisIdForSlot } from "./moonphase/view.js";
import { values } from "./moonphase/guide-values.js";
export const slotLabelKo=id=>values[axisIdForSlot(id)]?values[axisIdForSlot(id)].label+" 셀":"월상 셀";
const states={ready:"준비 완료",empty:"관측 없음",pending:"대기",running:"처리 중",completed:"완료",failed:"실패",cancelled:"취소",queued:"대기",observed:"관측됨",unobserved:"관측 없음",partial:"부분 완료",known:"확인됨",unknown:"미확인",user:"사용자",assistant:"AI",system:"시스템",direct:"직접 일치",candidate:"유사 후보",abstain:"판별 보류",low:"낮음",medium:"보통",high:"높음",approved:"승인됨"};
export const statusKo=value=>states[value]??(value==null?"미확인":String(value));
export const optionKo=label=>typeof label==="string"?label.replace(/^Conversation (\d+)$/,"대화 $1").replace(/^Any time$/,"전체 기간"):label;
const messages={
 "Choose a conversation and time to load the current Moonphase.":"대화와 기간을 선택하여 월상을 확인하세요.",
 "Sign in to choose an available conversation.":"로그인하여 대화를 선택하세요.",
 "The evidence service is unavailable.":"근거 서비스를 사용할 수 없습니다.",
 "The current Moonphase is unavailable.":"현재 월상을 불러올 수 없습니다.",
 "The current Moonphase is empty for the selected time.":"선택 기간에 점등된 셀이 없습니다.",
 "The current selection or evidence is no longer available. Choose the conversation and time again.":"현재 선택 또는 근거를 더 이상 확인할 수 없습니다. 대화와 기간을 다시 선택하세요.",
 "Access to the current evidence is no longer available. Choose the conversation and time again.":"현재 근거에 접근할 수 없습니다. 대화와 기간을 다시 선택하세요.",
 "Pilot sign-in failed. Check the account details and try again.":"로그인에 실패했습니다. 계정 정보를 확인하고 다시 시도하세요.",
 "Local evidence was cleared, but server sign-out could not be confirmed. Retry sign-out before another user signs in.":"화면의 근거는 지웠지만 서버 로그아웃을 확인하지 못했습니다. 다른 계정으로 로그인하기 전에 로그아웃을 다시 시도하세요.",
 "Server sign-out remains unconfirmed. Try again before another user signs in.":"서버 로그아웃을 확인하지 못했습니다. 다시 시도하세요.",
 "Sign-in is unavailable.":"로그인할 수 없습니다.",
 "Choose a time to load the current Moonphase.":"기간을 선택하여 월상을 확인하세요.",
 "Choose an available conversation and time first.":"먼저 대화와 기간을 선택하세요.",
 "Choose a current conversation and time before requesting cell evidence.":"셀 근거를 확인하려면 대화와 기간을 먼저 선택하세요.",
 "The current selection changed. Choose a conversation and time again.":"선택 범위가 변경되었습니다. 대화와 기간을 다시 선택하세요.",
 "Loading the current Moonphase…":"현재 월상을 불러오는 중…",
 "Projecting the selected conversation and period…":"선택한 대화와 기간을 분석하는 중…",
 "Projection period changed. Project again to view the current Moonphase.":"기간이 변경되었습니다. 월상을 다시 표시하세요.",
 "End date must be the same as or later than start date.":"종료일은 시작일과 같거나 이후여야 합니다.",
 "Approved fixed-slot geometry is unavailable.":"전체 셀 좌표를 확인할 수 없습니다.",
 "Animal detail is unavailable.":"개인화 설명을 불러올 수 없습니다.",
 "Import progress is unavailable.":"등록 진행 상황을 확인할 수 없습니다.",
 "Partial Moonphase is unavailable.":"중간 월상을 불러올 수 없습니다.",
 "The selected conversation or period is unavailable.":"선택한 대화 또는 기간을 확인할 수 없습니다."
};
export function messageKo(text){
 if(!text)return "";
 if(messages[text])return messages[text];
 const loaded=/^Current Moonphase loaded · (\d+) active cells\.$/.exec(text);
 if(loaded)return "현재 월상 · "+loaded[1]+"개 점등 셀";
 return /[가-힣]/.test(text)?text:"요청을 처리할 수 없습니다. 잠시 후 다시 시도하세요.";
}
