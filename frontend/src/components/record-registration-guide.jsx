import React, { useState } from "react";

const providers = [
  {name:"ChatGPT", url:"https://help.openai.com/en/articles/7260999-how-do-i-export-my-chatgpt-history-and-data", instructions:"설정 → 데이터 제어 → 데이터 내보내기에서 내려받은 대화 기록을 준비하세요.", available:true},
  {name:"Claude", url:"https://support.claude.com/en/articles/9450526-export-your-claude-data", instructions:"계정 설정의 데이터 내보내기 안내를 확인하세요.", available:false},
  {name:"Gemini", url:"https://support.google.com/gemini/answer/16920332", instructions:"Google Takeout에서 Gemini Apps 활동 내보내기 안내를 확인하세요.", available:false},
];

export default function RecordRegistrationGuide() {
  const [provider,setProvider]=useState(null);
  return <section className="registration-guide" aria-labelledby="account-dialog-title">
    {!provider ? <>
      <p className="registration-step">01 / 02 · 서비스 선택</p><p>현재는 직접 파일 등록을 지원하지 않습니다. 먼저 이용 중인 서비스의 기록 준비 방법을 확인하세요.</p>
      <div className="registration-providers">{providers.map(item=><button className="button button-secondary" type="button" key={item.name} onClick={()=>setProvider(item)}>{item.name}<span className="registration-provider-note">{item.available?"준비 방법":"지원 준비 중"}</span></button>)}</div>
    </> : <>
      <p className="registration-step">02 / 02 · 기록 준비</p><h3>{provider.name}</h3><p>{provider.instructions}</p>
      <a className="welcome-entry-link" href={provider.url} target="_blank" rel="noreferrer">공식 내보내기 안내</a>
      {!provider.available && <p className="settings-note">이 서비스의 파일 등록은 지원 준비 중입니다.</p>}
      <details><summary>기록 등록 전 데이터 안내</summary><p>현재 로컬 파일럿은 운영자를 통해 허용된 대화만 등록합니다. 실제 베타 개시 후 처리 목적, 범위, 종료일과 자동 삭제 정책을 안내하고 동의를 받기 전에는 파일을 전송하지 않습니다.</p></details>
      <p className="settings-note">현재 파일럿에서는 직접 등록이 열려 있지 않습니다. 이 화면에서는 파일을 선택하거나 전송하지 않습니다.</p>
      <button type="button" className="button button-secondary" onClick={()=>setProvider(null)}>서비스 다시 선택</button><a className="welcome-entry-link" href="#account-app">계정으로 돌아가기</a>
    </>}
  </section>;
}
