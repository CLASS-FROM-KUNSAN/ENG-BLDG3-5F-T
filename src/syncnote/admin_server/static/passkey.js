/* 패스키(WebAuthn) 창구. 판단은 모두 서버(passkey.py)가 하고, 여기서는 브라우저에 물어 답을 옮기기만 함.
   실패는 net.js 와 같은 모양 {ok:false,title,message,...} 으로 돌려줌 */
"use strict";
const passkey=(()=>{
const un=t=>Uint8Array.from(atob(t.replace(/-/g,"+").replace(/_/g,"/")),c=>c.charCodeAt(0));
const to=b=>btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\+/g,"-").replace(/\//g,"_").replace(/=+$/,"");
const no=(error,message)=>({ok:false,status:0,error,title:"패스키를 쓰지 못했습니다",message,retry:false,data:{}});
const can=()=>!!(globalThis.isSecureContext&&globalThis.PublicKeyCredential&&navigator.credentials);
const blocked=()=>no("no_passkey",globalThis.isSecureContext?"이 브라우저는 패스키를 지원하지 않습니다. Safari나 Chrome 최신 버전으로 여세요.":"https 주소로 다시 들어오세요. http 화면에서는 패스키를 쓸 수 없습니다.");
const why=e=>no("no_passkey",e&&e.name==="NotAllowedError"?"확인을 취소했거나 시간이 지났습니다. 이 기기에 등록한 패스키가 없으면 다른 기기의 패스키를 고르세요.":
  e&&e.name==="InvalidStateError"?"이 기기에는 이미 패스키가 있습니다.":
  e&&e.name==="SecurityError"?"지금 주소에서는 패스키를 쓸 수 없습니다. IP 주소가 아니라 이 PC의 이름 주소(….ts.net)로 들어오세요.":"브라우저가 패스키를 처리하지 못했습니다. 한 번 더 해 보세요.");
const list=ids=>ids.map(id=>({type:"public-key",id:un(id)}));
return {can,
  /* path 로 문제를 받아 풀고 {ok:true,proof} 를 돌려줌 */
  async ask(path,body){
    if(!can())return blocked();
    const r=await net.api(path,body);if(!r.ok)return r;const o=r.data;
    try{const c=await navigator.credentials.get({publicKey:{challenge:un(o.challenge),rpId:o.rpId,timeout:o.timeout,userVerification:o.userVerification,allowCredentials:list(o.allowCredentials)}}),a=c.response;
      return {ok:true,proof:{id:to(c.rawId),client:to(a.clientDataJSON),auth:to(a.authenticatorData),sig:to(a.signature)}}
    }catch(e){return why(e)}
  },
  async create(code){
    if(!can())return blocked();
    const r=await net.api("/api/passkey/register",{code});if(!r.ok)return r;const o=r.data;let c;
    try{c=await navigator.credentials.create({publicKey:{challenge:un(o.challenge),rp:o.rp,user:{...o.user,id:un(o.user.id)},pubKeyCredParams:o.algs.map(alg=>({type:"public-key",alg})),timeout:o.timeout,attestation:"none",excludeCredentials:list(o.excludeCredentials),authenticatorSelection:{residentKey:"preferred",userVerification:"required"}}})
    }catch(e){return why(e)}
    return net.api("/api/passkey/finish",{id:to(c.rawId),client:to(c.response.clientDataJSON),att:to(c.response.attestationObject)});
  }};
})();
