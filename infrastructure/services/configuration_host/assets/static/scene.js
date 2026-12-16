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
  if(!ctx) return {setNavigation(){}};
  const style=getComputedStyle(root);
  const optics=Object.fromEntries(["models","service","tools","agent","online","fault","danger","draft","ambient","star","fiber","fiberGlow","ring","ringInner","draftCore","coreHalo","pearl","white","ink"].map(name=>[name,style.getPropertyValue("--optic-"+name.replace(/[A-Z]/g,c=>"-"+c.toLowerCase())).trim()]));
  const palette=optics;
  const reduced=matchMedia("(prefers-reduced-motion: reduce)");
  const anchors=nodes.filter(node=>!node.classList.contains("core"));
  const core=nodes.find(node=>node.classList.contains("core"));
  const stars=Array.from({length:110},()=>({x:Math.random(),y:Math.random(),r:.3+Math.random()*.9,phase:Math.random()*TAU}));
  const fibers=Array.from({length:48},(_,i)=>({angle:i*2.39996,phase:Math.random()*TAU,length:.45+Math.random()*.55}));
  const branches=anchors.map((node,i)=>({node,domain:node.dataset.domain,phase:Math.random()*TAU,bend:(i%2?1:-1)*(.13+Math.random()*.07),focus:0,position:point(0,0),offset:point(0,0)}));
  let origin=point(0,0), width=0,height=0,frame=0,last=0,selected=null,hover=null;
  let cursor=point(0,0),target=point(0,0),feedbackAt=-10000,feedback="",activityAt=0,burst=null,suspended=false;
  let lastDraw=0, coreFocus=0, growth=0, extension=null, awake=false;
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
    const t=reduced.matches?0:now/1000;
    const s=clamp(Math.min(width/690,height/510),.62,1.25);
    const frameElapsed=lastDraw?clamp(now-lastDraw,0,100):0;
    const dt=lastDraw?clamp(frameElapsed/16.7,0,5):1;
    lastDraw=now;
    growth=reduced.matches?Number(awake):branchGrowth(growth,awake,frameElapsed);
    const weight=reduced.matches?1:1-Math.pow(.91,dt);
    cursor.x=lerp(cursor.x,target.x,weight);cursor.y=lerp(cursor.y,target.y,weight);
    coreFocus=lerp(coreFocus,hover===core?1:0,weight);
    const living=events.sample(now,awake&&growth===1&&!reduced.matches&&!selected&&root.dataset.configBusy!=="true");
    const strength=living?Math.sin(Math.PI*living.progress):0;
    const drift=living?.type==="drift"?strength:0;
    const p=point(origin.x+(reduced.matches?0:cursor.x*9*s+drift*Math.cos(living?.phase||0)*5*s),origin.y+(reduced.matches?0:cursor.y*7*s+drift*Math.sin(living?.phase||0)*4*s));
    ctx.clearRect(0,0,width,height);
    glow(p,Math.min(width*.49,height*.5,340),optics.ambient,.22);
    for(const star of stars)dot(point(star.x*width,star.y*height),star.r,optics.star,.08+.19*(.5+.5*Math.sin(t*.31+star.phase)));
    for(let i=0;i<fibers.length;i++){
      const f=fibers[i],a=f.angle+.12*Math.sin(t*.43+f.phase),r=(27+44*f.length)*s*(1+.07*Math.sin(t*.9+f.phase));
      const q=point(p.x+Math.cos(a)*r,p.y+Math.sin(a)*r*.8);
      const a0=point(p.x+Math.cos(a+.65)*10*s,p.y+Math.sin(a+.65)*10*s);
      stroke(filament(a0,q,.32,3*Math.sin(t+f.phase)*s),optics.fiber,.13+.16*(.5+.5*Math.sin(t*.64+f.phase)),.65);
      if(i%4===0)glow(q,7*s,optics.fiberGlow,.19);
    }

    if(growth>0)for(const branch of branches){
      ctx.save();ctx.globalAlpha=growth;
      const active=selected?.dataset.domain===branch.domain||hover===branch.node;
      branch.focus=lerp(branch.focus,active?1:0,weight);
      const focus=branch.focus,color=palette[branch.domain];
      const progress=easedGrowth(growth);
      const local=living?.domain===branch.domain?strength:0;
      const curve=prefixCurve(filament(p,branch.position,branch.bend,Math.sin(t*.48+branch.phase)*9*s),progress);
      const q=curve[3];
      projectNode(branch,q,progress);
      stroke(curve,color,.24+.27*focus,1);
      for(let j=0;j<3;j++){
        const c=prefixCurve(filament(point(p.x+Math.sin(j+branch.phase)*9*s,p.y+Math.cos(j+branch.phase)*9*s),branch.position,branch.bend+(j-1)*.028,Math.sin(t*.39+j+branch.phase)*12*s),progress);
        stroke(c,color,.09+.12*focus,.55);
      }
      const u=reduced.matches?.63:(t*.11+branch.phase/TAU)%1;
      glow(cubicAt(curve,u),8*s,color,.17+.2*focus);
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
    if(growth===0)for(const branch of branches)projectNode(branch,origin,0);
    const dirty=root.dataset.dirty==="true";
    const breath=1+.06*Math.sin(t*1.3)+.07*coreFocus;
    membrane(p,51*s*breath,42*s*breath,t,optics.ring,.16,1.2);
    membrane(p,38*s*breath,32*s*breath,-t,optics.ringInner,.23,2.5);
    glow(p,80*s*breath,dirty?optics.draftCore:optics.coreHalo,.34);
    glow(p,28*s,optics.pearl,.67);glow(p,8*s,optics.white,.94);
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
  function projectNode(branch,q,progress){
    // When focused, navigation controls are already arranged in their final
    // accessible layout; during awakening, their labels follow the light.
    const moving=awake&&!selected&&progress<1;
    const next=moving?point(q.x-branch.position.x,q.y-branch.position.y):point(0,0);
    if(Math.abs(next.x-branch.offset.x)>.1||Math.abs(next.y-branch.offset.y)>.1){
      branch.offset=next;
      branch.node.style.translate=next.x+"px "+next.y+"px";
    }
    const opacity=moving?String(Math.max(0,(progress-.52)/.48)):"";
    if(branch.node.style.opacity!==opacity)branch.node.style.opacity=opacity;
    const arriving=moving&&progress<.82;
    branch.node.toggleAttribute("data-arriving",arriving);
  }
  function resize(){
    const r=root.getBoundingClientRect(),d=Math.min(devicePixelRatio||1,1.75);
    width=r.width;height=r.height;
    if(!width||!height)return;
    const cw=Math.round(width*d),ch=Math.round(height*d);
    if(canvas.width!==cw||canvas.height!==ch){canvas.width=cw;canvas.height=ch;}
    ctx.setTransform(d,0,0,d,0,0);
    origin=center(core,r);branches.forEach(branch=>{const measured=center(branch.node,r);branch.position=point(measured.x-branch.offset.x,measured.y-branch.offset.y);});
    const heading=selected&&document.getElementById(selected.dataset.domain)?.querySelector(".branch-heading");
    const h=heading?.getBoundingClientRect();
    extension=h&&h.width?point(h.left-r.left-8,h.top+h.height/2-r.top):null;
    if(!document.hidden&&!suspended)draw(performance.now());
  }
  function tick(now){
    frame=0;
    if(suspended||document.hidden||reduced.matches)return;
    const lively=now-activityAt<1800||selected||hover||now-feedbackAt<1200||root.dataset.configBusy==="true"||(growth>0&&growth<1);
    if(now-last>(lively?32:66)){draw(now);last=now;}
    frame=requestAnimationFrame(tick);
  }
  function sync(){
    if(frame)cancelAnimationFrame(frame);frame=0;
    events.reset(performance.now());burst=null;lastDraw=0;
    if(suspended||document.hidden)return;
    draw(performance.now());if(!reduced.matches)frame=requestAnimationFrame(tick);
  }
  function interact(){activityAt=performance.now();if(reduced.matches&&!suspended&&!document.hidden)draw(activityAt);}
  root.addEventListener("pointermove",event=>{
    const r=root.getBoundingClientRect();
    target=point(clamp((event.clientX-r.left-width/2)/Math.max(width/2,1),-1,1),clamp((event.clientY-r.top-height/2)/Math.max(height/2,1),-1,1));
    interact();
  });
  root.addEventListener("pointerleave",()=>{target=point(0,0);hover=null;interact();});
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
      if(feedback==="ok"||feedback==="err")feedbackAt=performance.now();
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
  return {setNavigation(state){
    awake=state.awake;
    selected=anchors.find(node=>node.dataset.domain===state.domain)||null;
    // The responsive layout can change synchronously with navigation.
    // Clear the old projected translation before measuring its new geometry.
    for(const branch of branches){
      branch.offset=point(0,0);
      branch.node.style.removeProperty("translate");
      branch.node.style.removeProperty("opacity");
      branch.node.removeAttribute("data-arriving");
    }
    if(!awake&&hover!==core)hover=null;
    activityAt=performance.now();
    resize();
  }};
}
