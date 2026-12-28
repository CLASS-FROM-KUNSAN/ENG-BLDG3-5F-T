/* 추가 인증 창 — 서버 PC 전용 설정을 바꿀 때만. 메일 토큰 + 패스키(없으면 이 PC 가 발급한 인증서) + 인증 앱 코드.
   인증서 파일과 그 비밀번호는 이 브라우저 안에서만 쓰고 보내지 않음. 서버에는 이번 변경에 대한 서명만 감 */
"use strict";
const unb64=t=>Uint8Array.from(atob(t),c=>c.charCodeAt(0));
/* 파일 + 비밀번호 → 서명 열쇠. 틀리면 사람이 읽을 글을 던짐 */
async function openCert(file,pass,want){
  let d;try{d=JSON.parse(await file.text())}catch{throw "인증서 파일이 아닙니다. sync-note 로 시작하는 .cert.json 파일을 고르세요."}
  if(!d||d.format!=="sync-note-cert-v1"||!(d.iter>=1000&&d.iter<=5e6))throw "인증서 파일이 아닙니다. sync-note 로 시작하는 .cert.json 파일을 고르세요.";
  if(want&&d.id!==want)throw "다른 PC의 인증서이거나, 새로 발급하기 전의 파일입니다. 가장 최근에 발급한 파일을 고르세요.";
  const s=crypto.subtle,k=await s.importKey("raw",new TextEncoder().encode(pass),"PBKDF2",false,["deriveKey"]);
  const a=await s.deriveKey({name:"PBKDF2",hash:"SHA-256",salt:unb64(d.salt),iterations:d.iter},k,{name:"AES-GCM",length:256},false,["decrypt"]);
  let der;try{der=await s.decrypt({name:"AES-GCM",iv:unb64(d.iv)},a,unb64(d.key))}catch{throw "인증서 비밀번호가 맞지 않습니다."}
  return s.importKey("pkcs8",der,{name:"ECDSA",namedCurve:"P-256"},false,["sign"]);
}
const signWith=async(key,text)=>btoa(String.fromCharCode(...new Uint8Array(await crypto.subtle.sign({name:"ECDSA",hash:"SHA-256"},key,new TextEncoder().encode(text)))));

/* 셋이 모두 맞으면 true, 닫으면 false */
function askStrong(what,by,cert){
  const pk=!!by.passkey;
  return new Promise(done=>{
    const d=el("dialog"),f=el("div","dialog-body"),h=el("h2","","추가 인증"),n=el("p","note"),nt=el("span"),e=el("p","err"),a=el("div","dialog-acts"),
      again=el("button","btn btn-quiet","메일 다시 받기"),no=el("button","btn","취소"),go=el("button","btn btn-primary","저장");
    const cell=(id,label,set)=>{const b=el("div","field"),l=el("label","",label),i=el("input");i.id=id;l.htmlFor=id;Object.assign(i,set);b.append(l,i);f.append(b);return i};
    h.id="st-h";d.setAttribute("aria-labelledby","st-h");n.setAttribute("role","status");n.append(nt);e.setAttribute("role","alert");e.hidden=true;
    again.type=no.type=go.type="button";
    f.append(h,el("p","sub",`${what} 접속이나 보안에 관한 설정이 들어 있어 세 가지를 모두 확인합니다.`),n);
    const mail=cell("st-mail","메일로 받은 토큰 24자",{autocomplete:"off",autocapitalize:"none",spellcheck:false,maxLength:64,placeholder:"메일에서 복사해 붙여 넣기",className:"key"}),
      file=pk?el("input"):cell("st-file","이 PC의 인증서 파일(.cert.json)",{type:"file"}),
      pass=pk?el("input"):cell("st-pass","인증서 비밀번호",{type:"password",autocomplete:"off"}),
      code=cell("st-code","인증 앱 6자리 코드",{inputMode:"numeric",autocomplete:"one-time-code",maxLength:7,className:"key"});
    f.append(el("p","sub",pk?"저장을 누르면 이 기기가 패스키로 한 번 더 확인합니다.":"인증서 파일과 비밀번호는 이 기기 밖으로 나가지 않습니다."));
    a.append(e,again,no,go);f.append(a);d.append(f);document.body.append(d);
    let ok=false,chal="",key=null;
    const say=t=>{e.textContent=t;e.hidden=!t},note=(tone,t)=>{n.dataset.tone=tone;nt.textContent=t};
    const send=async()=>{
      say("");again.disabled=true;note("info","확인 메일을 보내는 중…");
      const r=await call("/api/strong/mail",{});again.disabled=false;
      if(!r.ok){note("bad",failText(r));return}
      chal=r.data.challenge;mail.value="";
      note("ok",`${r.data.to} 로 보냈습니다. 메일에 적힌 바뀌는 내용이 맞는지 보고, 확인값이 ${r.data.check} 인지 확인하세요. ${Math.ceil(r.data.expires_in/60)}분 안에 넣으세요.`);mail.focus();
    };
    const submit=async()=>{
      if(go.disabled)return;say("");
      if(!chal){say("메일 토큰을 먼저 받으세요.");return}
      for(const [i,t] of [[mail,"메일로 받은 토큰을 붙여 넣으세요."],...(key||pk?[]:[[file,"인증서 파일을 고르세요."],[pass,"인증서 비밀번호를 입력하세요."]]),[code,"인증 앱 코드를 입력하세요."]])if(!i.value.trim()){say(t);i.focus();return}
      const token=mail.value.replace(/\s+/g,"");if(token.length!==24){say(`토큰은 24자인데 ${token.length}자가 들어 있습니다. 메일에서 전체를 다시 복사하세요.`);mail.focus();return}
      go.disabled=true;go.textContent="확인 중…";
      try{
        let more;
        if(pk){const p=await passkey.ask("/api/passkey/start",{for:"strong"});if(!p.ok){say(failText(p));return}more={passkey:p.proof}}
        else{if(!key)key=await openCert(file.files[0],pass.value,cert);more={sig:await signWith(key,chal)}}
        const r=await call("/api/strong",{mail:token,code:code.value.trim(),...more});
        if(r.ok){ok=true;showApproval(r.data.approved);d.close();return}
        code.value="";if(r.error==="strong_wrong"&&r.data.what==="mail")mail.value="";if(r.error==="strong_wrong"&&r.data.what==="cert")key=null;
        if(r.error==="strong_expired")chal="";
        say(r.error==="totp"||r.error==="strong_wrong"?r.message:failText(r));
      }catch(x){say(typeof x==="string"?x:"인증서를 읽지 못했습니다. 파일이 온전한지 확인하세요.")}
      finally{go.disabled=false;go.textContent="저장"}
    };
    file.addEventListener("change",()=>key=null);pass.addEventListener("input",()=>key=null);
    again.addEventListener("click",send);go.addEventListener("click",submit);no.addEventListener("click",()=>d.close());
    d.addEventListener("keydown",x=>{if(x.key==="Enter"&&x.target.tagName==="INPUT"&&x.target!==file){x.preventDefault();submit()}});
    d.addEventListener("close",()=>{pass.value="";key=null;d.remove();done(ok)});
    d.showModal();
    if(!globalThis.isSecureContext||!globalThis.crypto||!crypto.subtle){note("bad",(pk?"패스키는":"인증서는")+" https 로 연 화면에서만 쓸 수 있습니다. https 주소로 다시 들어오세요.");again.disabled=go.disabled=true;return}
    send();
  });
}
