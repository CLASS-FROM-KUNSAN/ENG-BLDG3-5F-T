/* GET /api/settings · POST /api/settings {base,changes,fill} · POST /api/settings/seen
   읽기·검사·쓰기는 서버(admin_server/settings.py). 서버 PC 의 설정 창과 같은 함수. 여기서는 고친 값만 모음 */
"use strict";
let C=null,F=new Map(),edits=new Map(),bad=new Map(),fill=false,open=new Set(),freed=new Set(),only=null,wait=0;
const eq=(a,b)=>JSON.stringify(a)===JSON.stringify(b);
const all=()=>[...F.values()];
const news=()=>all().filter(f=>f.new),changed=()=>all().filter(f=>f.changed),differs=()=>all().filter(f=>f.differs&&!f.changed);
const fills=()=>fill?all().filter(f=>f.fill&&!edits.has(f.key)):[];
const dirty=()=>!!C&&(edits.size>0||bad.size>0||fill);
net.hold=()=>dirty();
const show=v=>v===true?"켬":v===false?"끔":v===""||v===null||Array.isArray(v)&&!v.length?"비어 있음":Array.isArray(v)?v.join(", "):String(v);
const nowOf=f=>edits.has(f.key)?edits.get(f.key):f.value;
const tag=(text,tone)=>{const t=el("span","tag",text);t.dataset.tone=tone;return t};

/* 칸의 글자 → 값. 못 읽으면 undefined */
function parse(f,text){
  if(f.kind==="int"||f.kind==="float"){const t=text.trim(),n=Number(t);return t===""||!Number.isFinite(n)||f.kind==="int"&&!Number.isInteger(n)?undefined:n}
  if(f.kind!=="list")return text;
  const rows=text.split("\n").map(x=>x.trim()).filter(Boolean),like=(f.value&&f.value.length?f.value:f.example)||[];
  if(!like.length||typeof like[0]!=="number")return rows;
  const n=rows.map(Number);return n.every(Number.isFinite)?n:undefined;
}
function put(f,v){
  if(v===undefined){bad.set(f.key,1);edits.delete(f.key)}
  else{bad.delete(f.key);if(!f.new&&eq(v,f.value)||f.hidden&&!v.length)edits.delete(f.key);else edits.set(f.key,v)}
  count();
}
function editor(f,id,desc){
  const like=f.kind==="list"?[]:"",v=nowOf(f)??like;let i;
  if(f.kind==="bool"){i=el("input");i.type="checkbox";i.setAttribute("role","switch");i.checked=v;i.addEventListener("change",()=>{put(f,i.checked);desc()});const w=el("label","check switch"),s=el("span","",v?"켬":"끔");i.addEventListener("change",()=>s.textContent=i.checked?"켬":"끔");w.append(i,s);i.id=id;return w}
  if(f.choices.length){i=el("select");for(const c of [...new Set([...f.choices,v])]){const o=el("option","",c===""?"(비움)":String(c));o.value=JSON.stringify(c);i.append(o)}i.value=JSON.stringify(v);i.addEventListener("change",()=>{put(f,JSON.parse(i.value));desc()});i.id=id;const w=el("div","choose");w.append(i);return w}
  else{
    const many=f.kind==="list"||f.kind==="str"&&/\n/.test(String(v)+f.example);
    i=el(many?"textarea":"input");i.value=f.kind==="list"?v.join("\n"):String(v);
    if(many)i.rows=Math.min(8,Math.max(2,i.value.split("\n").length));
    else if(f.kind!=="str")i.inputMode=f.kind==="int"?"numeric":"decimal";
    i.autocomplete="off";i.spellcheck=false;
    i.addEventListener("input",()=>{const x=parse(f,i.value);put(f,x);i.toggleAttribute("aria-invalid",false);if(x===undefined)i.setAttribute("aria-invalid","true");desc()});
  }
  i.id=id;return i;
}
function row(f){
  const box=el("div","set"),head=el("div","set-head"),id="f-"+f.key,shut=!!f.lock&&!freed.has(f.key),name=el(shut?"b":"label","",f.title);
  if(!shut)name.htmlFor=id;
  head.append(name);
  if(f.new)head.append(tag("새 설정","info"));if(f.changed)head.append(tag("예시 값 바뀜","warn"));if(f.lock)head.append(tag(f.strong&&C.strong.ready?"추가 인증 필요":"서버 PC에서만","warn"));
  box.append(head,el("code","",f.key));
  const d=el("p","sub"),back=el("button","btn","예시 값으로");back.type="button";
  const desc=()=>{const v=nowOf(f),p=[];
    if(bad.has(f.key))p.push(f.kind==="int"?"정수로 적으세요.":"숫자로 적으세요.");
    else if(f.kind==="bool"&&(v?f.on:f.off))p.push((v?f.on:f.off)+".");
    if(f.lock&&!shut)p.push(f.lock+(f.hidden?" 지금 값은 보여 주지 않습니다. 비워 두면 그대로입니다.":""));
    if(f.kind==="list")p.push("한 줄에 하나씩 적습니다.");
    if(f.new)p.push(f.fill?"지금도 이 값으로 동작하고 있습니다.":shut?"":"추가하면 동작이 달라집니다. 확인하고 정하세요.");
    else if(f.changed)p.push(`예시가 ${show(f.was)}에서 ${show(f.example)}(으)로 바뀌었습니다. 내 값은 그대로입니다.`);
    else if(f.differs&&!f.hidden)p.push(`예시 값: ${show(f.example)}`);
    d.textContent=p.filter(Boolean).join(" ");d.hidden=!d.textContent;back.hidden=!!f.lock&&(shut||f.hidden)||f.new||!f.changed&&!f.differs||eq(v,f.example)&&!bad.has(f.key)};
  if(shut){box.append(el("p","sub pre",(f.hidden?"값은 서버 PC에서만 보입니다.":f.value===null?"":`지금 값: ${show(f.value)}.`)+` ${f.lock}`));
    if(f.strong&&C.strong.ready){const b=el("button","btn","고치기");b.type="button";b.addEventListener("click",()=>{freed.add(f.key);const r=row(f);box.replaceWith(r);const i=r.querySelector("input,textarea,select");if(i)i.focus()});box.append(b)}
    else if(f.strong)box.append(el("p","sub",C.strong.why))}
  else{const e=editor(f,id,()=>desc());box.append(e);d.id=id+"-d";(e.matches("label,div")?e.firstElementChild:e).setAttribute("aria-describedby",d.id)}
  back.addEventListener("click",()=>{put(f,f.example);box.replaceWith(row(f))});
  desc();box.append(d,back);
  if(f.help){const x=el("details");x.append(el("summary","","설명"),el("p","sub pre",f.help));box.append(x)}
  return box;
}
/* 접는 묶음. key 로 펼침을 기억하고, 펼칠 때만 그림 */
function fold(key,title,sum,make){
  const c=el("div","step"),h=el("h2"),b=el("button","step-head"),body=el("div","step-body sets"),on=open.has(key);
  b.type="button";b.append(el("span","step-name",title),el("span","step-sum",sum));b.setAttribute("aria-expanded",String(on));h.append(b);
  body.hidden=!on;if(on)body.append(...make());
  b.addEventListener("click",()=>{const o=!open.delete(key);if(o)open.add(key);b.setAttribute("aria-expanded",String(o));body.hidden=!o;body.replaceChildren(...(o?make():[]))});
  c.append(h,body);return c;
}
function section(s,fields){
  const out=[],top=el("div");top.append(el("h3","",s.title));if(s.doc)top.append(el("p","sub",s.doc));out.push(top);
  let g="";const box=el("div");for(const f of fields){if(f.group&&f.group!==g)box.append(el("p","group",f.group));g=f.group;box.append(row(f))}
  out.push(box);return out;
}
const found=(keep)=>C.cats.flatMap(c=>c.sections).map(s=>[s,s.fields.filter(keep)]).filter(x=>x[1].length);
const plain=keep=>found(keep).flatMap(([s,fs])=>section(s,fs));
const empty=t=>el("p","sub",t);
function note(tone,text,label,go){const n=el("div","note"),b=el("button","btn",label);n.dataset.tone=tone;b.type="button";b.addEventListener("click",go);n.append(el("span","",text),b);return n}
function drawNews(){
  const n=news(),ch=changed(),df=differs(),can=n.filter(f=>f.fill),out=[];
  if(!n.length&&!ch.length)out.push(empty(`${C.example}의 설정이 모두 들어 있습니다. 업데이트할 것이 없습니다.`));
  if(n.length){
    if(can.length&&!fill)out.push(note("info",`${C.example}에 새로 생긴 설정 ${can.length}개를 ${C.file}에 추가할 수 있습니다. 지금 쓰는 값을 그대로 적어 넣는 것이라 기존 설정과 동작은 바뀌지 않습니다.`,"모두 추가",()=>{fill=true;draw()}));
    else if(fill)out.push(note("ok",`새 설정 ${can.length}개를 추가할 준비가 됐습니다. 아래에서 저장을 누르세요.`,"추가 취소",()=>{fill=false;draw()}));
    out.push(fold("new","새로 생긴 설정",`${n.length}개`,()=>plain(f=>f.new)));
  }
  if(ch.length){
    out.push(note("warn",`예시 값이 바뀐 설정이 ${ch.length}개 있습니다. 내 값은 그대로 두었습니다. 바꿀 것만 고르세요.`,"모두 내 값 유지",seen));
    out.push(fold("changed","예시 값이 바뀐 설정",`${ch.length}개`,()=>plain(f=>f.changed)));
  }
  if(df.length)out.push(fold("differs","예시와 다른 내 설정",`${df.length}개`,()=>plain(f=>f.differs&&!f.changed)));
  return out;
}
function draw(){
  const q=$("#q").value.trim().toLowerCase(),v=$("[name=view]:checked").value;let out;
  if(only)out=plain(f=>only.has(f.key));
  else if(q){const r=found(f=>`${f.key}\n${f.title}\n${f.help}\n${f.on}\n${f.off}`.toLowerCase().includes(q));out=r.length?r.flatMap(([s,fs])=>section(s,fs)):[empty("찾는 설정이 없습니다.")]}
  else if(v==="news")out=drawNews();
  else if(v==="mine")out=edits.size||bad.size?plain(f=>edits.has(f.key)||bad.has(f.key)):[empty("고친 설정이 없습니다.")];
  else out=C.cats.map(c=>{const n=c.sections.reduce((a,s)=>a+s.fields.length,0);return fold("cat-"+c.top,c.title,`${n}개`,()=>c.sections.flatMap(s=>section(s,s.fields)))});
  $("#list").replaceChildren(...out);count();
}
function count(){
  const n=edits.size,k=fills().length,p=[];
  if(n)p.push(`고친 설정 ${n}개`);if(k)p.push(`새 설정 ${k}개`);if(bad.size)p.push(`잘못 적은 값 ${bad.size}개`);
  $("#save").hidden=!dirty();$("#count").textContent=p.join(" · ");$("#dosave").disabled=bad.size>0||!(n||k);
  const u=news().length+changed().length;$("#v-news").textContent=u?`업데이트 ${u}`:"업데이트";$("#v-mine").textContent=n?`고친 것 ${n}`:"고친 것";
  if(dirty())status("저장 안 됨","warn");else status(u?"업데이트 있음":"최신 상태",u?"info":"ok");
}
function take(d){
  C=d;F=new Map(d.cats.flatMap(c=>c.sections).flatMap(s=>s.fields).map(f=>[f.key,f]));edits.clear();bad.clear();freed.clear();fill=false;only=null;
  if(d.server)$("#server").textContent=[d.server,d.file].join(" · ");if("approved" in d)showApproval(d.approved);
  const b=[];if(d.note)b.push(d.note);
  if(d.broken.length)b.push(`${d.file}에서 읽지 못한 줄이 ${d.broken.length}곳 있습니다. 저장하면 그 줄은 주석으로 남깁니다. ${d.broken.slice(0,3).join(" / ")}`);
  if(d.example_broken)b.push(`${d.example}에서 ${d.example_broken}곳을 읽지 못해 그 설정은 빠져 있습니다.`);
  $("#broken").hidden=!b.length;$("#broken").firstElementChild.textContent=b.join(" ");
  const p=d.problems,x=$("#problems");x.hidden=!p.length;x.firstElementChild.textContent=p.length?`지금 설정에 문제가 ${p.length}건 있습니다. ${p.slice(0,3).map(e=>e.text).join(" / ")}`:"";
  x.lastElementChild.hidden=!p.some(e=>e.keys.length);
  draw();
}
async function load(){const r=await call("/api/settings");if(r.ok){msg("");take(r.data)}else{msg(failText(r),["다시 읽기",load]);status("읽지 못함","bad")}}
async function seen(){
  if(edits.size||fill){msg("고친 설정을 먼저 저장하거나 되돌리세요.",null,"warn");scrollTo({top:0});return}
  const r=await call("/api/settings/seen",{});if(r.ok)take(r.data);else{msg(failText(r));scrollTo({top:0})}}
$("#problems").lastElementChild.addEventListener("click",()=>{only=new Set(C.problems.flatMap(p=>p.keys));draw();$("#list").scrollIntoView()});
document.querySelectorAll("[name=view]").forEach(x=>x.addEventListener("change",()=>{only=null;$("#q").value="";if(C)draw()}));
$("#q").addEventListener("input",()=>{clearTimeout(wait);wait=setTimeout(()=>{only=null;if(C)draw()},150)});
$("#undo").addEventListener("click",()=>{edits.clear();bad.clear();freed.clear();fill=false;draw()});
$("#dosave").addEventListener("click",async()=>{
  const b=$("#dosave"),srv=[...edits.keys()].some(k=>k.startsWith("admin_server.")),n=edits.size,k=fills().length;b.disabled=true;b.textContent="저장 중…";msg("");
  const r=await guarded("/api/settings",{base:C.base,changes:Object.fromEntries(edits),fill},[n?`설정 ${n}개를 바꿉니다: ${[...edits.keys()].slice(0,5).join(", ")}${n>5?` 외 ${n-5}개`:""}.`:"",k?`새 설정 ${k}개를 지금 동작 그대로 추가합니다.`:""].filter(Boolean).join(" "));
  b.textContent="저장";count();
  if(!r)return;
  if(r.ok){$("[value=news]").checked=true;take(r.data);msg(`저장했습니다. 이전 파일은 서버 PC에 ${C.file}.bak 으로 남았습니다. 돌고 있는 녹화와 중계에는 다음에 시작할 때 적용됩니다.${srv?" 관리 서버 설정은 관리 서버를 다시 켜야 적용됩니다.":""}`,null,"ok")}
  else if(r.error==="settings_conflict")msg(`${failText(r)} 불러오면 여기서 고친 내용은 사라집니다.`,["최신 설정 불러오기",load]);
  else msg(failText(r));
  scrollTo({top:0});
});
addEventListener("beforeunload",e=>{if(dirty())e.preventDefault()});
load();
