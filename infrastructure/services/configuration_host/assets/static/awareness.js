import { requestCloseProviderEditor } from "./preferences.js";
import { clearAccess, refresh as refreshAgent } from "./agent.js";
import { createScene } from "./scene.js";

const root = document.getElementById("awareness");
const core = root.querySelector(".core");
const nodes = [...root.querySelectorAll(".thought[data-domain]")];
const branches = [...root.querySelectorAll(".mind-branch")];
const scene = createScene(root,[...nodes,core]);
let current = null, awake = false, navigating = false;

function render(focus = null) {
  root.dataset.phase = current ? "focused" : awake ? "awake" : "sleep";
  if(current) root.dataset.domain = current.id;
  else delete root.dataset.domain;
  core.setAttribute("aria-expanded",String(awake));
  core.setAttribute("aria-label",awake ? "Fold Mind" : "Awaken Mind");
  core.title = awake ? "Fold Mind" : "Awaken Mind";
  for(const node of nodes){
    node.inert = !awake;
    node.setAttribute("aria-expanded",String(current?.id===node.dataset.domain));
  }
  for(const branch of branches){
    branch.hidden = branch!==current;
    branch.inert = branch!==current;
  }
  scene.focus(current ? nodes.find(node=>node.dataset.domain===current.id) : null);
  scene.refresh();
  focus?.focus({preventScroll:true});
}

async function transition(destination) {
  if(navigating || document.getElementById("confirm-dialog").open) return;
  navigating = true;
  try {
    const previous = current;
    const next = destination==="sleep" || destination==="awake" ? null : branches.find(branch=>branch.id===destination);
    if(!next && destination!=="sleep" && destination!=="awake")return;
    if(previous && previous!==next){
      if(previous.id==="models" && !await requestCloseProviderEditor(false))return;
      if(previous.id==="agent")clearAccess();
    }
    awake = destination!=="sleep";
    current = next;
    if(next && next!==previous)next.querySelector(".branch-content").scrollTop=0;
    const focus = next ? next.querySelector(".branch-heading")
      : awake && previous ? nodes.find(node=>node.dataset.domain===previous.id) : core;
    render(focus);
    if(next?.id==="agent" && next!==previous)refreshAgent();
  }finally{navigating=false;}
}

core.addEventListener("click",()=>transition(awake?"sleep":"awake"));
for(const node of nodes)node.addEventListener("click",()=>transition(current?.id===node.dataset.domain?"awake":node.dataset.domain));

// A primary click begins and ends on the empty perimeter. Form gestures,
// scrollbar drags and real controls are never interpreted as dismissal.
const isBlank = target => !target.closest(".mind-branch,button,input,select,textarea,a,summary,label,dialog");
let outsideStart = null;
root.addEventListener("pointerdown",event=>{
  outsideStart = awake && event.isPrimary && event.button===0 && isBlank(event.target)
    ? {phase:root.dataset.phase,branch:current,x:event.clientX,y:event.clientY} : null;
});
root.addEventListener("pointercancel",()=>{outsideStart=null;});
root.addEventListener("click",event=>{
  const start=outsideStart;
  outsideStart=null;
  if(start && start.phase===root.dataset.phase && start.branch===current && isBlank(event.target) &&
    Math.hypot(event.clientX-start.x,event.clientY-start.y)<10)transition("sleep");
});
document.addEventListener("keydown",event=>{
  if(event.defaultPrevented || event.key!=="Escape" || !awake || document.getElementById("confirm-dialog").open)return;
  event.preventDefault();
  transition(current?"awake":"sleep");
});
render();

const runtime = document.querySelector(".runtime");
const runtimeRefresh=document.getElementById("runtime-refresh");
let checking = false;
async function runtimeStatus() {
  if(checking) return;
  checking = true;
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
  finally { checking = false; runtimeRefresh.removeAttribute("aria-busy"); }
}
runtimeRefresh.addEventListener("click",runtimeStatus);
runtimeStatus();
const target = location.pathname === "/agent" ? "agent" : location.pathname === "/pref" ? "models" : null;
if(target) transition(target);

function syncVisibility(){root.dataset.suspended=String(document.hidden);}
document.addEventListener("visibilitychange",syncVisibility);
syncVisibility();
