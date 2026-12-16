import { createOcean, createTide, createTidalInput, drawOceanFallback } from "./ocean.js";
// The scene projects confirmed configuration and transient interaction, never owns them.
const TAU = Math.PI * 2;
const clamp = (n, low, high) => Math.max(low, Math.min(high, n));
const lerp = (a, b, u) => a + (b - a) * u;
const rgba = (color, alpha) => "rgba(" + color + "," + clamp(alpha, 0, 1) + ")";
const point = (x,y) => ({x,y});

// One curve is used for both the filament and the pulse, so light cannot leave its path.
export function cubicAt(curve, u) {
  const [a,b,c,d] = curve;
  const v = 1-u;
  return point(v*v*v*a.x+3*v*v*u*b.x+3*v*u*u*c.x+u*u*u*d.x,
    v*v*v*a.y+3*v*v*u*b.y+3*v*u*u*c.y+u*u*u*d.y);
}
export function filament(start,end,bend,wave=0) {
  const dx=end.x-start.x,dy=end.y-start.y;
  return [start,point(start.x+dx*.27-dy*bend+wave,start.y+dy*.36+dx*bend),
    point(end.x-dx*.25+dy*bend*.55,end.y-dy*.21-dx*bend*.55),end];
}
export function prefixCurve(curve,u) {
  const [a,b,c,d]=curve;
  const mix=(p,q)=>point(lerp(p.x,q.x,u),lerp(p.y,q.y,u));
  const ab=mix(a,b),bc=mix(b,c),cd=mix(c,d);
  const abc=mix(ab,bc),bcd=mix(bc,cd);
  return [a,ab,abc,mix(abc,bcd)];
}
export function easedGrowth(value) {
  const t=clamp(value,0,1);
  return t*t*(3-2*t);
}
// Interruption-safe spatial projection: interpolate from the currently visible
// mark to the new native layout, not from an outdated previous destination.
export function spatialPoint(from,to,elapsed,duration=420){
  const t=easedGrowth(duration>0?elapsed/duration:1);
  return point(lerp(from.x,to.x,t),lerp(from.y,to.y,t));
}
// A single bounded growth value drives all four neural branches.
export function branchGrowth(value, awake, elapsedMs) {
  const step=Math.max(0,elapsedMs)/360;
  return clamp(value+(awake?step:-step),0,1);
}

// Independent cosmetic events use a bounded, injected random source for tests.
export function createLivingEvents(domains,random=Math.random) {
  const types=["pulse","bloom","echo","drift"];
  let event=null,next=0,previous=null;
  function schedule(now){next=now+4800+random()*6200;}
  return {
    reset(now){event=null;schedule(now);},
    sample(now,allow=true){
      if(event && now>=event.at+event.duration)event=null;
      if(!allow){event=null;if(now>=next)schedule(now);return null;}
      if(!event && now>=next){
        const candidates=types.filter(type=>type!==previous);
        const type=candidates[Math.floor(random()*candidates.length)];
        const domain=domains[Math.floor(random()*domains.length)];
        event={type,domain,at:now,duration:1400+random()*1200,phase:random()*TAU};
        previous=type;schedule(now+event.duration);
      }
      return event?{...event,progress:clamp((now-event.at)/event.duration,0,1)}:null;
    }
  };
}

export function createScene(root,nodes) {
  const canvas=document.getElementById("consciousness");
  const ctx=canvas.getContext("2d");
  if(!ctx){root.dataset.oceanRenderer="css";return {captureLayout(){return null;},setNavigation(){}};}
  const style=getComputedStyle(root);
  const optics=Object.fromEntries(["models","service","tools","agent","online","fault","danger","draft","ring","draftCore","coreHalo","pearl","white","ink","oceanDeep","oceanWater","oceanLight"].map(name=>[name,style.getPropertyValue("--optic-"+name.replace(/[A-Z]/g,c=>"-"+c.toLowerCase())).trim()]));
  const palette=optics;
  const tide=createTide(),input=createTidalInput();
  let ocean;
  // Context restoration and loss invalidate only the optical layer.
  ocean=createOcean(document.getElementById("ocean"),root,optics,()=>{if(ocean)interact();});
  const reduced=matchMedia("(prefers-reduced-motion: reduce)");
  const anchors=nodes.filter(node=>!node.classList.contains("core"));
  const core=nodes.find(node=>node.classList.contains("core"));
  const branches=anchors.map((node,i)=>({node,domain:node.dataset.domain,phase:Math.random()*TAU,bend:(i%2?1:-1)*(.13+Math.random()*.07),focus:0,position:point(0,0),offset:point(0,0)}));
  let origin=point(0,0), width=0,height=0,frame=0,last=0,selected=null,hover=null;
  let feedbackAt=-10000,feedback="",activityAt=0,burst=null,suspended=false;
  let lastDraw=0, coreFocus=0, growth=0, extension=null, awake=false;
  let focusRegion=point(0,0),focused=0,confluence=point(0,0),confluenceTarget=point(0,0);
  let lastLiving=null,sceneTime=0,layoutMotion=null,coreOffset=point(0,0);
  const zero=()=>point(0,0);
  function captureLayout(){
    const r=root.getBoundingClientRect();
    return {core:center(core,r),nodes:branches.map(branch=>center(branch.node,r))};
  }
  function translateMark(node,offset){
    if(Math.abs(offset.x)<.1&&Math.abs(offset.y)<.1)node.style.removeProperty("translate");
    else node.style.translate=offset.x+"px "+offset.y+"px";
  }
  function layoutAt(now){
    if(!layoutMotion)return {core:origin,nodes:branches.map(b=>b.position)};
    const elapsed=Math.max(0,now-layoutMotion.at);
    const done=reduced.matches||elapsed>=420;
    const next=done?{core:origin,nodes:branches.map(b=>b.position)}:{
      core:spatialPoint(layoutMotion.from.core,origin,elapsed),
      nodes:branches.map((b,i)=>spatialPoint(layoutMotion.from.nodes[i],b.position,elapsed))
    };
    if(done){layoutMotion=null;root.removeAttribute("data-layout-moving");}
    return next;
  }
  const events=createLivingEvents(branches.map(branch=>branch.domain));
  events.reset(performance.now());
  const center=(node,b)=>{
    const mark=node.querySelector(".thought-mark, .core-mark")||node;
    const a=mark.getBoundingClientRect();
    return point(a.left+a.width/2-b.left,a.top+a.height/2-b.top);
  };
  function glow(p,r,color,alpha){
    if(r<=0||alpha<=0)return;
    const g=ctx.createRadialGradient(p.x,p.y,0,p.x,p.y,r);
    g.addColorStop(0,rgba(color,alpha));g.addColorStop(.19,rgba(color,alpha*.48));g.addColorStop(1,rgba(color,0));
    ctx.fillStyle=g;ctx.fillRect(p.x-r,p.y-r,r*2,r*2);
  }
  function dot(p,r,color,alpha){
    ctx.beginPath();ctx.arc(p.x,p.y,r,0,TAU);ctx.fillStyle=rgba(color,alpha);ctx.fill();
  }
  function stroke(curve,color,alpha,lineWidth){
    const [a,b,c,d]=curve;
    ctx.beginPath();ctx.moveTo(a.x,a.y);ctx.bezierCurveTo(b.x,b.y,c.x,c.y,d.x,d.y);
    ctx.strokeStyle=rgba(color,alpha);ctx.lineWidth=lineWidth;ctx.stroke();
  }
  function membrane(p,rx,ry,t,color,alpha,phase){
    ctx.beginPath();
    for(let i=0;i<=80;i++){
      const a=i/80*TAU;
      const ripple=1+.07*Math.sin(3*a+t*.7+phase)+.045*Math.sin(5*a-t*.4+phase);
      const x=p.x+Math.cos(a)*rx*ripple,y=p.y+Math.sin(a)*ry*ripple;
      if(i===0)ctx.moveTo(x,y);else ctx.lineTo(x,y);
    }
    ctx.closePath();ctx.strokeStyle=rgba(color,alpha);ctx.lineWidth=.7;ctx.stroke();
  }
  function renderTerminal(branch,p,t,s,focus){
    const {domain,phase}=branch,color=palette[domain];
    const r=(13+4*focus)*s;
    glow(p,43*s,color,.11+.18*focus);
    if(domain==="models"){
      const ready=root.dataset.modelState==="ready";
      for(let j=0;j<7;j++){
        const a=j*2.39996+phase+.07*Math.sin(t*.7+j),len=r*(.55+.33*Math.sin(j*2.1+phase)**2);
        const q=point(p.x+Math.cos(a)*len,p.y+Math.sin(a)*len*.8);
        stroke(filament(p,q,.25),color,.28+.25*focus,.65);
        dot(q,(j===3?1.8:1)*s,color,.44+.3*focus);
      }
      glow(p,r*.85,color,ready?.66:.22);dot(p,2.1*s,color,ready?.95:.55);
    }else if(domain==="service"){
      membrane(p,r*1.15,r*.8,t,color,.46+.23*focus,phase);
      membrane(p,r*.7,r*.53,-t,color,.22+.22*focus,phase+1);
      glow(p,r,color,root.dataset.serviceState==="custom"?.43:.25);
      dot(p,1.4*s,color,.8);
    }else if(domain==="tools"){
      for(let i=0;i<2;i++){
        const enabled=root.dataset[i===0?"perfEngine":"sandboxCloud"]==="true";
        const a=phase+(i===0?-.95:.95),q=point(p.x+Math.cos(a)*r,p.y+Math.sin(a)*r);
        stroke(filament(p,q,i===0?-.3:.3),color,enabled?.8:.25,.85);
        glow(q,8*s,color,enabled?.5:.1);dot(q,(enabled?2:1.1)*s,color,enabled?.93:.3);
      }
      dot(p,1.5*s,color,.64);
    }else{
      const state=root.dataset.agentState;
      const online=state==="online",recovering=["connecting","reconnecting"].includes(state);
      const color2=online?optics.online:["error","unavailable","stale"].includes(state)?optics.fault:color;
      const a=phase+.12*Math.sin(t*.4),q=point(p.x+Math.cos(a)*r*.68,p.y+Math.sin(a)*r*.68);
      const other=point(2*p.x-q.x,2*p.y-q.y);
      const link=filament(q,other,.42);
      stroke(link,color2,online?.8:recovering?.52:.23,1);
      if(online||recovering){const u=(t*(online?.22:.12))%1;glow(cubicAt(link,u),7*s,color2,.36);if(online)glow(cubicAt(link,1-u),6*s,color2,.25);}
      glow(q,13*s,color2,online?.44:.18);glow(other,13*s,color2,online?.44:.18);
      dot(q,2*s,color2,.8);dot(other,2*s,color2,.8);
    }
    const draft=(domain==="service"&&root.dataset.serviceDirty==="true")||(domain==="tools"&&root.dataset.toolsDirty==="true");
    if(draft)membrane(p,r*1.55,r*1.3,t,domain==="service"&&root.dataset.serviceInvalid==="true"?optics.danger:optics.draft,.55,phase);
  }
  function draw(now){
    const s=clamp(Math.min(width/690,height/510),.62,1.25);
    const frameElapsed=lastDraw?clamp(now-lastDraw,0,100):0;
    const dt=lastDraw?clamp(frameElapsed/16.7,0,5):1;
    lastDraw=now;
    if(!reduced.matches)sceneTime+=frameElapsed;
    const t=reduced.matches?0:sceneTime/1000;
    growth=reduced.matches?Number(awake):branchGrowth(growth,awake,frameElapsed);
    const weight=reduced.matches?1:1-Math.pow(.91,dt);
    const gesture=input.sample(now,frameElapsed);
    const {pointer,presence}=gesture;
    focused=lerp(focused,selected?1:0,weight);
    confluence.x=lerp(confluence.x,confluenceTarget.x,weight);
    confluence.y=lerp(confluence.y,confluenceTarget.y,weight);
    coreFocus=lerp(coreFocus,hover===core?1:0,weight);
    const living=events.sample(now,awake&&growth===1&&!reduced.matches&&!selected&&root.dataset.configBusy!=="true");
    if(living&&living.at!==lastLiving){const source=branches.find(b=>b.domain===living.domain)?.position||origin;tide.pulse(source.x,source.y,now,.24);lastLiving=living.at;}
    const strength=living?Math.sin(Math.PI*living.progress):0;
    const drift=living?.type==="drift"?strength:0;
    const layout=layoutAt(now);
    coreOffset=point(layout.core.x-origin.x,layout.core.y-origin.y);
    translateMark(core,coreOffset);
    const p=point(layout.core.x+(reduced.matches?0:clamp((pointer.x-width/2)/Math.max(width/2,1),-1,1)*presence*6*s+drift*Math.cos(living?.phase||0)*5*s),layout.core.y+(reduced.matches?0:clamp((pointer.y-height/2)/Math.max(height/2,1),-1,1)*presence*5*s+drift*Math.sin(living?.phase||0)*4*s));
    ctx.clearRect(0,0,width,height);
    const waterFrame={width,height,time:t,core:p,...gesture,focus:focusRegion,confluence,
      presence:reduced.matches?0:presence,charge:reduced.matches?0:gesture.charge,
      motion:reduced.matches?point(0,0):gesture.motion,
      focused,awake:growth,waves:reduced.matches?[]:tide.sample(now)};
    if(!ocean.render(waterFrame))drawOceanFallback(ctx,waterFrame,optics);

    if(growth>0)for(const [index,branch] of branches.entries()){
      ctx.save();ctx.globalAlpha=growth;
      const active=selected?.dataset.domain===branch.domain||hover===branch.node;
      branch.focus=lerp(branch.focus,active?1:0,weight);
      const focus=branch.focus,color=palette[branch.domain];
      const progress=easedGrowth(growth);
      const local=living?.domain===branch.domain?strength:0;
      const endpoint=layout.nodes[index];
      const curve=prefixCurve(filament(p,endpoint,branch.bend,Math.sin(t*.48+branch.phase)*9*s),progress);
      const q=curve[3];
      projectNode(branch,q,progress,endpoint);
      // A luminous current has depth, a narrow crest, and a moving reflection.
      stroke(curve,color,.035+.025*focus,16*s);
      stroke(curve,color,.08+.08*focus,5*s);
      stroke(curve,color,.27+.27*focus,1.15*s);
      for(let j=0;j<2;j++){
        const c=prefixCurve(filament(point(p.x+Math.sin(j+branch.phase)*9*s,p.y+Math.cos(j+branch.phase)*9*s),endpoint,branch.bend+(j-1)*.028,Math.sin(t*.39+j+branch.phase)*12*s),progress);
        stroke(c,color,.09+.12*focus,.55);
      }
      const u=reduced.matches?.63:(t*.16+branch.phase/TAU)%1;
      glow(cubicAt(curve,u),11*s,color,.21+.2*focus);
      if(burst?.domain===branch.domain){
        const v=(now-burst.at)/1450;
        if(v>=0&&v<1)glow(cubicAt(curve,v),14*s,color,.52*Math.sin(Math.PI*v));
      }
      renderTerminal(branch,q,t,s,focus);
      if(extension&&selected===branch.node&&growth>.8)stroke(filament(q,extension,.12),color,.34*focus,1);
      if(local>0){
        if(living.type==="pulse")glow(cubicAt(curve,living.progress),12*s,color,.38*local);
        if(living.type==="bloom"){
          const stem=cubicAt(curve,.67),a=living.phase;
          const tip=point(stem.x+Math.cos(a)*20*s*local,stem.y+Math.sin(a)*20*s*local);
          stroke(filament(stem,tip,.28),color,.3*local,.65);
          glow(tip,7*s,color,.26*local);
        }
        if(living.type==="echo")membrane(q,(12+22*living.progress)*s,(10+16*living.progress)*s,t,color,.24*local,branch.phase);
      }
      ctx.restore();
    }
    if(growth===0)for(const [index,branch] of branches.entries())projectNode(branch,layout.core,0,layout.nodes[index]);
    const dirty=root.dataset.dirty==="true";
    const breath=1+.06*Math.sin(t*1.3)+.07*coreFocus;
    // Pearl at the convergence of the tides, not a static constellation.
    for(let i=0;i<4;i++){
      const radius=(35+i*13)*s*breath;
      membrane(p,radius,radius*(.7+.06*i),t*.6,optics.ring,.10+.025*(3-i),i*1.7);
    }
    glow(p,96*s*breath,dirty?optics.draftCore:optics.coreHalo,.27);
    glow(p,32*s,optics.pearl,.62);glow(p,11*s,optics.white,.94);
    dot(p,3*s,optics.white,.9);
    if(root.dataset.configBusy==="true"){
      const a=t*1.1,q=point(p.x+Math.cos(a)*49*s,p.y+Math.sin(a)*39*s);
      glow(q,9*s,optics.pearl,.42);dot(q,1.5*s,optics.ink,.8);
    }
    const elapsed=now-feedbackAt;
    if(!reduced.matches&&(feedback==="ok"||feedback==="err")&&elapsed>=0&&elapsed<1000){
      const u=elapsed/1000;
      const radius=(feedback==="err"?18+49*u:99-82*u)*s;
      membrane(p,radius,radius*.82,t,feedback==="err"?optics.danger:optics.pearl,.55*Math.sin(Math.PI*u),3);
    }
    if(root.dataset.optics!=="ready")root.dataset.optics="ready";
  }
  function projectNode(branch,q,progress,endpoint){
    // The position used for the light endpoint is also the button position.
    // The native layout is measured independently of its visual translation.
    const growing=awake&&!selected&&progress<1;
    const visual=growing?q:endpoint;
    const next=point(visual.x-branch.position.x,visual.y-branch.position.y);
    branch.offset=next;
    translateMark(branch.node,next);
    const opacity=growing?String(Math.max(0,(progress-.52)/.48)):"";
    if(branch.node.style.opacity!==opacity)branch.node.style.opacity=opacity;
    branch.node.toggleAttribute("data-arriving",growing&&progress<.82);
  }
  function resize(){
    const r=root.getBoundingClientRect(),d=Math.min(devicePixelRatio||1,1.75);
    width=r.width;height=r.height;
    if(!width||!height)return;
    ocean.resize(width,height,d);
    const cw=Math.round(width*d),ch=Math.round(height*d);
    if(canvas.width!==cw||canvas.height!==ch){canvas.width=cw;canvas.height=ch;}
    ctx.setTransform(d,0,0,d,0,0);
    const measuredCore=center(core,r);origin=point(measuredCore.x-coreOffset.x,measuredCore.y-coreOffset.y);branches.forEach(branch=>{const measured=center(branch.node,r);branch.position=point(measured.x-branch.offset.x,measured.y-branch.offset.y);});
    const heading=selected&&document.getElementById(selected.dataset.domain)?.querySelector(".branch-heading");
    const h=heading?.getBoundingClientRect();
    extension=h&&h.width?point(h.left-r.left-8,h.top+h.height/2-r.top):null;
    const region=selected&&document.getElementById(selected.dataset.domain)?.getBoundingClientRect();
    if(region&&region.width)focusRegion=point(region.left+region.width/2-r.left,region.top+region.height/2-r.top);
    else if(!selected&&focused<.01)focusRegion=origin;
    confluenceTarget=selected?branches.find(branch=>branch.node===selected)?.position||origin:origin;
    if(!focused||reduced.matches)confluence={...confluenceTarget};
    if(!document.hidden&&!suspended)draw(performance.now());
  }
  function tick(now){
    frame=0;
    if(suspended||document.hidden||reduced.matches)return;
    const lively=now-activityAt<1800||selected||hover||now-feedbackAt<1200||root.dataset.configBusy==="true"||(growth>0&&growth<1);
    if(now-last>(layoutMotion?16:lively?32:83)){draw(now);last=now;}
    frame=requestAnimationFrame(tick);
  }
  function sync(){
    if(frame)cancelAnimationFrame(frame);frame=0;
    events.reset(performance.now());tide.clear();input.reset();lastLiving=null;burst=null;lastDraw=0;
    if(layoutMotion){layoutMotion=null;root.removeAttribute("data-layout-moving");}
    if(suspended||document.hidden)return;
    draw(performance.now());if(!reduced.matches)frame=requestAnimationFrame(tick);
  }
  function interact(){activityAt=performance.now();if(reduced.matches&&!suspended&&!document.hidden)draw(activityAt);}
  const local=event=>{const r=root.getBoundingClientRect();return [event.clientX-r.left,event.clientY-r.top,performance.now(),Math.max(1,Math.min(r.width,r.height))];};
  const blank=target=>!target.closest(".mind-branch,button,input,select,textarea,a,summary,label,dialog");
  root.addEventListener("pointermove",event=>{
    if(!event.isPrimary||reduced.matches)return;
    input.move(...local(event));interact();
  },{passive:true});
  root.addEventListener("pointerdown",event=>{
    if(!event.isPrimary||event.button!==0||reduced.matches)return;
    // Navigation produces its own tide, while only bare water emits a release wave.
    if(blank(event.target)||event.target.closest(".core,.thought")){
      input.begin(event.pointerId,...local(event),blank(event.target)?(awake?"drag":true):false);
      interact();
    }
  },{passive:true});
  window.addEventListener("pointerup",event=>{
    if(!event.isPrimary||reduced.matches)return;
    const inside=root.contains(event.target);
    const pulse=input.end(event.pointerId,...local(event),inside);
    if(pulse)tide.pulse(pulse.x,pulse.y,performance.now(),pulse.amplitude);
    if(!inside||event.pointerType==="touch")input.leave();
    interact();
  },{passive:true});
  window.addEventListener("pointercancel",event=>{input.cancel(event.pointerId);input.leave();interact();},{passive:true});
  window.addEventListener("blur",()=>{input.reset();hover=null;interact();});
  root.addEventListener("pointerleave",()=>{input.leave();hover=null;interact();},{passive:true});
  [...anchors,core].forEach(node=>{
    const enter=()=>{hover=node;interact();};
    const leave=()=>{if(hover===node)hover=null;interact();};
    node.addEventListener("pointerenter",enter);node.addEventListener("pointerleave",leave);
    node.addEventListener("focus",enter);node.addEventListener("blur",leave);
  });
  const observer=new ResizeObserver(resize);observer.observe(root);observer.observe(root.querySelector(".thought-field"));observer.observe(core);anchors.forEach(node=>observer.observe(node));
  root.querySelectorAll(".branch-content").forEach(node=>observer.observe(node));
  const stateObserver=new MutationObserver(records=>{
    if(records.some(record=>record.attributeName==="data-feedback")){
      feedback=root.dataset.feedback;
      if(feedback==="ok"||feedback==="err"){feedbackAt=performance.now();if(!reduced.matches)tide.pulse(origin.x,origin.y,feedbackAt,feedback==="err"?-.55:.55);}
    }
    if(!reduced.matches&&records.some(record=>record.attributeName==="data-active-provider")&&root.dataset.activeProvider){
      burst={domain:"models",at:performance.now()};
    }
    interact();
  });
  stateObserver.observe(root,{attributes:true,attributeFilter:["data-dirty","data-feedback","data-agent-state","data-model-state","data-active-provider","data-perf-engine","data-sandbox-cloud","data-service-state","data-service-dirty","data-tools-dirty","data-config-busy","data-service-invalid"]});
  document.addEventListener("visibilitychange",sync);reduced.addEventListener("change",sync);
  window.addEventListener("pagehide",()=>{suspended=true;if(frame)cancelAnimationFrame(frame);frame=0;});
  window.addEventListener("pageshow",()=>{suspended=false;sync();});
  resize();sync();
  return {captureLayout,setNavigation(state,from=null){
    const wasAwake=awake,previous=selected;
    const oldOrigin=from?.core||origin;
    awake=state.awake;
    selected=anchors.find(node=>node.dataset.domain===state.domain)||null;
    // Direct domain routes are already awake; no hidden optical endpoints.
    if(selected&&!wasAwake)growth=1;
    // The responsive layout can change synchronously with navigation.
    // Clear the old projected translation before measuring its new geometry.
    coreOffset=zero();core.style.removeProperty("translate");
    for(const branch of branches){
      branch.offset=zero();
      branch.node.style.removeProperty("translate");
      branch.node.style.removeProperty("opacity");
      branch.node.removeAttribute("data-arriving");
    }
    if(!awake&&hover!==core)hover=null;
    activityAt=performance.now();
    const layoutChanged=Boolean(previous)!==Boolean(selected)||Boolean(layoutMotion);
    if(!reduced.matches&&from&&layoutChanged){
      layoutMotion={from,at:activityAt};
      root.setAttribute("data-layout-moving","");
    }else{
      layoutMotion=null;root.removeAttribute("data-layout-moving");
    }
    resize();
    if(!reduced.matches){
      if(wasAwake!==awake)tide.pulse(oldOrigin.x,oldOrigin.y,activityAt,awake?1:-.85);
      else if(previous!==selected){
        const anchor=branches.find(b=>b.node===(selected||previous))?.position||origin;
        tide.pulse(anchor.x,anchor.y,activityAt,selected ? .68 : -.48);
      }
    }
  }};
}
