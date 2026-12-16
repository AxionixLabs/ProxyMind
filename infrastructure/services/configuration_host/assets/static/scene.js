import { createOcean, createTide, createTidalInput, createOceanLife, drawOceanLife, drawOceanFallback, depthPoint, sampleSymbiosis, coreExchange, lifeDisplacement, senseTidalInput } from "./ocean.js";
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
// Anchor the tidal path to the native layout while borrowing its local
// tangent from the same analytic field as the surrounding water.
export function tidalCurve(start,end,bend,phase,time,field){
  const dx=end.x-start.x,dy=end.y-start.y,len=Math.hypot(dx,dy);
  if(len<.001)return [start,start,end,end];
  const ux=dx/len,uy=dy/len,nx=-uy,ny=ux;
  const step=Math.min(12,len*.15);
  function slope(p){
    const a=field(point(p.x-ux*step,p.y-uy*step));
    const b=field(point(p.x+ux*step,p.y+uy*step));
    const vx=b.x-a.x,vy=b.y-a.y;
    return clamp((vx*nx+vy*ny)/Math.max(step,vx*ux+vy*uy),-.6,.6);
  }
  const drift=.09*Math.sin(time*.36+phase);
  const first=clamp(bend*1.8+slope(start)*.72+drift,-.8,.8);
  const last=clamp(-bend*.85+slope(end)*.72-drift*.5,-.8,.8);
  return [start,point(start.x+dx*.31+nx*len*.31*first,start.y+dy*.31+ny*len*.31*first),
    point(end.x-dx*.28-nx*len*.28*last,end.y-dy*.28-ny*len*.28*last),end];
}
// A bloom owns one bounded morphology until its entire current has retired.
// Samples never change during a frame, a resize or a domain switch.
export function sampleBloom(random=Math.random){
  const rand=()=>clamp(random(),0,1);
  return {
    x:(rand()*2-1)*3.2,y:(rand()*2-1)*4,
    bend:(rand()<.5?-1:1)*(.10+.24*rand()),
    phase:rand()*TAU,width:.84+.42*rand(),
    lag:rand()*.19,flow:.12+.14*rand(),
    pulse:rand(),breath:.65+.35*rand()
  };
}
export function bloomProgress(growth,lag){
  return easedGrowth(clamp((growth-lag)/(1-lag),0,1));
}
// A moving packet vanishes at each endpoint before repeating; no visible jump.
export function oceanSpatialCenter(core,region,width,height,focus){
  const f=clamp(focus,0,1);
  return {
    core:point(lerp(core.x,width*.5,f*.58),lerp(core.y,height*.48,f*.72)),
    confluence:point(lerp(core.x,region.x,f*.65),lerp(core.y,region.y,f*.65))
  };
}
export function bloomPulse(time,profile,offset=0){
  const u=((time*profile.flow+profile.pulse+offset)%1+1)%1;
  return {u,energy:Math.sin(Math.PI*u)**2};
}
// A tapered volume, sampled along the same curve as the terminal and pulses.
// A zero-length or interrupted path has no residual volume.
export function tidalRibbon(curve,scale,focus,time,phase,profile=null){
  const distance=Math.hypot(curve[3].x-curve[0].x,curve[3].y-curve[0].y);
  if(distance<.001)return [];
  const width=Math.min((11+5*clamp(focus,0,1))*scale*(profile?.width??1),distance*.14);
  return Array.from({length:25},(_,i)=>{
    const u=i/24,p=cubicAt(curve,u);
    const [a,b,c,d0]=curve,v=1-u;
    const dx=3*(v*v*(b.x-a.x)+2*v*u*(c.x-b.x)+u*u*(d0.x-c.x));
    const dy=3*(v*v*(b.y-a.y)+2*v*u*(c.y-b.y)+u*u*(d0.y-c.y));
    const d=Math.max(.00001,Math.hypot(dx,dy));
    const taper=i===0||i===24?0:Math.sin(Math.PI*u)**.8;
    const w=width*taper*(profile ? .76+.18*Math.sin(u*9-time*.85+phase)+.06*Math.sin(u*17+time*.46+phase) : .83+.17*Math.sin(u*9-time*.65+phase));
    return {p,n:point(-dy/d,dx/d),width:w,u};
  });
}
export function drawTidalRibbon(ctx,samples,colors,focus,time,phase){
  if(samples.length<2)return;
  const f=clamp(focus,0,1);
  function band(items,size,offset,color,alpha){
    ctx.beginPath();
    for(let i=0;i<items.length;i++){
      const {p,n,width}=items[i],d=width*(offset+size);
      if(i===0)ctx.moveTo(p.x+n.x*d,p.y+n.y*d);else ctx.lineTo(p.x+n.x*d,p.y+n.y*d);
    }
    for(let i=items.length-1;i>=0;i--){
      const {p,n,width}=items[i],d=width*(offset-size);
      ctx.lineTo(p.x+n.x*d,p.y+n.y*d);
    }
    ctx.closePath();ctx.fillStyle=rgba(color,alpha);ctx.fill();
  }
  band(samples,1,0,colors.water,.055+.035*f);
  band(samples,.48,.08,colors.light,.072+.052*f);
  // Three intermittent reflections inside the volume, not parallel wires.
  for(let i=0;i<3;i++){
    const start=2+i*7,part=samples.slice(start,start+8);
    const energy=.55+.45*Math.sin(time*.7+i*1.9+phase);
    band(part,.075,.14*Math.sin(time*.45+i+phase),colors.light,(.12+.12*f)*energy);
  }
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
// The branch-to-content link uses the current strength when interrupted.
// A zero target retires the link without retaining any DOM or credentials.
const linkTiming=Object.freeze({grow:280,retire:220});
export function contentLink(value,target,elapsed){
  const step=Math.max(0,elapsed)/(target?linkTiming.grow:linkTiming.retire);
  return clamp(value+(target?step:-step),0,1);
}
// Retarget the existing phases, then share one optical budget across
// incoming and retiring branches. No transition owns the navigation state.
export function transferBranches(phases,selected,elapsed,reduced=false){
  const next=phases.map((value,index)=>reduced?Number(index===selected):contentLink(value,index===selected,elapsed));
  const energy=next.map(easedGrowth),budget=Math.max(1,energy.reduce((sum,value)=>sum+value,0));
  return next.map((phase,index)=>({phase,weight:energy[index]/budget}));
}
// One phase grows the connection and then its peripheral seam.
export function branchMorphology(progress){
  const u=clamp(progress,0,1);
  return {connection:easedGrowth(u/.64),seam:easedGrowth((u-.64)/.36)};
}
export function branchSeam(heading,content,root){
  if(!heading?.width||!heading.height||!content?.width||!content.height)return null;
  const start=point(heading.left-root.left+2.5,heading.top-root.top+heading.height/2);
  const x=content.left-root.left+1;
  const endY=Math.max(start.y,Math.min(content.bottom-root.top-5,content.top-root.top+104,root.height-5));
  if(endY<=start.y+2)return null;
  const dy=endY-start.y;
  return [start,point(start.x,start.y+dy*.24),point(x,endY-dy*.28),point(x,endY)];
}
// Geometry is derived from visible, native content; no duplicate UI or timers.
const embodimentSelectors=Object.freeze({
  service:".perception-lens",
  tools:".capability",
  agent:".resonance-mark"
});
const anchorLimit=Object.freeze({models:3,tools:2,service:1,agent:1});
const anchorReach=180;
function visibleAnchor(rect,content){
  return rect.width>0&&rect.height>0&&rect.left>=content.left-1&&rect.right<=content.right+1&&
    rect.top>=content.top&&rect.bottom<=content.bottom&&rect.top<=content.top+anchorReach;
}
// Model rows are maintained in document/grid order by preferences.js.
// Seek to the visible interval, then stop after the leading optical anchors.
export function measureModelAnchors(rows,content){
  if(!content?.width||!content.height)return [];
  let lo=0,hi=rows.length;
  while(lo<hi){
    const mid=(lo+hi)>>>1;
    if(rows[mid].getBoundingClientRect().bottom<=content.top)lo=mid+1;else hi=mid;
  }
  const targets=[];
  const limit=Math.min(content.bottom,content.top+anchorReach);
  for(let i=lo;i<rows.length&&targets.length<anchorLimit.models;i++){
    const row=rows[i],rect=row.getBoundingClientRect();
    if(rect.top>limit)break;
    const anchor=row.querySelector(".synapse-orb")?.getBoundingClientRect();
    if(anchor&&visibleAnchor(anchor,content))targets.push(anchor);
  }
  return targets;
}
export function branchEmbodiment(domain,heading,content,root,targets=[]){
  const base=branchSeam(heading,content,root);
  if(!base)return null;
  const start=base[0],left=content.left-root.left;
  const bottom=Math.min(content.bottom-root.top,root.height)-5;
  const visible=targets.filter(rect=>visibleAnchor(rect,content)&&rect.bottom-root.top<=bottom+5)
    .sort((a,b)=>a.top-b.top).slice(0,anchorLimit[domain]??1);
  if(!visible.length)return {trunk:base,sprouts:[]};
  const center=rect=>point(rect.left-root.left+rect.width/2,rect.top-root.top+rect.height/2);
  if(domain==="service"||domain==="agent"){
    const end=center(visible[0]);
    if(end.y<=start.y)return {trunk:base,sprouts:[]};
    const dy=end.y-start.y;
    const trunk=[start,point(start.x,start.y+dy*.38),point(Math.min(start.x,end.x),end.y),end];
    return {trunk,sprouts:[]};
  }
  if(domain!=="models"&&domain!=="tools")return {trunk:base,sprouts:[]};
  // Models grow a short branching stem; Tools split into two restrained
  // tributaries in the leading padding of their native capability rows.
  const gutter=Math.max(1,left-2);
  const endpoints=visible.map(rect=>{
    const p=center(rect);
    return domain==="tools"?point(rect.left-root.left+3,p.y):p;
  }).filter(p=>p.y>start.y+2&&p.y<=bottom);
  if(!endpoints.length)return {trunk:base,sprouts:[]};
  const last=endpoints[endpoints.length-1],dy=last.y-start.y;
  // Models are grown, not wired. Branches leave the stem upstream and
  // enter each organ on a gentle diagonal. Keep all geometry in the
  // leading gutter; native controls and the Tools instrument stay fixed.
  const colony=domain==="models";
  const lead=end=>colony?Math.min(20,Math.max(3,(end.x-gutter)*.55),(end.y-start.y)*.35):0;
  const terminalY=last.y-lead(last),span=terminalY-start.y;
  const trunk=colony
    ?[start,point(gutter,start.y+span*.28),point(gutter+4,terminalY-span*.32),point(gutter+4,terminalY)]
    :[start,point(gutter,start.y+dy*.16),point(gutter,last.y-dy*.28),point(gutter,last.y)];
  const sprouts=endpoints.map(end=>{
    const junctionY=end.y-lead(end);
    let lo=0,hi=1;
    for(let i=0;i<12;i++){
      const mid=(lo+hi)/2;
      if(cubicAt(trunk,mid).y<junctionY)lo=mid;else hi=mid;
    }
    const at=(lo+hi)/2,from=cubicAt(trunk,at),dx=end.x-from.x;
    // Invert the trunk easing once during geometry measurement.
    lo=0;hi=1;
    for(let i=0;i<12;i++){const mid=(lo+hi)/2;if(easedGrowth(mid)<at)lo=mid;else hi=mid;}
    const arrival=.72*(lo+hi)/2;
    const rise=end.y-from.y;
    return {arrival,curve:colony
      ?[from,point(from.x+dx*.14,from.y+rise*.6),point(end.x-dx*.28,end.y-rise*.2),end]
      :[from,point(from.x+dx*.34,from.y),point(end.x-dx*.24,end.y-2),end]};
  });
  return {trunk,sprouts};
}
// Each tributary waits for the trunk to reach its origin, then grows over
// the remaining phase. Retraction uses the same continuous projection.
export function embodimentFrame(body,progress){
  if(!body)return [];
  const u=clamp(progress,0,1),trunk=easedGrowth(u/.72);
  const paths=[{curve:prefixCurve(body.trunk,trunk),strength:trunk}];
  for(const sprout of body.sprouts){
    const strength=easedGrowth((u-sprout.arrival)/Math.max(.001,1-sprout.arrival));
    if(strength>0)paths.push({curve:prefixCurve(sprout.curve,strength),strength});
  }
  return paths;
}
// A hidden outgoing domain no longer has measurable DOM geometry. Its
// optical-only snapshot follows viewport coordinates until retirement.
export function remapEmbodiment(body,sx,sy){
  if(!body)return null;
  const map=curve=>curve.map(p=>point(p.x*sx,p.y*sy));
  return {trunk:map(body.trunk),sprouts:body.sprouts.map(s=>({arrival:s.arrival,curve:map(s.curve)}))};
}
export function readingRegion(heading,content){
  const rects=[heading,content].filter(r=>r&&r.width>0&&r.height>0);
  if(!rects.length)return null;
  const left=Math.min(...rects.map(r=>r.left)),right=Math.max(...rects.map(r=>r.right));
  const top=Math.min(...rects.map(r=>r.top)),bottom=Math.max(...rects.map(r=>r.bottom));
  return point((left+right)/2,(top+bottom)/2);
}
// A fold retires content links before returning the outer currents.
export function dissolutionGrowth(value,awake,phases,elapsed,reduced=false){
  if(reduced)return Number(awake);
  const dt=Math.max(0,elapsed);
  return branchGrowth(value,awake,awake?dt:Math.max(0,dt-linkTiming.retire*Math.max(0,...phases)));
}
function settleScalar(value,target,weight){
  const next=lerp(value,target,weight);
  return Math.abs(next-target)<.001?target:next;
}
// A single bounded growth value drives all four tidal branches.
export function branchGrowth(value, awake, elapsedMs) {
  const step=Math.max(0,elapsedMs)/360;
  return clamp(value+(awake?step:-step),0,1);
}

// Continuous layout and active gestures get priority; a settled editor does
// not need a full-speed ocean. The one scene clock owns all render cadence.
// Bound the front canvas independently of the lower-resolution water shader.
export function scenePixelRatio(width,height,dpr=1){
  return Math.min(Math.max(.5,dpr),1.75,Math.sqrt(3000000/Math.max(1,width*height)));
}
export function sceneInterval({moving=false,gesturing=false,active=false,focused=false}={}){
  return moving?16:gesturing?24:active?32:focused?66:83;
}
// A continuously varying organic rhythm, advanced only by the scene clock.
// Smooth segment integration keeps the optical timeline independent of frame cadence.
export function createLivingRhythm(random=Math.random){
  const rand=()=>clamp(random(),0,.999999);
  const profile=()=>({rate:.76+rand()*.44,breath:rand()*2-1});
  let from={rate:1,breath:0},to=profile(),duration=5000+rand()*7000,age=0,time=0,arousal=0;
  const integral=u=>u*u*u-.5*u*u*u*u;
  function sample(elapsed,activity=0){
    const dt=clamp(elapsed,0,100),target=clamp(activity,0,1);
    arousal=lerp(arousal,target,1-Math.exp(-dt/(target>arousal?380:2400)));
    let remaining=dt;
    while(remaining>0){
      const step=Math.min(remaining,duration-age),a=age/duration,b=(age+step)/duration;
      time+=(from.rate*step+(to.rate-from.rate)*duration*(integral(b)-integral(a)))/1000;
      age+=step;remaining-=step;
      if(age>=duration){
        from=to;to=profile();duration=5000+rand()*7000;age=0;
      }
    }
    const u=easedGrowth(age/duration);
    return {time,rate:lerp(from.rate,to.rate,u),breath:lerp(from.breath,to.breath,u),arousal};
  }
  return {sample,clearArousal(){arousal=0;}};
}
// A single bounded body supplies the shell, internal illumination and loading
// trajectory. Its optical deformation never changes the native hit target.
export function pearlGeometry({center,time=0,scale=1,focus=0,pressure=0,compact=0,tilt={x:0,y:0},markRadius=Infinity,rhythm=null,environment=0}){
  const f=clamp(focus,0,1),p=clamp(pressure,0,1),k=clamp(compact,0,1);
  const size=clamp(scale,.62,1.25);
  const breathing=rhythm?clamp(rhythm.breath,-1,1):Math.sin(time*1.15);
  const vitality=rhythm?clamp(rhythm.arousal,0,1):0;
  const sensing=clamp(environment,0,1);
  const r=Math.min((33-11*k)*size,Math.max(1,markRadius)*.80)*(1+.035*breathing+.025*vitality+.018*sensing+.055*f-.14*p);
  const rx=r*(1+.075*p),ry=r*(.91-.075*p);
  const direction={x:clamp(tilt.x,-1,1),y:clamp(tilt.y,-1,1)};
  const highlight=point(center.x+rx*(-.26+.11*direction.x),center.y+ry*(-.34+.11*direction.y));
  const nucleus=point(center.x+rx*(.08*Math.sin(time*.71)+.12*direction.x),center.y+ry*(.055*Math.cos(time*.61)+.12*direction.y));
  const shell=Array.from({length:65},(_,i)=>{
    const a=i/64*TAU;
    const ripple=1+.045*Math.sin(3*a+time*.68)+.025*Math.cos(5*a-time*.46);
    return point(center.x+Math.cos(a)*rx*ripple,center.y+Math.sin(a)*ry*ripple);
  });
  return {center,rx,ry,highlight,nucleus,shell,halo:rx*2.65,energy:clamp(.74+.13*f+.11*p+.015*vitality+.035*sensing,0,1)};
}
export function drawPearl(ctx,body,colors,dirty=false){
  const {center,rx,ry,highlight,nucleus,shell,halo,energy}=body;
  const field=dirty?colors.draftCore:colors.coreHalo;
  function gradient(p,r,stops){
    const g=ctx.createRadialGradient(p.x,p.y,0,p.x,p.y,r);
    for(const [at,color,alpha] of stops)g.addColorStop(at,rgba(color,alpha));
    return g;
  }
  function wash(p,r,stops){
    ctx.fillStyle=gradient(p,r,stops);
    ctx.fillRect(p.x-r,p.y-r,r*2,r*2);
  }
  function trace(points){
    ctx.beginPath();
    points.forEach((p,i)=>i?ctx.lineTo(p.x,p.y):ctx.moveTo(p.x,p.y));
  }
  ctx.save();
  // Broad light spill, a translucent body and one asymmetric reflective rim.
  wash(center,halo,[[0,field,.22],[.38,field,.11],[1,field,0]]);
  trace(shell);ctx.closePath();
  ctx.fillStyle=gradient(highlight,rx*1.65,[[0,colors.pearl,.30],[.36,field,.24],[.72,colors.oceanWater,.28],[1,colors.oceanDeep,.38]]);
  ctx.fill();
  ctx.strokeStyle=rgba(colors.ring,.29);ctx.lineWidth=.65;ctx.stroke();
  // The highlight tapers along the real surface instead of drawing concentric rings.
  for(let i=0;i<16;i++){
    const a=shell[32+i],b=shell[33+i];
    const strength=Math.sin(Math.PI*(i+.5)/16);
    ctx.beginPath();ctx.moveTo(a.x,a.y);ctx.lineTo(b.x,b.y);
    ctx.strokeStyle=rgba(colors.pearl,.46*strength);ctx.lineWidth=.65+.7*strength;ctx.stroke();
  }
  wash(nucleus,rx*.69,[[0,colors.white,energy],[.20,colors.pearl,.58*energy],[.53,field,.20],[1,field,0]]);
  wash(highlight,rx*.30,[[0,colors.white,.62],[.3,colors.pearl,.26],[1,colors.pearl,0]]);
  // A subdued opposite reflection gives the shell thickness.
  const back=point(center.x+rx*.34,center.y+ry*.44);
  wash(back,rx*.31,[[0,colors.oceanLight,.19],[1,colors.oceanLight,0]]);
  ctx.restore();
}
// Project the local flow onto a restrained, quantized material angle.
// Quantization avoids continuous style invalidation while reading.
export function refractionAngle(field,center,previous=null){
  const a=field(point(center.x-12,center.y)),b=field(point(center.x+12,center.y));
  const dx=b.x-a.x,dy=b.y-a.y;
  if(!Number.isFinite(dx+dy)||Math.hypot(dx,dy)<.001)return 150;
  const tilt=clamp(Math.atan2(dy,Math.max(1,Math.abs(dx)))*180/Math.PI,-30,30);
  const angle=150+tilt;
  if(previous!==null&&Math.abs(angle-previous)<7)return previous;
  return 150+Math.round(tilt/10)*10;
}
export function createScene(root,nodes,isBlank) {
  const canvas=document.getElementById("consciousness");
  const ctx=canvas.getContext("2d");
  if(!ctx){root.dataset.oceanRenderer="css";return {captureLayout(){return null;},setNavigation(){}};}
  const style=getComputedStyle(root);
  const optics=Object.fromEntries(["models","service","tools","agent","online","fault","danger","draft","ring","draftCore","coreHalo","pearl","white","ink","oceanDeep","oceanWater","oceanLight"].map(name=>[name,style.getPropertyValue("--optic-"+name.replace(/[A-Z]/g,c=>"-"+c.toLowerCase())).trim()]));
  const tide=createTide(),input=createTidalInput(),life=createOceanLife(),rhythm=createLivingRhythm();
  let ocean;
  // Context restoration and loss invalidate only the optical layer.
  ocean=createOcean(document.getElementById("ocean"),root,optics,()=>{if(ocean)invalidateOptics();});
  const reduced=matchMedia("(prefers-reduced-motion: reduce)");
  const anchors=nodes.filter(node=>!node.classList.contains("core"));
  const core=nodes.find(node=>node.classList.contains("core"));
  const branches=anchors.map(node=>({node,domain:node.dataset.domain,section:document.getElementById(node.dataset.domain),profile:sampleBloom(),focus:0,link:0,linkEnd:null,seam:null,position:point(0,0),offset:point(0,0)}));
  let origin=point(0,0), width=0,height=0,frame=0,selected=null,hover=null,keyboardFocus=null;
  let feedbackAt=-10000,feedback="",activityAt=0,burst=null,suspended=false;
  let lastDraw=0, coreFocus=0, growth=0, awake=false;
  let focusRegion=point(0,0),focusTarget=point(0,0),focused=0,confluence=point(0,0),confluenceTarget=point(0,0);
  let layoutMotion=null,coreOffset=point(0,0),coreMarkRadius=48;
  const zero=()=>point(0,0);
  const highlighted=node=>hover===node||keyboardFocus===node;
  let gestureActive=false,pressOwner=null,pressId=null,geometryDirty=false,materialAngle=null;
  // Only decorative ink consumes this projection. Native controls become
  // interactive immediately, and the canvas remains the sole clock for growth.
  function projectInstrument(branch,progress){
    const section=branch?.section;
    if(!section)return;
    const property="--instrument-growth";
    const value=progress===null?"":String(Math.round(branchMorphology(progress).seam*100)/100);
    if(section.style.getPropertyValue(property)===value)return;
    if(value==="")section.style.removeProperty(property);
    else section.style.setProperty(property,value);
  }
  function captureLayout(){
    const r=root.getBoundingClientRect();
    return {core:center(core,r),nodes:branches.map(branch=>center(branch.node,r))};
  }
  function translateMark(node,offset){
    const value=offset.x===0&&offset.y===0?"":offset.x+"px "+offset.y+"px";
    if(node.style.translate!==value)node.style.translate=value;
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
  function renderTerminal(branch,p,t,s,focus,pressure=0){
    const {domain,profile}=branch,{phase}=profile,color=optics[domain];
    const breathing=reduced.matches?1:1+.09*profile.breath*Math.sin(t*.9+phase);
    const r=(13+4*focus)*s*(1-.13*pressure)*breathing;
    glow(p,43*s,color,.11+.18*focus+.09*pressure);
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
    if(geometryDirty)measureLayout();
    if(width<=0||height<=0)return;
    const s=clamp(Math.min(width/690,height/510),.62,1.25);
    const frameElapsed=lastDraw?clamp(now-lastDraw,0,100):0;
    const dt=lastDraw?clamp(frameElapsed/16.7,0,5):1;
    lastDraw=now;
    growth=dissolutionGrowth(growth,awake,branches.map(b=>b.link),frameElapsed,reduced.matches);
    const weight=reduced.matches?1:1-Math.pow(.91,dt);
    const gesture=input.sample(now,frameElapsed);
    const activity=Math.max(gesture.charge,Math.min(1,Math.hypot(gesture.motion.x,gesture.motion.y)*.7),root.dataset.configBusy==="true"?.65:0,now-activityAt<700?.22:0);
    const livingRhythm=reduced.matches?{time:0,breath:0,arousal:0}:rhythm.sample(frameElapsed,activity);
    const t=livingRhythm.time;
    gestureActive=gesture.charge>.02||Math.hypot(gesture.motion.x,gesture.motion.y)>.025;
    if(pressId===null&&gesture.charge<.01)pressOwner=null;
    focused=settleScalar(focused,selected?1:0,weight);
    focusRegion=point(lerp(focusRegion.x,focusTarget.x,weight),lerp(focusRegion.y,focusTarget.y,weight));
    confluence.x=lerp(confluence.x,confluenceTarget.x,weight);
    confluence.y=lerp(confluence.y,confluenceTarget.y,weight);
    coreFocus=lerp(coreFocus,highlighted(core)?1:0,weight);
    const calm=!reduced.matches&&!selected&&!layoutMotion&&focused===0&&
      (awake?growth===1:growth===0)&&!branches.some(b=>b.link>0)&&root.dataset.configBusy!=="true"&&
      gesture.charge<.04&&Math.hypot(gesture.motion.x,gesture.motion.y)<.12&&now-activityAt>1800;
    if(burst&&now-burst.at>=1450)burst=null;
    const living=life.sample(now,calm,{width,height});
    const layout=layoutAt(now);
    coreOffset=point(layout.core.x-origin.x,layout.core.y-origin.y);
    translateMark(core,coreOffset);
    const sensing=senseTidalInput(gesture,layout.core,width,height,focused);
    const p=point(layout.core.x+(reduced.matches?0:sensing.tilt.x*6*s),layout.core.y+(reduced.matches?0:sensing.tilt.y*5*s));
    ctx.clearRect(0,0,width,height);
    const spatial=oceanSpatialCenter(p,focusRegion,width,height,focused);
    const waterFrame={width,height,time:t,core:spatial.core,...gesture,focus:focusRegion,
      confluence:point(lerp(confluence.x,spatial.confluence.x,focused*.7),lerp(confluence.y,spatial.confluence.y,focused*.7)),
      presence:reduced.matches?0:sensing.waterPresence,charge:reduced.matches?0:gesture.charge*(1-.85*focused),
      motion:reduced.matches?point(0,0):gesture.motion,
      focused,awake:growth,life:reduced.matches?null:living,waves:reduced.matches?[]:tide.sample(now)};
    const symbiosis=sampleSymbiosis(waterFrame,livingRhythm);
    waterFrame.exchange=symbiosis.exchange;
    if(!ocean.render(waterFrame))drawOceanFallback(ctx,waterFrame,optics);
    drawOceanLife(ctx,waterFrame,optics);

    const span=Math.max(1,Math.min(width,height));
    const cx=(spatial.core.x-width/2)/span,cy=(spatial.core.y-height/2)/span;
    // The middle depth supplies direction in the ocean's actual coordinates.
    const field=pos=>{
      const x=(pos.x-width/2)/span,y=(pos.y-height/2)/span;
      const coupled=coreExchange(x,y,cx,cy,symbiosis.exchange);
      const livingPoint=lifeDisplacement(x,y,waterFrame.life,width/span,height/span);
      const mapped=depthPoint(x,y,coupled.x+livingPoint.x-2*x,coupled.y+livingPoint.y-2*y,t,cx,cy,growth,1);
      return point(width/2+mapped.x*span,height/2+mapped.y*span);
    };
    if(selected){
      const angle=reduced.matches?150:refractionAngle(field,focusRegion,materialAngle);
      if(angle!==materialAngle){
        root.style.setProperty("--refraction-angle",angle+"deg");
        materialAngle=angle;
      }
    }else if(materialAngle!==null){
      root.style.removeProperty("--refraction-angle");
      materialAngle=null;
    }
    const selectedIndex=branches.findIndex(b=>b.node===selected&&b.linkEnd);
    const transfer=transferBranches(branches.map(b=>b.link),selectedIndex,frameElapsed,reduced.matches);
    if(selected){
      const index=branches.findIndex(b=>b.node===selected);
      if(index>=0)projectInstrument(branches[index],reduced.matches||selectedIndex<0?1:transfer[index].phase);
    }
    if(growth>0)for(const [index,branch] of branches.entries()){
      ctx.save();ctx.globalAlpha=growth;
      const active=selected===branch.node||highlighted(branch.node);
      branch.focus=settleScalar(branch.focus,active?1:0,weight);
      const focus=branch.focus,color=optics[branch.domain];
      const {profile}=branch,{bend,phase}=profile;
      const progress=bloomProgress(growth,profile.lag);
      const endpoint=layout.nodes[index];
      const curve=prefixCurve(tidalCurve(p,endpoint,bend,phase,t,field),progress);
      const q=curve[3];
      projectNode(branch,q,progress,endpoint);
      if(progress>0){
        const ribbon=tidalRibbon(curve,s,focus,t,phase,profile);
        drawTidalRibbon(ctx,ribbon,{water:optics.oceanLight,light:color},focus,t,phase);
        const packet=reduced.matches?{u:.63,energy:.65}:bloomPulse(t,profile);
        glow(cubicAt(curve,packet.u),12*s,color,(.22+.18*focus)*packet.energy);
        if(!reduced.matches){
          const echo=bloomPulse(t,profile,.43);
          glow(cubicAt(curve,echo.u),7*s,color,.14*echo.energy);
        }
      }
      // A growing terminal gathers energy as it reaches its native hit target.
      const arrival=easedGrowth(progress/.7);
      glow(q,19*s,color,(.16+.12*focus)*arrival);
      if(burst?.domain===branch.domain){
        const v=(now-burst.at)/1450;
        if(v>=0&&v<1)glow(cubicAt(curve,v),14*s,color,.52*Math.sin(Math.PI*v));
      }
      ctx.save();ctx.globalAlpha=growth*arrival;
      renderTerminal(branch,q,t,s,focus,pressOwner===branch.node?gesture.charge:0);
      ctx.restore();
      const linked=index===selectedIndex;
      branch.link=transfer[index].phase;
      if(branch.linkEnd&&branch.link>0){
        ctx.save();ctx.globalAlpha=growth*transfer[index].weight;
        const {connection,seam}=branchMorphology(branch.link);
        const trace=prefixCurve(tidalCurve(q,branch.linkEnd,.12,phase,t,field),connection);
        drawTidalRibbon(ctx,tidalRibbon(trace,s*.48,focus,t,phase),{water:optics.oceanLight,light:color},focus*connection,t,phase);
        glow(trace[3],5*s,color,.12*connection);
        if(branch.seam&&seam>0){
          for(const {curve:edge,strength} of embodimentFrame(branch.seam,seam)){
            stroke(edge,color,.17*strength*seam,1);
            if(strength<1)glow(edge[3],4*s,color,.10*strength*(1-strength));
          }
        }
        ctx.restore();
      }else if(!linked){branch.linkEnd=null;branch.seam=null;}
      ctx.restore();
    }
    if(growth===0)for(const [index,branch] of branches.entries()){
      projectNode(branch,layout.core,0,layout.nodes[index]);
      branch.focus=0;branch.link=0;branch.linkEnd=null;branch.seam=null;
    }
    const dirty=root.dataset.dirty==="true";
    const corePressure=pressOwner===core?gesture.charge:0;
    const pearl=pearlGeometry({center:p,time:t,scale:s,focus:coreFocus,pressure:corePressure,compact:focused,markRadius:coreMarkRadius,rhythm:livingRhythm,environment:clamp(symbiosis.energy+sensing.proximity*.12,0,1),
      tilt:reduced.matches?zero():point(sensing.tilt.x+symbiosis.tilt.x*.45,sensing.tilt.y+symbiosis.tilt.y*.45)});
    drawPearl(ctx,pearl,optics,dirty);
    if(root.dataset.configBusy==="true"){
      const a=t*1.1,q=point(p.x+Math.cos(a)*pearl.rx*1.36,p.y+Math.sin(a)*pearl.ry*1.36);
      glow(q,7*s,optics.pearl,.42);dot(q,1.5*s,optics.ink,.8);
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
    branch.node.toggleAttribute("data-arriving",growing&&progress<.98);
  }
  function measureLayout(){
    geometryDirty=false;
    const r=root.getBoundingClientRect(),d=scenePixelRatio(r.width,r.height,devicePixelRatio||1);
    const dimensionsChanged=width!==r.width||height!==r.height;
    if(dimensionsChanged&&width&&height&&r.width&&r.height){
      if(layoutMotion)layoutMotion={from:captureLayout(),at:performance.now()};
      const sx=r.width/width,sy=r.height/height;
      for(const branch of branches){
        if(branch.node===selected||!branch.linkEnd)continue;
        branch.linkEnd=point(branch.linkEnd.x*sx,branch.linkEnd.y*sy);
        branch.seam=remapEmbodiment(branch.seam,sx,sy);
      }
    }
    width=r.width;height=r.height;
    if(!width||!height)return;
    ocean.resize(width,height,d);
    const cw=Math.round(width*d),ch=Math.round(height*d);
    if(canvas.width!==cw||canvas.height!==ch){canvas.width=cw;canvas.height=ch;}
    ctx.setTransform(d,0,0,d,0,0);
    const coreMark=(core.querySelector('.core-mark')||core).getBoundingClientRect();
    coreMarkRadius=Math.max(1,Math.min(coreMark.width,coreMark.height)/2);
    const measuredCore=center(core,r);origin=point(measuredCore.x-coreOffset.x,measuredCore.y-coreOffset.y);branches.forEach(branch=>{const measured=center(branch.node,r);branch.position=point(measured.x-branch.offset.x,measured.y-branch.offset.y);});
    const section=selected&&document.getElementById(selected.dataset.domain);
    const heading=section?.querySelector(".branch-heading h2")?.getBoundingClientRect();
    const content=section?.querySelector(".branch-content")?.getBoundingClientRect();
    const region=readingRegion(heading,content);
    const branch=branches.find(b=>b.node===selected);
    if(branch&&heading?.width){
      branch.linkEnd=point(heading.left-r.left+2.5,heading.top+heading.height/2-r.top);
      const targets=branch.domain==="models"
        ?(section.dataset.editing==="true"
          ?[...section.querySelectorAll(".property-domain i")].map(node=>node.getBoundingClientRect())
          :measureModelAnchors(section.querySelectorAll(".provider-row"),content))
        :[...section.querySelectorAll(embodimentSelectors[branch.domain])].map(node=>node.getBoundingClientRect());
      branch.seam=branchEmbodiment(branch.domain,heading,content,r,targets);
    }
    if(region){
      focusTarget=point(region.x-r.left,region.y-r.top);
      if(!focused||reduced.matches)focusRegion={...focusTarget};
    }else if(!selected){
      focusTarget=origin;
      if(focused===0||reduced.matches)focusRegion={...origin};
    }
    confluenceTarget=branch?.position||origin;
    if(!focused||reduced.matches)confluence={...confluenceTarget};
  }
  function invalidateGeometry(){geometryDirty=true;invalidateOptics();}
  function tick(now){
    frame=0;
    if(suspended||document.hidden)return;
    // matchMedia.matches may change before its asynchronous change event.
    // Settle immediately rather than silently abandoning the last frame.
    if(reduced.matches){sync();return;}
    const moving=Boolean(layoutMotion)||(awake?growth<1:growth>0)||branches.some(b=>b.node===selected?b.linkEnd&&b.link<1:b.link>0);
    const active=now-activityAt<1800||now-feedbackAt<1200||root.dataset.configBusy==="true";
    const interval=sceneInterval({moving,gesturing:gestureActive,active,focused:Boolean(selected)});
    if(geometryDirty||!lastDraw||now-lastDraw>=interval-.5)draw(now);
    frame=requestAnimationFrame(tick);
  }
  function sync(){
    if(frame)cancelAnimationFrame(frame);frame=0;
    const now=performance.now();
    life.reset(now);tide.clear();input.reset();rhythm.clearArousal();
    burst=null;feedbackAt=-10000;activityAt=now;lastDraw=0;gestureActive=false;pressOwner=null;pressId=null;hover=null;
    keyboardFocus=[...anchors,core].includes(document.activeElement)?document.activeElement:null;
    if(layoutMotion){layoutMotion=null;root.removeAttribute("data-layout-moving");}
    growth=Number(awake);focused=Number(Boolean(selected));
    for(const branch of branches){
      branch.focus=Number(branch.node===selected);
      branch.link=branch.node===selected?1:0;
      projectInstrument(branch,branch.node===selected?1:null);
      if(!branch.link){branch.linkEnd=null;branch.seam=null;}
    }
    if(suspended||document.hidden)return;
    measureLayout();
    focusRegion={...focusTarget};confluence={...confluenceTarget};
    draw(performance.now());if(!reduced.matches)frame=requestAnimationFrame(tick);
  }
  function invalidateOptics(){
    if(suspended||document.hidden)return;
    if(!reduced.matches){activityAt=performance.now();return;}
    if(frame)return;
    frame=requestAnimationFrame(now=>{frame=0;if(!suspended&&!document.hidden)draw(now);});
  }
  function interact(){activityAt=performance.now();if(reduced.matches)invalidateOptics();}
  const local=event=>{const r=root.getBoundingClientRect();return [event.clientX-r.left,event.clientY-r.top,performance.now(),Math.max(1,Math.min(r.width,r.height))];};
  const observePointer=event=>{
    if(!event.isPrimary||reduced.matches)return;
    input.move(...local(event));interact();
  };
  root.addEventListener("pointermove",observePointer,{passive:true});
  root.addEventListener("pointerenter",event=>{if(event.pointerType!=="touch")observePointer(event);},{passive:true});
  root.addEventListener("pointerdown",event=>{
    if(!event.isPrimary||event.button!==0||reduced.matches)return;
    // Navigation produces its own tide, while only bare water emits a release wave.
    if(isBlank(event.target)||event.target.closest(".core,.thought")){
      const node=event.target.closest(".core,.thought");
      if(node?.disabled)return;
      if(input.begin(event.pointerId,...local(event),isBlank(event.target)?(awake?"drag":true):false)){
        pressOwner=node;pressId=event.pointerId;
      }
      interact();
    }
  },{passive:true});
  window.addEventListener("pointerup",event=>{
    if(!event.isPrimary||reduced.matches)return;
    const inside=root.contains(event.target);
    const pulse=input.end(event.pointerId,...local(event),inside&&isBlank(event.target));
    if(pressId===event.pointerId)pressId=null;
    if(pulse)tide.pulse(pulse.x,pulse.y,performance.now(),pulse.amplitude);
    if(!inside||event.pointerType==="touch")input.leave();
    if(inside||pulse)interact();
  },{passive:true});
  window.addEventListener("pointercancel",event=>{if(!event.isPrimary)return;input.cancel(event.pointerId);if(pressId===event.pointerId){pressId=null;pressOwner=null;}input.leave();interact();},{passive:true});
  window.addEventListener("blur",()=>{input.reset();pressId=null;pressOwner=null;hover=null;keyboardFocus=null;interact();});
  root.addEventListener("pointerleave",()=>{input.leave();hover=null;interact();},{passive:true});
  [...anchors,core].forEach(node=>{
    const enter=()=>{hover=node;interact();};
    const leave=()=>{if(hover===node)hover=null;interact();};
    node.addEventListener("pointerenter",enter);node.addEventListener("pointerleave",leave);
    node.addEventListener("focus",()=>{keyboardFocus=node;interact();});
    node.addEventListener("blur",()=>{if(keyboardFocus===node)keyboardFocus=null;interact();});
  });
  const observer=new ResizeObserver(invalidateGeometry);observer.observe(root);observer.observe(root.querySelector(".thought-field"));observer.observe(core);anchors.forEach(node=>observer.observe(node));
  const contents=root.querySelectorAll(".branch-content");
  contents.forEach(node=>{
    observer.observe(node);
    node.addEventListener("scroll",()=>{
      if(selected&&document.getElementById(selected.dataset.domain)?.contains(node))invalidateGeometry();
    },{passive:true});
  });
  // Child layout may change while the scroll viewport retains its size.
  const contentObserver=new MutationObserver(records=>{
    const section=selected&&document.getElementById(selected.dataset.domain);
    if(section&&records.some(record=>section.contains(record.target)))invalidateGeometry();
  });
  contents.forEach(node=>contentObserver.observe(node,{childList:true,subtree:true,attributes:true,attributeFilter:["hidden","open"]}));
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
  sync();
  return {captureLayout,setNavigation(state,from=null){
    const wasAwake=awake,previous=selected;
    const oldOrigin=from?.core||origin;
    awake=state.awake;
    selected=anchors.find(node=>node.dataset.domain===state.domain)||null;
    // A fully retired bloom can take a new shape. Reversing a partial fold
    // retains the current profile and therefore the same spatial path.
    if(awake&&!wasAwake&&growth===0){
      for(const branch of branches){
        branch.profile=sampleBloom();
        branch.node.style.setProperty("--bloom-x",branch.profile.x.toFixed(3)+"%");
        branch.node.style.setProperty("--bloom-y",branch.profile.y.toFixed(3)+"%");
      }
    }
    // Retire DOM projection synchronously; only the canvas's existing
    // optical snapshot survives a switch. No credential or control is cloned.
    for(const branch of branches)projectInstrument(branch,branch.node===selected?(reduced.matches||document.hidden||suspended?1:branch.link):null);
    // A selected domain must have complete optical endpoints.
    if(selected)growth=1;
    if(reduced.matches)for(const branch of branches){if(branch.node!==selected){branch.link=0;branch.linkEnd=null;branch.seam=null;}}
    // The responsive layout can change synchronously with navigation.
    // Clear the old projected translation before measuring its new geometry.
    coreOffset=zero();core.style.removeProperty("translate");
    for(const branch of branches){
      branch.offset=zero();
      branch.node.style.removeProperty("translate");
      branch.node.style.removeProperty("opacity");
      branch.node.removeAttribute("data-arriving");
    }
    if(!awake){burst=null;if(hover!==core)hover=null;}
    if(!awake&&pressOwner!==core)pressOwner=null;
    if(!awake&&keyboardFocus!==core)keyboardFocus=null;
    activityAt=performance.now();
    const layoutChanged=Boolean(previous)!==Boolean(selected)||Boolean(layoutMotion);
    if(!reduced.matches&&from&&layoutChanged&&(wasAwake||layoutMotion)){
      layoutMotion={from,at:activityAt};
      root.setAttribute("data-layout-moving","");
    }else{
      layoutMotion=null;root.removeAttribute("data-layout-moving");
    }
    measureLayout();
    if(!document.hidden&&!suspended)draw(performance.now());
    if(!reduced.matches){
      if(wasAwake!==awake)tide.pulse(oldOrigin.x,oldOrigin.y,activityAt,awake?1:-.85);
      else if(previous!==selected){
        const anchor=branches.find(b=>b.node===(selected||previous))?.position||origin;
        tide.pulse(anchor.x,anchor.y,activityAt,selected ? .68 : -.48);
      }
    }
  }};
}
