/* GET /api/alfred?since=N[&poll] · POST /api/alfred/run {action,opts} · POST /api/alfred/stop */
"use strict";
let S=null,seq=0,timer=0,lost=false,turn=0;
const WHAT={login:"서버 PC에서 로그인 창을 열고 세션을 새로 저장합니다.",secret:"카메라 세션과 고른 계정·카메라를 GitHub 시크릿으로 보내고, 서버 PC의 Alfred 전용 브라우저를 지웁니다.",
  cloud:"클라우드에서 녹화하고 결과를 릴리스에 올립니다.",upload:"쌓인 녹화 조각을 릴리스에 올립니다.",pick:"고른 계정과 카메라를 서버 PC의 config.toml과 세션에 적습니다.",detect_on:"서버 PC에서 정해 둔 프로그램이 열리면 다시 자동으로 녹화합니다."};
const btn=a=>$(`[data-act=${a}]`);
const WORD={todo:"대기",next:"다음 할 일",running:"실행 중",done:"완료",failed:"실패"},MARK={running:"…",done:"✓",failed:"!"};
let flipping=false,focus=null,open=new Set(),shownAt=0;
const clock=s=>`${Math.floor(s/60)}:${String(s%60).padStart(2,"0")}`;
const stateOf=n=>S.running&&S.running_step===n?"running":S.failed===n?"failed":S.done.includes(n)?"done":S.next===n?"next":"todo";
/* 버튼이 꺼진 이유. 없으면 빈 글자 */
function why(a){
  if(S.running)return `${S.running} 작업이 끝나면 실행할 수 있습니다.`;
  if(a==="verify"&&!S.session)return "1단계에서 세션을 먼저 저장하세요.";
  if(a==="verify"&&!S.expect_ready)return "위에서 카메라를 고르고 적용하세요.";
  if(a==="secret"&&!S.verified)return "2단계 점검을 통과해야 올릴 수 있습니다.";
  return "";
}
function draw(){
  const s=S,run=!!s.running,dry=$("#dry").checked;
  $("#server").textContent=[s.server,s.repo].filter(Boolean).join(" · ");
  status(run?"실행 중":"대기 중",run?"warn":"ok");
  const e=$("#sess"),say=(tone,x)=>{e.dataset.tone=tone;e.firstElementChild.textContent=x};
  if(!s.session)say("bad","세션 없음. 1단계부터 시작하세요.");
  else if(s.failed===2)say("bad","세션이 있지만 점검에 실패했습니다. 아래 로그를 확인하세요.");
  else if(s.verified)say("ok","세션 있음. 점검을 통과했습니다.");
  else say("warn","세션 있음. 2단계에서 점검하세요.");
  // 지금 볼 단계만 펼침. 사용자가 펼친 것은 단계가 넘어갈 때까지 유지
  const now=run?s.running_step:s.failed||s.next;
  if(now!==focus){focus=now;open=new Set(now?[now]:[])}
  for(let n=1;n<5;n++){
    const st=stateOf(n),c=$("#s"+n),b=c.querySelector("[data-act]"),w=why(b.dataset.act);
    c.dataset.state=st;c.querySelector(".badge").textContent=MARK[st]||n;
    c.querySelector(".step-sum").textContent=WORD[st]+(st==="running"?` ${clock(s.elapsed+Math.round((Date.now()-shownAt)/1000))}`:"");
    c.querySelector(".step-head").setAttribute("aria-expanded",String(open.has(n)));$("#b"+n).hidden=!open.has(n);
    b.disabled=!!w;b.className="btn"+(st==="next"||st==="failed"?" btn-primary":"");
    $("#why"+n).textContent=w;$("#why"+n).hidden=!w||st==="running";
  }
  const up=btn("upload");btn("doctor").disabled=up.disabled=run;
  btn("cloud").textContent=dry?"시험 녹화 실행":"녹화하고 업로드";up.textContent=dry?"조각 업로드 (시험)":"조각 업로드 (실제)";
  up.className="btn"+(dry?"":" btn-warn");if(!dry)btn("cloud").className="btn btn-warn";
  $("#cloud-tag").hidden=dry;$("#cloud-desc").textContent=dry?"녹화만 해 보고 업로드하지 않습니다.":"녹화한 뒤 릴리스에 올립니다.";
  $("#stop").disabled=!run;
  drawPick(run);
  const sw=$("#detect");sw.checked=s.detect_off;sw.disabled=flipping||!s.watch_on;
  $("#detect-text").textContent=!s.watch_on?"설정(config.toml)의 recording.triggers.watch 가 꺼져 있어 감지 녹화를 하지 않습니다.":s.detect_off?`차단 중입니다. 풀 때까지 프로그램이 열려도 녹화하지 않습니다. 시간표 녹화와 수동 녹화는 그대로입니다.`:"서버 PC에서 정해 둔 프로그램(Zoom, Chrome 등)이 열리면 자동으로 녹화합니다. 차단하면 감지로 시작한 녹화도 저장하고 끝냅니다.";
  $("#forget").disabled=run||!s.own.length;
  $("#own").textContent=s.own.length?`서버 PC에 남아 있습니다(${s.own.join(", ")}). 그 안에 Google 로그인이 있습니다. 시크릿으로 올리면 자동으로 지워집니다.`:"없습니다. 평소 브라우저에서 로그인을 가져오지 못했을 때만 만들어집니다.";
}
/* 카메라 고르기. 목록이 바뀔 때만 다시 그림(고르는 중에 되돌아가지 않게). 값은 열쇠뿐, 진짜 ID 는 서버에만 있음 */
let picked="";
function drawPick(run){
  const p=S.pick,A=$("#pick-acc"),K=$("#pick-cam"),sign=JSON.stringify([p.accounts,p.cameras,p.account,p.camera]);
  const fill=(e,rows,now,none)=>{e.replaceChildren(...[...(now?[]:[["",none]]),...rows.map(r=>[r.key,r.text])].map(([v,t])=>{const o=el("option","",t);o.value=v;return o}));e.value=now};
  if(sign!==picked){picked=sign;fill(A,p.accounts,p.account||(p.accounts[0]||{}).key||"","계정 없음");fill(K,p.cameras,p.camera||(p.cameras.length===1?p.cameras[0].key:""),p.cameras.length?"카메라를 고르세요":"목록 없음")}
  A.disabled=run||!p.accounts.length;K.disabled=run||!p.cameras.length;$("#cams").disabled=run||!S.session;
  const same=p.applied&&A.value===p.account&&K.value===p.camera;
  $("#pick").disabled=run||!A.value||!K.value||same;$("#pick").className="btn"+(!same&&S.session&&!run&&K.value?" btn-primary":"");
  if($("#pick").matches(".btn-primary"))btn("verify").className="btn";          // 다음 할 일은 하나만
  $("#pick-text").textContent=!S.session?"1단계에서 세션을 저장하면 카메라 목록을 자동으로 읽어 옵니다.":!p.read?"아직 카메라 목록이 없습니다. 목록 다시 읽기를 누르세요.":!p.cameras.length?"이 계정에 카메라가 없습니다. 휴대폰의 Alfred 앱이 같은 계정으로 켜져 있는지 확인하세요.":same?"적용돼 있습니다. 클라우드 녹화는 이 카메라만 띄웁니다.":p.old?"예전에 적은 기기 값은 카메라가 아니라 브라우저의 ID입니다. 카메라를 다시 고르고 적용하세요.":"녹화할 카메라를 고르고 적용하세요.";
}
for(const i of ["#pick-acc","#pick-cam"])$(i).addEventListener("change",()=>S&&draw());
$("#cams").addEventListener("click",()=>run("cameras"));
$("#pick").addEventListener("click",()=>run("pick"));
/* 되돌릴 수 없는 일을 하기 전에 한 번 더 물음 */
function sure(title,text,label,go){
  const d=el("dialog"),f=el("div","dialog-body"),h=el("h2","",title),a=el("div","dialog-acts"),no=el("button","btn","취소"),yes=el("button","btn btn-danger",label);
  h.id="sure-h";d.setAttribute("aria-labelledby",h.id);no.type=yes.type="button";a.append(no,yes);f.append(h,el("p","sub",text),a);d.append(f);document.body.append(d);
  no.addEventListener("click",()=>d.close());yes.addEventListener("click",()=>{d.close();go()});d.addEventListener("close",()=>d.remove());d.showModal();no.focus();
}
$("#forget").addEventListener("click",()=>sure("Alfred 전용 브라우저 삭제","서버 PC에 있는 전용 브라우저를 그 안의 로그인과 함께 지웁니다. 되돌릴 수 없습니다. 저장된 세션과 GitHub 시크릿은 그대로입니다. 다음 로그인 때는 그 PC 앞에서 직접 로그인해야 합니다.","삭제",()=>run("forget")));
document.querySelectorAll(".step-head").forEach((h,i)=>h.addEventListener("click",()=>{if(!S)return;const n=i+1;if(!open.delete(n))open.add(n);draw()}));
setInterval(()=>{if(S&&S.running)draw()},1000);
async function load(poll){
  clearTimeout(timer);
  const my=++turn,at=Date.now(),r=await call(`/api/alfred?since=${seq}${poll?"&poll":""}`);
  if(my!==turn)return;                    // 겹쳐 읽으면 로그가 두 번 붙고 반복 읽기가 계속 늘어남
  if(r.ok){
    if(poll&&r.data.seq<seq){seq=0;$("#log").textContent="";return load(false)}   // 서버가 다시 켜짐
    S=r.data;shownAt=Date.now();showApproval(S.approved);if(lost){lost=false;msg("")}
    if(S.log.length){const L=$("#log"),end=L.scrollHeight-L.scrollTop-L.clientHeight<40;L.append(S.log.join("\n")+"\n");if(end)L.scrollTop=L.scrollHeight}
    seq=S.seq;draw();
  }else{lost=true;msg(failText(r),["다시 연결",()=>load(false)]);status("연결 끊김","bad")}
  /* 느린 회선에서는 덜 자주 읽고, 화면이 가려진 동안은 읽지 않음 */
  if(!document.hidden)timer=setTimeout(()=>load(true),Math.max(S&&S.running?1500:8000,(Date.now()-at)*3));
}
document.addEventListener("visibilitychange",()=>{if(!document.hidden)load(true)});
const num=(id,lo,hi,name)=>{const v=Number($(id).value);if(!Number.isInteger(v)||v<lo||v>hi){msg(`${name}: ${lo}~${hi} 사이로 입력하세요.`);$(id).focus();return null}return v};
async function run(action){
  msg("");let opts={};
  if(action==="login"){const w=num("#wait",10,600,"로그인 대기");if(w===null)return;opts={browser:$("[name=browser]:checked").value,profile:$("#profile").value.trim()||"Default",wait:w,copy_profile:$("#copy").checked}}
  if(action==="cloud"){const m=num("#minutes",1,350,"녹화 길이");if(m===null)return;opts={minutes:m,dry_run:$("#dry").checked}}
  if(action==="pick")opts={account:$("#pick-acc").value,camera:$("#pick-cam").value};
  if(action==="upload")opts={dry_run:$("#dry").checked};
  const r=await guarded("/api/alfred/run",{action,opts},WHAT[action]);
  await load(false);if(r&&!r.ok)msg(failText(r));
}
document.querySelectorAll("[data-act]").forEach(b=>b.addEventListener("click",()=>run(b.dataset.act)));
$("#dry").addEventListener("change",()=>S&&draw());
$("#detect").addEventListener("change",async e=>{const off=e.target.checked;flipping=true;e.target.disabled=true;try{await run(off?"detect_off":"detect_on")}finally{flipping=false;if(S)draw()}});
$("#stop").addEventListener("click",async()=>{$("#stop").disabled=true;const r=await call("/api/alfred/stop",{});await load(false);if(!r.ok)msg("중지하지 못했습니다. "+failText(r))});
$("#copylog").addEventListener("click",async()=>{const L=$("#log"),b=$("#copylog");
  try{await navigator.clipboard.writeText(L.textContent);b.textContent="복사됨"}
  catch{getSelection().selectAllChildren(L);b.textContent=document.execCommand("copy")?"복사됨":"선택됨"}      // http 에는 clipboard 가 없음
  setTimeout(()=>b.textContent="복사",1500)});
document.addEventListener("visibilitychange",()=>{if(!document.hidden)load(true)});
load(false);
