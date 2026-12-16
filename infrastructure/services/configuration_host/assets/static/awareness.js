import { requestCloseProviderEditor, providerWritePending } from "./preferences.js";
import { clearAccess, refresh as refreshAgent } from "./agent.js";
import { createScene } from "./scene.js";
import { createNavigation } from "./navigation.js";
import { recoverControlFocus } from "./control-policy.js";

const root = document.getElementById("awareness");
const core = root.querySelector(".core");
const nodes = new Map([...root.querySelectorAll(".thought[data-domain]")].map(node=>[node.dataset.domain,node]));
const branches = new Map([...root.querySelectorAll(".mind-branch")].map(branch=>[branch.id,branch]));
const isBlank=target=>!target.closest(".mind-branch,button,input,select,textarea,a,summary,label,dialog");
const scene = createScene(root,[...nodes.values(),core],isBlank);
const confirmation = document.getElementById("confirm-dialog");

function render(next,previous=null) {
  const from=previous?scene.captureLayout():null;
  root.dataset.phase=next.phase;
  if(next.domain)root.dataset.domain=next.domain;
  else delete root.dataset.domain;
  core.setAttribute("aria-expanded",String(next.awake));
  core.setAttribute("aria-label",next.awake?"Fold Mind":"Awaken Mind");
  core.title=next.awake?"Fold Mind":"Awaken Mind";
  for(const [id,node] of nodes){
    node.inert=!next.awake;
    node.setAttribute("aria-expanded",String(id===next.domain));
  }
  if(previous?.domain==="agent" && next.domain!=="agent")clearAccess();
  for(const [id,branch] of branches){
    const active=id===next.domain;
    branch.inert=!active;
    branch.hidden=!active;
  }
  if(next.domain && previous?.domain!==next.domain)branches.get(next.domain).querySelector(".branch-content").scrollTop=0;
  scene.setNavigation(next,from);
  if(previous){
    const focus=next.domain?branches.get(next.domain).querySelector(".branch-heading")
      :next.awake&&previous.domain?nodes.get(previous.domain):core;
    focus?.focus({preventScroll:true});
  }
  if(next.domain==="agent" && previous?.domain!=="agent")refreshAgent();
}

const navigation=createNavigation(nodes.keys(),{
  blocked:()=>confirmation.open||providerWritePending(),
  canLeave:domain=>domain!=="models"||requestCloseProviderEditor(false),
  onChange:render
});
core.addEventListener("click",navigation.toggle);
for(const [id,node] of nodes)node.addEventListener("click",()=>navigation.select(id));

// Only the navigation owner updates navigation control availability.
function syncNavigationLock(){
  const disabled=providerWritePending();
  for(const control of [core,...nodes.values()])control.disabled=disabled;
}
root.addEventListener("provider-write-change",syncNavigationLock);

// Blank perimeter dismissal requires a complete primary click in the same
// state; a gesture starting in a control cannot dismiss its branch.
let outsideStart=null;
root.addEventListener("pointerdown",event=>{
  if(!event.isPrimary)return;
  const state=navigation.snapshot();
  outsideStart=state.awake&&event.button===0&&isBlank(event.target)
    ? {state:state.state,id:event.pointerId,x:event.clientX,y:event.clientY,moved:false}:null;
});
root.addEventListener("pointermove",event=>{
  if(outsideStart?.id===event.pointerId&&Math.hypot(event.clientX-outsideStart.x,event.clientY-outsideStart.y)>=10)outsideStart.moved=true;
},{passive:true});
root.addEventListener("pointercancel",event=>{if(outsideStart?.id===event.pointerId)outsideStart=null;});
window.addEventListener("blur",()=>{outsideStart=null;});
root.addEventListener("pointerleave",()=>{outsideStart=null;});
root.addEventListener("click",event=>{
  const start=outsideStart;
  outsideStart=null;
  if(start&&!start.moved&&start.state===navigation.snapshot().state&&isBlank(event.target)&&
     Math.hypot(event.clientX-start.x,event.clientY-start.y)<10)navigation.fold();
});
document.addEventListener("keydown",event=>{
  if(event.defaultPrevented||event.key!=="Escape"||!navigation.snapshot().awake||confirmation.open)return;
  event.preventDefault();
  navigation.back();
});
render(navigation.snapshot());
syncNavigationLock();

const runtime = document.querySelector(".runtime");
const runtimeRefresh=document.getElementById("runtime-refresh");
let checking = false;
async function runtimeStatus() {
  if(checking) return;
  checking = true;
  const focused=document.activeElement===runtimeRefresh;
  runtimeRefresh.disabled=true;
  runtimeRefresh.setAttribute("aria-busy","true");
  try {
    const result = await fetch("/ready",{cache:"no-store",signal:AbortSignal.timeout(8000)});
    const body = await result.json();
    const ready = result.ok && body.ready === true;
    runtime.dataset.state = ready ? "ready" : "error";
    document.getElementById("runtime-status").textContent = ready ? "Local" : "Not ready";
  } catch {
    runtime.dataset.state = "error";
    document.getElementById("runtime-status").textContent = "Offline";
  }
  try {
    const result = await fetch("/version",{cache:"no-store",signal:AbortSignal.timeout(8000)});
    if(result.ok) {
      const body = await result.json();
      if(body.version) document.getElementById("runtime-version").textContent = body.version;
    }
  } catch { /* Keep the embedded product version. */ }
  finally { checking = false; runtimeRefresh.disabled=false; runtimeRefresh.removeAttribute("aria-busy"); if(focused)recoverControlFocus(runtimeRefresh); }
}
runtimeRefresh.addEventListener("click",runtimeStatus);
runtimeStatus();
const target = location.pathname === "/agent" ? "agent" : location.pathname === "/pref" ? "models" : null;
if(target) navigation.go(target);

function syncVisibility(){root.dataset.suspended=String(document.hidden);}
document.addEventListener("visibilitychange",syncVisibility);
window.addEventListener("pagehide",()=>{root.dataset.suspended="true";});
window.addEventListener("pageshow",syncVisibility);
syncVisibility();
