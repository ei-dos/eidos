// No user name, account identifiers, record metadata, query or source text.
export function diagnosticText({screen,version,viewport}) {
  const views={moonphase:"EIDOS",moon:"Lumen",journey:"Moonphase"};
  return ["EIDOS 환경 정보", "화면: "+(views[screen]||"Account"),
    "빌드: "+(version||"미확인"),"화면 크기: "+viewport].join("\n");
}

