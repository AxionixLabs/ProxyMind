import "./preferences.js";
import { clearAccess, refresh as refreshAgent } from "./agent.js";
import { createScene } from "./scene.js";

const root = document.getElementById("awareness");
const nodes = [...root.querySelectorAll("[data-domain]")];
const panels = [...root.querySelectorAll(".domain-panel")];
const reduce = matchMedia("(prefers-reduced-motion: reduce)");
let current = null, anchor = null, transition = null;
const scene = createScene(root, nodes);

function place(panel, source) {
  const frame = root.getBoundingClientRect(), rect = (source.querySelector(".thought-mark, .core-mark") || source).getBoundingClientRect();
  const x = rect.left + rect.width / 2 - frame.left, y = rect.top + rect.height / 2 - frame.top;
  const halfW = panel.offsetWidth / 2, halfH = panel.offsetHeight / 2;
  const px = Math.max(halfW + 16, Math.min(frame.width - halfW - 16, x));
  const bottom = root.querySelector(".coherence").getBoundingClientRect().top - frame.top - 8;
  const py = Math.max(halfH + 72, Math.min(bottom - halfH, y));
  panel.style.setProperty("--panel-x", px + "px");
  panel.style.setProperty("--panel-y", py + "px");
  panel.style.setProperty("--origin-x", (x - px + halfW) + "px");
  panel.style.setProperty("--origin-y", (y - py + halfH) + "px");
}
function animate(panel, opening) {
  transition?.cancel();
  if (reduce.matches || !panel.animate) return null;
  const compact = {opacity:0, transform:"translate(-50%, -50%) scale(.16, .12)", borderRadius:"50% 44% 52% 46%"};
  const middle = {opacity:.86, transform:"translate(-50%, -50%) scale(.88, .82)", borderRadius:"32% 19% 26% 22%"};
  const expanded = {opacity:1, transform:"translate(-50%, -50%) scale(1)", borderRadius:getComputedStyle(panel).borderRadius};
  transition = panel.animate(opening ? [compact, middle, expanded] : [expanded, compact], {duration:opening?450:220,easing:"cubic-bezier(.2,.75,.2,1)"});
  return transition;
}
function close(restore = true, immediate = false) {
  if (!current) return true;
  const editor = document.getElementById("provider-dialog");
  if (editor.open || document.getElementById("confirm-dialog").open) return false;
  if (current.id === "agent") clearAccess();
  const old = current, previous = anchor;
  current = null; anchor = null;
  nodes.forEach(node => node.setAttribute("aria-expanded","false"));
  scene.focus(null);
  delete root.dataset.domain;
  old.inert = true;
  const animation = immediate ? null : animate(old,false);
  if (animation) animation.finished.then(() => { if(current !== old) old.hidden = true; }).catch(() => { if(current !== old) old.hidden = true; });
  else old.hidden = true;
  if (restore) previous?.focus();
  return true;
}
function open(source) {
  const panel = document.getElementById(source.dataset.domain);
  if (current === panel) { close(); return; }
  if (!close(false,true)) return;
  transition?.cancel();
  for(const other of panels) if(other !== panel) other.hidden = true;
  current = panel; anchor = source; panel.hidden = false; panel.inert = false;
  nodes.forEach(node => node.setAttribute("aria-expanded",String(node.dataset.domain === panel.id)));
  place(panel,source); animate(panel,true); scene.focus(source);
  if(panel.id === "agent") refreshAgent();
  panel.querySelector("[data-close]").focus({preventScroll:true});
  root.dataset.domain = panel.id;
}
nodes.forEach(node => node.addEventListener("click",() => open(node)));
panels.forEach(panel => panel.querySelector("[data-close]").addEventListener("click",() => close()));
root.addEventListener("pointerdown",event => {
  if(current && !event.target.closest(".domain-panel, button[data-domain], .coherence, .runtime, dialog")) close(false);
});
document.addEventListener("keydown",event => {
  if(event.key === "Escape" && current && !document.querySelector("dialog[open]")) {event.preventDefault();close();}
});
const observer = new ResizeObserver(() => {if(current && anchor) place(current,anchor);});
observer.observe(root); observer.observe(root.querySelector(".coherence")); panels.forEach(panel => observer.observe(panel));
const runtime = document.querySelector(".runtime");
let checking = false;
async function runtimeStatus() {
  if(checking) return;
  checking = true;
  try {
    const result = await fetch("/ready",{cache:"no-store"});
    const body = await result.json();
    const ready = result.ok && body.ready === true;
    runtime.dataset.state = ready ? "ready" : "error";
    document.getElementById("runtime-status").textContent = ready ? "Local" : "Not ready";
  } catch {
    runtime.dataset.state = "error";
    document.getElementById("runtime-status").textContent = "Offline";
  } finally { checking = false; }
  try {
    const result = await fetch("/version",{cache:"no-store"});
    if(result.ok) {
      const body = await result.json();
      if(body.version) document.getElementById("runtime-version").textContent = body.version;
    }
  } catch { /* Keep the embedded product version. */ }
}
document.getElementById("runtime-refresh").addEventListener("click",runtimeStatus);
runtimeStatus();
const target = location.pathname === "/agent" ? "agent" : location.pathname === "/pref" ? "models" : null;
if(target) open(nodes.find(node => node.dataset.domain === target));
