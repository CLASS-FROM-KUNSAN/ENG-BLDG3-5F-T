/* 서버 계약
   GET  /api/gate          -> 상태
   POST /api/gate/student  {id, password}   -> 상태 | 401 wrong {left} | 423 limited {retry_after} | 503 not_configured
   POST /api/gate/pc       {user, password} -> 상태 | 401 wrong {left} | 423 limited {retry_after}
   POST /api/gate/totp     {code} 또는 {passkey} -> 상태 | 422 totp {left} | 423 limited {retry_after}   (경보 중에만)
   POST /api/gate/quick    {passkey} 또는 {code} -> 상태 | 409 quick_off      학번·PC 계정 건너뛰기(문제는 /api/gate/passkey)
   추가 확인(처음 보는 기기 · 비정상 접속 · 경보. 상태의 extra = {at, why, off}). 앞의 것을 맞혀야 다음을 물음
   POST /api/gate/owner {mail} · server {name,os,version} · mail {} 보내기, {token} 확인 · report {} 올리기, {token} 확인
   POST /api/gate/logout   -> 상태
   상태 = {server, step:"device"|"student"|"pc"|"extra"|"totp"|"done", device:{ok,name,ip,reason}, student, pc_user}
   reason = "not_tailnet" | "unknown_device" | "tailscale_down" | "blocked"
   실패의 모양과 문구는 net.js · errors.py
   단계 판단은 서버 세션이 합니다. 이 화면을 고쳐도 문은 열리지 않아야 합니다. */
"use strict";
const $=s=>document.querySelector(s), EXTRA=["owner","server","mail","report"], IDS=["device","student","pc",...EXTRA,"totp"];
const REASON={
  not_tailnet:"Tailscale 망 밖에서 들어온 접속입니다. 이 기기에서 Tailscale을 켜고 다시 확인하세요.",
  unknown_device:"이 기기가 서버의 Tailscale 기기 목록에 없습니다. 서버와 같은 계정으로 로그인했는지 확인하세요.",
  tailscale_down:"서버 PC의 Tailscale이 꺼져 있거나 로그아웃되어 기기를 확인할 수 없습니다. 서버 PC에서 Tailscale을 켜세요.",
  blocked:"이 기기는 관리 서버에서 차단됐습니다. 다른 기기에서 인증 앱 코드로 차단을 풀 수 있습니다."};
function card(id,state,mark){const e=$("#g-"+id);e.dataset.state=state;e.querySelector(".badge").textContent=mark;return e}
/* 서버에 닿지 못함 · 본체가 꺼짐 등: 기기 탓으로 보이지 않게 단계를 감추고 이유만. 풀릴 수 있는 것은 10초마다 다시 */
let again=0;
function fail(r){
  $("#gates").hidden=$("#home").hidden=$("#quick").hidden=$("#extra-off").hidden=true;$("#server").textContent="연결할 수 없음";
  $("#down-title").textContent=r.title;$("#down-msg").textContent=r.message;$("#down").hidden=false;
  clearTimeout(again);if(r.retry)again=setTimeout(load,10000);
}
function render(s){
  const x=s.extra,at=x?x.at:s.step,in_=s.step==="done",d=s.device||{},bad=!d.ok,a=s.alarm||{},qk=s.quick||{};
  /* 보일 단계만 세어 번호를 매김. 추가 확인과 인증 앱은 물을 때만 나옴 */
  if(x)extra=true;else if(at==="device"||at==="student")extra=false;
  const show=IDS.filter(id=>EXTRA.includes(id)?extra:id!=="totp"||at==="totp"),n=in_?show.length:Math.max(0,show.indexOf(at));
  $("#down").hidden=true;clearTimeout(again);
  $("#gates").hidden=in_; $("#home").hidden=!in_;
  $("#server").textContent=s.server?(in_?s.server+"에 연결됨":s.server+"에 접속합니다"):"접속하려면 확인이 필요합니다";
  IDS.forEach(id=>$("#g-"+id).hidden=!show.includes(id));
  show.forEach((id,i)=>card(id,i<n?"done":i===n?(i===0&&bad?"failed":"next"):"todo",i<n?"✓":i===0&&bad?"!":String(i+1)));
  const ds=$("#g-device .step-sum"); ds.replaceChildren();
  if(d.ok){const b=document.createElement("b"),t=document.createElement("span");b.textContent=d.name;t.textContent=d.ip;t.className="num";ds.append(b,t)}
  else ds.textContent=d.ip?d.ip:"확인 실패";
  $("#device-fail").hidden=!bad; if(bad)$("#device-msg").textContent=REASON[d.reason]||`이 기기를 확인하지 못했습니다(이유: ${d.reason||"알 수 없음"}). 잠시 뒤 다시 확인하세요.`;
  $("#g-student .step-sum").textContent=s.student||""; $("#g-pc .step-sum").textContent="";
  const last=at==="totp";
  for(const id of ["student","pc",...EXTRA])$("#f-"+id).hidden=at!==id||!!(x&&x.off);
  $("#extra-off").hidden=!(x&&x.off);if(x){$("#extra-off span").textContent=x.off?`추가 확인을 할 수 없어 접속을 막았습니다. ${x.off}`:"";$("#extra-why").textContent=`한 번 더 확인합니다. ${x.why.join(". ")}.`}
  $("#quick").hidden=in_||!qk.passkey&&!qk.code||last&&a.passkey;$("#q-pk").hidden=!qk.passkey;$("#f-quick").hidden=!qk.code;
  $("#f-totp").hidden=!last||!a.totp||a.passkey; $("#totp-none").hidden=!last||!!a.totp||a.passkey; $("#pk-gate").hidden=!last||!a.passkey; $("#last-name").textContent=a.passkey?"패스키":"인증 앱";
  if(last)$("#totp-why").textContent=$("#pk-why").textContent=`비정상 접속이 의심되어 한 번 더 확인합니다. 이유: ${a.why}`;
  $("#who").textContent=in_?[s.pc_user,d.name].filter(Boolean).join(" · "):"";
  if(in_)$("#expired").hidden=true;
  const first={student:"#sid",pc:"#pcu",owner:"#xo",server:"#xn",mail:"#xm-send",report:"#xr-send",totp:a.passkey?"#pk-go":"#tcode"}[at];
  if(first&&!(at==="student"&&qk.passkey))$(first).focus(); if(in_)$("#home a").focus({preventScroll:true});
}
async function load(){
  $("#retry").disabled=$("#down-retry").disabled=true;
  const r=await net.api("/api/gate");$("#retry").disabled=$("#down-retry").disabled=false;
  if(r.ok){render(r.data);if(r.data.ended)ended(r.data.ended)}else fail(r);
}
let extra=false;
const timers={};
function wire(id,path,read){
  const f=$(id),err=f.querySelector(".err"),go=f.querySelector("[type=submit]"),label=go.textContent,inputs=[...f.querySelectorAll("input")],pw=inputs[1]||inputs[0];
  const say=t=>{err.textContent=t;err.hidden=!t};
  const mark=v=>inputs.forEach(i=>v?i.setAttribute("aria-invalid","true"):i.removeAttribute("aria-invalid"));
  function lock(sec){
    clearInterval(timers[id]); const end=Date.now()+sec*1000; go.disabled=true; go.textContent="잠김";
    const tick=()=>{const k=Math.ceil((end-Date.now())/1000);
      if(k<=0){clearInterval(timers[id]);go.disabled=false;go.textContent=label;say("");mark(false);return}
      const m=Math.floor(k/60),x=String(k%60).padStart(2,"0");
      say(`여러 번 틀려 잠겼습니다. ${m}:${x} 뒤에 다시 시도하거나, 서버 PC에서 scripts\\admin_unlock.bat을 실행해 푸세요.`)};
    tick(); timers[id]=setInterval(tick,1000); err.setAttribute("aria-live","off");
  }
  f.addEventListener("submit",async e=>{
    e.preventDefault(); if(go.disabled)return;
    const empty=inputs.find(i=>i.required&&!i.value.trim());
    if(empty){mark(false);empty.setAttribute("aria-invalid","true");say(id==="#f-totp"||id==="#f-quick"?"6자리 코드를 입력하세요.":/^#f-(owner|server|mail|report)$/.test(id)?"빈 칸을 채우세요.":empty===pw?"비밀번호를 입력하세요.":id==="#f-student"?"학번을 입력하세요.":"사용자명을 입력하세요.");empty.focus();return}
    say("");mark(false);go.disabled=true;go.textContent="확인 중…";
    const r=await net.api(path,read(inputs));
    go.disabled=false;go.textContent=label;if(id!=="#f-owner"&&id!=="#f-server")pw.value="";
    if(r.ok){inputs[0].value="";render(r.data)}
    else if(r.error==="wrong"||r.error==="totp"){mark(true);say(r.message);pw.focus()}
    else if(r.error==="limited")lock(r.data.retry_after||300);
    else if(["device","order","no_totp","quick_off","extra_off"].includes(r.error))load();
    else say(net.say(r));
  });
}
wire("#f-student","/api/gate/student",i=>({id:i[0].value.trim(),password:i[1].value}));
wire("#f-pc","/api/gate/pc",i=>({user:i[0].value.trim(),password:i[1].value}));
wire("#f-totp","/api/gate/totp",i=>({code:i[0].value.trim()}));
wire("#f-quick","/api/gate/quick",i=>({code:i[0].value.trim()}));
wire("#f-owner","/api/gate/owner",i=>({mail:i[0].value.trim()}));
wire("#f-server","/api/gate/server",i=>({name:i[0].value.trim(),os:i[1].value.trim(),version:i[2].value.trim()}));
/* 토큰 두 가지: 보내기는 누를 때만. 확인은 wire 가 함 */
for(const [id,path,done] of [["xm","mail",r=>`${r.to} 로 보냈습니다. ${Math.ceil(r.expires_in/60)}분 안에 넣으세요.`],["xr","report",r=>{const a=$("#xr-link");a.href=r.url;a.hidden=false;return `올렸습니다. 저장소 관리자만 볼 수 있습니다. ${Math.ceil(r.expires_in/60)}분 안에 넣으세요.`}]]){
  wire("#f-"+path,"/api/gate/"+path,i=>({token:i[0].value.replace(/\s+/g,"")}));
  const b=$(`#${id}-send`),out=$(`#${id}-sent`);
  b.addEventListener("click",async()=>{b.disabled=true;out.hidden=false;out.textContent="보내는 중…";const r=await net.api("/api/gate/"+path,{});b.disabled=false;
    if(r.ok){out.textContent=done(r.data);$(`#${id}-token`).focus()}else if(r.error==="order"||r.error==="extra_off")load();else out.textContent=net.say(r)});
}
$("#q-pk").addEventListener("click",async()=>{const b=$("#q-pk"),e=$("#q-err");e.hidden=true;b.disabled=true;
  let r=await passkey.ask("/api/gate/passkey",{});if(r.ok)r=await net.api("/api/gate/quick",{passkey:r.proof});b.disabled=false;
  if(r.ok)render(r.data);else if(r.error==="device"||r.error==="order")load();else{e.textContent=net.say(r);e.hidden=false}});
$("#totp-retry").addEventListener("click",load);
$("#pk-go").addEventListener("click",async()=>{const b=$("#pk-go"),e=$("#pk-err");e.hidden=true;b.disabled=true;
  let r=await passkey.ask("/api/gate/passkey",{});if(r.ok)r=await net.api("/api/gate/totp",{passkey:r.proof});b.disabled=false;
  if(r.ok)render(r.data);else if(r.error==="device"||r.error==="order")load();else{e.textContent=net.say(r);e.hidden=false}});
document.querySelectorAll("[data-pw]").forEach(b=>b.addEventListener("click",()=>{
  const i=b.previousElementSibling,on=i.type==="password";i.type=on?"text":"password";b.textContent=on?"숨김":"표시";b.setAttribute("aria-label",on?"비밀번호 숨김":"비밀번호 표시");i.focus()}));
$("#retry").addEventListener("click",load);$("#down-retry").addEventListener("click",load);
$("#logout").addEventListener("click",async()=>{const r=await net.api("/api/gate/logout",{});if(r.ok)render(r.data);else fail(r)});
/* 관리 화면에서 401 로 돌아왔으면 왜 처음부터인지 알려 줌(common.js 가 표시를 남김) */
const ENDED=new Map([["logout","로그아웃한 접속입니다. 다시 확인하세요."],
  ["dropped","서버 PC나 다른 기기에서 이 접속을 끊었습니다. 다시 확인하세요."],
  ["expired","오래 쓰지 않아 접속이 끝났습니다. 다시 확인하세요."],
  ["moved","이 접속의 쿠키가 다른 주소에서 쓰여 접속을 끝냈습니다. 직접 한 것이 아니면 서버 PC에서 활동 기록을 확인하세요."]]);
const ended=why=>{if(ENDED.has(why))$("#expired-why").textContent=ENDED.get(why);$("#expired").hidden=false};
const gone=new URLSearchParams(location.search).get("expired");
if(gone!==null){ended(gone);history.replaceState(null,"","/")}
try{const why=sessionStorage.getItem("expired");if(why)ended(why);sessionStorage.removeItem("expired")}catch{/* 저장소를 못 쓰는 브라우저 */}
load();
