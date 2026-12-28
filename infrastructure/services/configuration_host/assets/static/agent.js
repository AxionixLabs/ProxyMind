import { showToast } from "./feedback.js";
import { recoverControlFocus } from "./control-policy.js";
const $ = id => document.getElementById(id);
const root = $("awareness");
let pageActive=true, accessEpoch=0, viewEpoch=0;
const visible = () => pageActive && !$("agent").hidden && !$("agent").inert && !document.hidden;
let credential = "", reading = null, updatedAt = 0, lastState = "unknown", copyTimer = 0, copiedButton = null, copySerial = 0, manualRefresh = null;
const states = {
  idle:["未连接","运行 /listen start"],
  connecting:["连接中","正在建立订阅连接"],
  online:["设备在线",`复制密钥，连接 ${document.title} Web`],
  reconnecting:["正在重连","等待连接恢复"],
  stopped:["监听已停止","运行 /listen start"],
  error:["连接未完成","运行 /listen status"],
  stale:["状态待确认","最近状态已过期"],
  unavailable:["本机服务不可用","无法读取连接资料"]
};
function setState(state) {
  if (!states[state]) state = "error";
  if (root.dataset.agentState !== state) root.dataset.agentState = state;
  const [label,detail] = states[state];
  if ($("status-badge").textContent !== label) $("status-badge").textContent = label;
  if ($("status-detail").textContent !== detail) $("status-detail").textContent = detail;
}
function syncWeb(url){
  const link=$("open-web");
  if(url){
    if(link.getAttribute("href")!==url.href)link.href=url.href;
    if(link.getAttribute("aria-disabled")!=="false")link.setAttribute("aria-disabled","false");
    if(link.tabIndex!==0)link.tabIndex=0;
  }else{
    if(link.hasAttribute("href"))link.removeAttribute("href");
    if(link.getAttribute("aria-disabled")!=="true")link.setAttribute("aria-disabled","true");
    if(link.tabIndex!==-1)link.tabIndex=-1;
  }
}
function conceal() {
  $("credential").type="password";
  $("reveal").setAttribute("aria-label","显示 API Key"); $("reveal").setAttribute("aria-pressed","false");
}
function closeKey(){
  if(!$("key-panel").hidden){copySerial++;clearCopyFeedback();}
  $("key-panel").hidden=true;
  $("key-toggle").setAttribute("aria-expanded","false");
  conceal();
}
function clearCopyFeedback(){
  clearTimeout(copyTimer);copyTimer=0;
  if(copiedButton)delete copiedButton.dataset.copied;
  copiedButton=null;
  $("key-feedback").textContent="";
}
function markCopied(button,key){
  clearCopyFeedback();
  copiedButton=button;button.dataset.copied="true";
  if(key)$("key-feedback").textContent="Copied";
  copyTimer=setTimeout(clearCopyFeedback,1600);
}
function retireManualRefresh(owner=manualRefresh){
  if(!owner||manualRefresh!==owner)return false;
  manualRefresh=null;
  const button=$("refresh");
  button.disabled=false;button.removeAttribute("aria-busy");
  return true;
}
export function clearAccess() {
  viewEpoch++;accessEpoch++;copySerial++;
  retireManualRefresh();
  credential=""; $("credential").value=""; closeKey(); $("key-toggle").disabled=true;
  clearCopyFeedback();
  $("service-address").textContent="";
  $("start-guide").hidden=false;
  for(const id of ["step-listener","step-key","step-web"]) $(id).classList.remove("done");
  syncWeb(null); conceal();
}
function validWeb(value) {
  try {
    const url=new URL(value);
    return ["http:","https:"].includes(url.protocol)&&!url.username&&!url.password?url:null;
  } catch {return null;}
}
function render(data,epoch) {
  if (!data || typeof data !== "object") throw new Error("Invalid connection state");
  updatedAt=Number(data.updated_at_ms)||0; lastState=data.state;
  setState(updatedAt&&Date.now()-updatedAt>15000?"stale":lastState);
  if(epoch!==viewEpoch||!visible())return;
  const next=typeof data.credential==="string"?data.credential:"";
  const changed=next!==credential;
  const focusedKey=changed&&$("key-panel").contains(document.activeElement);
  if(changed){
    accessEpoch++;clearCopyFeedback();conceal();
    credential=next;$("credential").value=credential;
    $("key-toggle").disabled=!credential;
    if(focusedKey){
      const target=credential?$("key-toggle"):$("refresh");
      if(!target.disabled)target.focus({preventScroll:true});
    }
    closeKey();
  }
  $("key-toggle").disabled=!credential; if(!credential)closeKey(); $("start-guide").hidden=Boolean(credential);
  $("step-listener").classList.toggle("done",Boolean(data.session_id));
  $("step-key").classList.toggle("done",Boolean(credential));
  const url=validWeb(data.web_url);
  $("step-web").classList.toggle("done",Boolean(credential&&url));
  syncWeb(credential&&url?url:null);
  $("service-address").textContent=url?url.host:"等待 Web 入口";
  if(credential&&!url)$("status-detail").textContent="密钥已获取，等待 Web 入口";
}
async function readAccess(epoch) {
  const response=await fetch("/api/agent",{cache:"no-store",credentials:"same-origin",signal:AbortSignal.timeout(8000)});
  if(!response.ok)throw new Error("Connection unavailable");
  const payload=await response.json();
  if(payload?.ok!==true||!payload.data||!Object.hasOwn(states,payload.data.state))throw new Error("Invalid connection response");
  render(payload.data,epoch);
}
// A request from an earlier view can settle status, but cannot populate
// credentials in a later view. Join current requests; refresh an older one once.
async function refreshCurrent(){
  const epoch=viewEpoch;
  if(reading&&reading.epoch!==epoch){
    try{await reading.promise;}catch{/* A fresh request below owns current errors. */}
    if(epoch!==viewEpoch||!pageActive||document.hidden)return;
  }
  if(!reading||reading.epoch!==epoch){
    const request={epoch,promise:null};
    request.promise=readAccess(epoch).finally(()=>{if(reading===request)reading=null;});
    reading=request;
  }
  await reading.promise;
}
export async function refresh(manual=false) {
  const epoch=viewEpoch,button=$("refresh");
  if(manual&&(!visible()||manualRefresh))return;
  const owner=manual?{focused:document.activeElement===button}:null;
  if(owner){manualRefresh=owner;button.disabled=true;button.setAttribute("aria-busy","true");}
  try{await refreshCurrent();}
  catch{
    if(epoch!==viewEpoch)return;
    lastState="unavailable";setState(lastState);clearAccess();
    if(owner){showToast("Refresh failed","Unable to read connection status.","err");if(owner.focused&&visible())recoverControlFocus(button);}
  }
  finally{
    if(owner&&retireManualRefresh(owner)&&owner.focused&&epoch===viewEpoch&&visible())recoverControlFocus(button);
  }
}
async function copy(text,message,button,key=false){
  if(!text)return;
  const epoch=accessEpoch,serial=++copySerial;
  clearCopyFeedback();
  const current=()=>visible()&&epoch===accessEpoch&&serial===copySerial&&(!key||!$("key-panel").hidden);
  try{
    await navigator.clipboard.writeText(text);
    if(!current())return;
    markCopied(button,key);
    if(!key)showToast("Copied",message);
  }catch{if(current())showToast("Copy failed","Select and copy the text manually.","err");}
}
$("key-toggle").onclick=()=>{
  if(!visible()||!credential)return;
  if(!$("key-panel").hidden){closeKey();return;}
  $("key-panel").hidden=false;
  $("key-toggle").setAttribute("aria-expanded","true");
};
$("reveal").onclick=()=>{
  if(!visible()||!credential||$("key-panel").hidden)return;
  if($("credential").type==="text"){conceal();return;}
  $("credential").type="text";
  $("reveal").setAttribute("aria-label","隐藏 API Key");$("reveal").setAttribute("aria-pressed","true");
};
$("copy-key").onclick=()=>{if(visible()&&credential&&!$("key-panel").hidden)copy(credential,"",$("copy-key"),true);};
for(const button of document.querySelectorAll("[data-copy]"))button.onclick=()=>copy(button.dataset.copy,`Run it in ${document.title}.`,button);
$("refresh").onclick=()=>{if(visible()&&!$("refresh").disabled)refresh(true);};
$("auto-refresh").onchange=()=>{if($("auto-refresh").checked)refresh();};
function poll(){
  if(document.hidden)return;
  if(updatedAt&&Date.now()-updatedAt>15000&&lastState!=="unavailable")setState("stale");
  if($("auto-refresh").checked&&!reading)refresh();
}
document.addEventListener("visibilitychange",()=>{if(document.hidden)clearAccess();else refresh();});
let timer=setInterval(poll,3000);
window.addEventListener("pagehide",()=>{pageActive=false;clearAccess();clearInterval(timer);});
window.addEventListener("pageshow",event=>{pageActive=true;if(!event.persisted)return;clearInterval(timer);timer=setInterval(poll,3000);refresh();});
refresh();
