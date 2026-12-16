import { requestCloseProviderEditor } from "./preferences.js";
import { clearAccess, refresh as refreshAgent } from "./agent.js";
import { createScene, membranePlacement } from "./scene.js";

const root = document.getElementById("awareness");
const nodes = [...root.querySelectorAll("button[data-domain]")];
const panels = [...root.querySelectorAll(".domain-panel")];
const reduce = matchMedia("(prefers-reduced-motion: reduce)");
let current = null, anchor = null;
const transitions = new Map();
const scene = createScene(root, nodes);

const footer = root.querySelector(".coherence");
const chrome = root.querySelector(".surface-chrome");
const field = root.querySelector(".thought-field");
let navigating = false;

function updateCoveredNodes(panel) {
  const rect = panel?.getBoundingClientRect();
  for (const node of nodes) {
    const hit = node.getBoundingClientRect();
    const covered = Boolean(rect && hit.left < rect.right+6 && hit.right > rect.left-6 && hit.top < rect.bottom+6 && hit.bottom > rect.top-6);
    node.toggleAttribute("data-covered",covered);
  }
}

function place(panel, source) {
  const frame = root.getBoundingClientRect();
  const rect = (source.querySelector(".thought-mark, .core-mark") || source).getBoundingClientRect();
  const region = field.getBoundingClientRect();
  const top = region.top-frame.top+8;
  const bottom = region.bottom-frame.top-8;
  const maxHeight = Math.max(100,bottom-top)+"px";
  if(panel.style.maxHeight!==maxHeight)panel.style.maxHeight=maxHeight;
  const result = membranePlacement({width:frame.width,top,bottom,panelWidth:panel.offsetWidth,panelHeight:panel.offsetHeight,
    x:rect.left+rect.width/2-frame.left,y:rect.top+rect.height/2-frame.top});
  panel.style.setProperty("--panel-x",result.x+"px");
  panel.style.setProperty("--panel-y",result.y+"px");
  panel.style.setProperty("--origin-x",result.originX+"px");
  panel.style.setProperty("--origin-y",result.originY+"px");
  updateCoveredNodes(panel);
}

function stopAnimation(panel){
  const old=transitions.get(panel);
  if(!old)return null;
  const style=getComputedStyle(panel.querySelector(".panel-skin"));
  const snapshot={opacity:style.opacity,transform:style.transform,borderRadius:style.borderRadius};
  transitions.delete(panel);old.cancel();
  return snapshot;
}

// The optical skin moves; the semantic controls never scale or move with it.
function animate(panel,opening){
  const snapshot=stopAnimation(panel);
  const skin=panel.querySelector(".panel-skin");
  if(reduce.matches||!skin.animate)return null;
  const compact={opacity:0,transform:"scale(.16, .12)",borderRadius:"50% 44% 52% 46%"};
  const middle={opacity:.86,transform:"scale(.88, .82)",borderRadius:"32% 19% 26% 22%"};
  const expanded={opacity:1,transform:"none",borderRadius:getComputedStyle(skin).borderRadius};
  const frames=opening?(snapshot?[snapshot,expanded]:[compact,middle,expanded]):[snapshot||expanded,compact];
  const animation=skin.animate(frames,{duration:opening?360:180,easing:"cubic-bezier(.2,.75,.2,1)",fill:"both"});
  transitions.set(panel,animation);
  animation.finished.then(()=>{
    if(transitions.get(panel)!==animation)return;
    transitions.delete(panel);
    if(!opening&&current!==panel)panel.hidden=true;
    animation.cancel();
  },()=>{if(transitions.get(panel)===animation)transitions.delete(panel);});
  return animation;
}

async function close(restore=true,immediate=false){
  if(!current)return true;
  if(document.getElementById("confirm-dialog").open)return false;
  const old=current,previous=anchor;
  if(old.id==="models" && !await requestCloseProviderEditor(false))return false;
  if(current!==old)return false;
  old.inert=true;
  if(old.id==="agent")clearAccess();
  current=null;anchor=null;
  nodes.forEach(node=>node.setAttribute("aria-expanded","false"));
  scene.focus(null);
  delete root.dataset.domain;
  updateCoveredNodes(null);
  if(immediate){stopAnimation(old);old.hidden=true;}
  else if(!animate(old,false))old.hidden=true;
  if(restore)previous?.focus({preventScroll:true});
  return true;
}

async function navigate(source=null){
  if(navigating)return;
  navigating=true;
  try{
    const panel=source&&document.getElementById(source.dataset.domain);
    if(!panel||current===panel){await close();return;}
    if(!await close(false,true))return;
    for(const other of panels)if(other!==panel){stopAnimation(other);other.hidden=true;other.inert=true;}
    current=panel;anchor=source;
    panel.hidden=false;panel.inert=false;
    nodes.forEach(node=>node.setAttribute("aria-expanded",String(node.dataset.domain===panel.id)));
    panel.querySelector(".panel-body").scrollTop=0;
    place(panel,source);animate(panel,true);scene.focus(source);
    if(panel.id==="agent")refreshAgent();
    panel.querySelector("[data-close]").focus({preventScroll:true});
    root.dataset.domain=panel.id;
  }finally{navigating=false;}
}

nodes.forEach(node=>node.addEventListener("click",()=>navigate(node)));
panels.forEach(panel=>panel.querySelector("[data-close]").addEventListener("click",()=>navigate()));
// An outside click must both begin and end in the blank perimeter. A drag
// starting in a form, a scrollbar operation, or a real control never dismisses it.
const isBlank = target => !target.closest(".domain-panel, button, input, select, textarea, a, summary, label, dialog");
let outsideStart = null;
root.addEventListener("pointerdown",event=>{
  outsideStart = current && event.isPrimary && event.button===0 && isBlank(event.target)
    ? {panel:current,x:event.clientX,y:event.clientY} : null;
});
root.addEventListener("pointercancel",()=>{outsideStart=null;});
root.addEventListener("click",event=>{
  const start=outsideStart;
  outsideStart=null;
  if(start && start.panel===current && isBlank(event.target) &&
    Math.hypot(event.clientX-start.x,event.clientY-start.y)<10) navigate();
});
document.addEventListener("keydown",event=>{
  if(event.key==="Escape"&&current&&!document.querySelector("dialog[open]")){event.preventDefault();navigate();}
});
const observer = new ResizeObserver(() => {if(current && anchor) place(current,anchor);});
reduce.addEventListener("change",()=>{for(const panel of panels){stopAnimation(panel);if(panel!==current){panel.hidden=true;panel.inert=true;}}});
observer.observe(root); observer.observe(footer); observer.observe(chrome); observer.observe(field); panels.forEach(panel=>observer.observe(panel));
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
if(target) navigate(nodes.find(node => node.dataset.domain === target));

function syncVisibility(){root.dataset.suspended=String(document.hidden);}
document.addEventListener("visibilitychange",syncVisibility);
syncVisibility();
