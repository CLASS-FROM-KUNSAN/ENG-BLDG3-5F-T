/* 모든 화면의 요청은 여기로만. 실패는 한 모양: {ok:false,status,error,title,message,retry,data}
   서버가 아는 오류의 문구는 서버(errors.py)가 줌. 여기에는 서버에 닿지 못했을 때의 것만 있음 */
"use strict";
const net=(()=>{
const LOCAL={
  offline:["서버에 연결할 수 없습니다","서버 PC가 켜져 있는지, 이 기기의 Tailscale이 연결되어 있는지 확인하세요.",true],
  slow:["서버의 답이 늦습니다","요청이 처리됐을 수도 있습니다. 화면을 다시 읽어 확인하세요.",true],
  bad_reply:["서버의 답을 읽을 수 없습니다","화면을 새로 고치세요. 계속 나오면 서버 PC의 관리 서버를 다시 켜세요.",true]};
const local=(error,status=0)=>({ok:false,status,error,title:LOCAL[error][0],message:LOCAL[error][1],retry:LOCAL[error][2],data:{error}});
const never=()=>new Promise(()=>{});
/* 저장하지 않은 것이 있으면 다른 화면으로 보내지 않음. 화면이 바꿔 끼움 */
const self={hold:()=>false};
const send=async(path,sec,more,all=[])=>{
  const c=new AbortController(),t=setTimeout(()=>c.abort(),sec*1000);
  all.push(c);
  try{const r=await fetch(path,{cache:"no-store",signal:c.signal,...more});return {r,text:await r.text()}}
  catch{return {why:c.signal.aborted?"slow":"offline"}}finally{clearTimeout(t)}
};
/* 읽기가 막혔을 때: 여러 개를 한꺼번에 보내 먼저 온 것을 씀. 와이파이에서 LTE 로 바뀌면 붙어 있던 연결 몇 개가 답 없이 멈추는데,
   하나씩 다시 보내면 브라우저가 멈춘 연결을 차례로 집음. 쓰기는 두 번 실행될 수 있어 다시 보내지 않음 */
const race=(path,sec)=>new Promise(ok=>{
  const all=[];let left=5;
  for(let i=left;i;i--)send(path,sec,{},all).then(g=>{if(!g.why){ok(g);all.forEach(c=>c.abort())}else if(!--left)ok(g)});
});
self.api=async(path,body)=>{
  let got=await send(path,body===undefined?5:190,body===undefined?{}:{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
  if(got.why&&body===undefined){await new Promise(ok=>setTimeout(ok,300));got=await race(path,20)}
  if(got.why)return local(got.why);
  const {r,text}=got;
  let d;try{d=JSON.parse(text)}catch{/* 아래에서 */}
  if(!d||typeof d!=="object"||Array.isArray(d)||(!r.ok&&!(d.error&&d.message)))return local("bad_reply",r.status);
  if(r.ok)return {ok:true,status:r.status,data:d};
  const out={ok:false,status:r.status,error:d.error,title:d.title||"",message:d.message,retry:!!d.retry,data:d};
  if(d.error==="gate"){
    if(self.hold())return {...out,message:"저장하지 않았습니다. 고친 내용은 이 화면에 남아 있습니다. 새 탭에서 관리 서버에 다시 접속한 뒤 여기서 저장하세요."};
    try{sessionStorage.setItem("expired",d.ended||"1")}catch{/* 안내만 빠짐 */}
    if(location.pathname==="/")location.reload();else location.href="/";return never()}
  if(d.error==="lockdown"&&!self.hold())return self.locked();
  return out;
};
/* 잠김: 관리 서버가 내려가고 그 자리에 안내판(notice.py)이 뜰 때까지 기다렸다가 새로 고침. 바로 고치면 '연결할 수 없음' 이 뜸 */
self.locked=async()=>{
  const m=document.createElement("main"),p=document.createElement("p");p.setAttribute("role","status");
  p.textContent="관리 서버를 잠갔습니다. 안내 화면으로 바꾸는 중입니다…";m.append(p);document.body.replaceChildren(m);
  for(let i=0;i<40;i++){
    await new Promise(ok=>setTimeout(ok,1000));
    try{const r=await fetch("/",{cache:"no-store",redirect:"manual"});if(r.headers.get("X-Sync-Note")==="notice")break}catch{/* 아직 */}
  }
  location.reload();return never()};
self.say=r=>[r.title,r.message].filter(Boolean).join(". ");
/* 화면 코드가 멈춤(버그, 파일을 못 받음). '읽는 중' 에 멈춰 있지 않게 맨 위에 알림 */
self.crash=()=>{
  if(document.querySelector("#crash"))return;
  const n=document.createElement("div"),s=document.createElement("span"),b=document.createElement("button");
  n.id="crash";n.className="note";n.dataset.tone="bad";n.setAttribute("role","alert");s.textContent="화면에 문제가 생겨 멈췄습니다. 새로 고치세요. 계속 나오면 서버 PC의 관리 서버를 다시 켜세요.";
  b.type="button";b.className="btn";b.textContent="새로 고침";b.addEventListener("click",()=>location.reload());n.append(s,b);
  document.querySelector("main").prepend(n);
};
addEventListener("error",e=>{const t=e.target;              // 우리 파일의 오류만(브라우저 확장 것은 무시)
  if(t&&t!==window?t.tagName==="SCRIPT":!e.filename||e.filename.startsWith(location.origin))self.crash()},true);
addEventListener("unhandledrejection",self.crash);
return self;
})();
