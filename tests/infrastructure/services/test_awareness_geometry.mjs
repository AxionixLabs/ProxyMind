import { test } from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const oceanSource=await readFile(new URL("../../../infrastructure/services/configuration_host/assets/static/ocean.js",import.meta.url),"utf8");
const oceanUrl="data:text/javascript;base64,"+Buffer.from(oceanSource).toString("base64");
const {createTide,oceanResolution,currentPoint,currentEnvelope,depthPoint,drawOceanFallback,createTidalInput,createOceanLife,evolveOceanEvent,lifeDisplacement,bloomParticles,drawOceanLife,createOcean,sampleSymbiosis,coreExchange,senseTidalInput}=await import(oceanUrl);
const source = await readFile(new URL("../../../infrastructure/services/configuration_host/assets/static/scene.js", import.meta.url), "utf8");
const { cubicAt, filament, branchGrowth, prefixCurve, easedGrowth, spatialPoint, sceneInterval, contentLink, dissolutionGrowth, transferBranches, branchMorphology, branchSeam, measureModelAnchors, branchEmbodiment, embodimentFrame, remapEmbodiment, readingRegion, pearlGeometry, drawPearl, tidalCurve, tidalRibbon, drawTidalRibbon, sampleBloom, bloomProgress, bloomPulse, oceanSpatialCenter, refractionAngle, scenePixelRatio, createLivingRhythm } = await import("data:text/javascript;base64," + Buffer.from(source.replace('"./ocean.js"',JSON.stringify(oceanUrl))).toString("base64"));

test("filament pulses share exact path endpoints", () => {
  for (const bend of [-.3, -.1, 0, .2, .3]) {
    for (const end of [{x:0,y:0},{x:720,y:300},{x:-30,y:270}]) {
      const start = {x:100,y:100};
      const curve = filament(start,end,bend,5);
      assert.deepEqual(cubicAt(curve,0),start);
      assert.deepEqual(cubicAt(curve,1),end);
      for(let i=0;i<=100;i++) {
        const p=cubicAt(curve,i/100);
        assert.ok(Number.isFinite(p.x)&&Number.isFinite(p.y));
      }
    }
  }
});
test("opposing tidal branches bend differently while retaining endpoints", () => {
  const a={x:10,y:10}, b={x:110,y:70};
  assert.notDeepEqual(cubicAt(filament(a,b,.24),.5),cubicAt(filament(a,b,-.24),.5));
});

test("awakening grows and folding retracts without overshoot",()=>{
  assert.equal(branchGrowth(0,true,180),.5);
  assert.equal(branchGrowth(.5,true,180),1);
  assert.equal(branchGrowth(.5,false,180),0);
  assert.equal(branchGrowth(1,false,90),.75);
  assert.equal(branchGrowth(.75,true,90),1);
  assert.equal(branchGrowth(.1,false,1000),0);
  assert.equal(branchGrowth(.9,true,1000),1);
  assert.equal(branchGrowth(.5,true,-50),.5);
});
const navigationSource=await readFile(new URL("../../../infrastructure/services/configuration_host/assets/static/navigation.js",import.meta.url),"utf8");
const {createNavigation}=await import("data:text/javascript;base64,"+Buffer.from(navigationSource).toString("base64"));
const confirmationSource=await readFile(new URL("../../../infrastructure/services/configuration_host/assets/static/confirmation.js",import.meta.url),"utf8");
const {createConfirmation}=await import("data:text/javascript;base64,"+Buffer.from(confirmationSource).toString("base64"));

test("navigation has one destination and serializes guarded exits",async()=>{
  let decide;
  const changes=[];
  const navigation=createNavigation(["models","agent"],{
    canLeave:()=>new Promise(resolve=>{decide=resolve;}),
    onChange:(next,previous)=>changes.push([previous.state,next.state])
  });
  assert.equal(navigation.snapshot().phase,"sleep");
  assert.equal(await navigation.select("models"),false);
  await navigation.toggle();
  await navigation.select("models");
  assert.equal(navigation.snapshot().domain,"models");
  const closing=navigation.fold();
  assert.equal(await navigation.select("agent"),false);
  decide(false);
  assert.equal(await closing,false);
  assert.equal(navigation.snapshot().state,"models");
  const switching=navigation.select("agent");
  decide(true);
  assert.equal(await switching,true);
  assert.equal(navigation.snapshot().domain,"agent");
  assert.deepEqual(changes,[["sleep","awake"],["awake","models"],["models","agent"]]);
});

test("a delayed native close event cannot cancel the next confirmation",async()=>{
  const controls=new Map();
  const handlers=new Map();
  const dialog={
    open:false,
    querySelector(id){if(!controls.has(id))controls.set(id,{addEventListener(name,fn){handlers.set(id+name,fn);}});return controls.get(id);},
    addEventListener(name,fn){handlers.set(name,fn);},
    showModal(){this.open=true;},
    close(){this.open=false;}
  };
  const confirmation=createConfirmation(dialog);
  const first=confirmation.request({title:"First"});
  handlers.get("#cancel-confirm-dialogclick")();
  assert.equal(await first,false);
  const second=confirmation.request({title:"Second"});
  handlers.get("close")();
  assert.equal(confirmation.pending,true);
  assert.equal(dialog.open,true);
  handlers.get("#accept-confirm-dialogclick")();
  assert.equal(await second,true);
  assert.equal(confirmation.pending,false);
});

test("organic growth follows a single cubic path at every intermediate endpoint",()=>{
  const curve=filament({x:160,y:240},{x:600,y:80},.19,7);
  for(let i=0;i<=100;i++){
    const progress=easedGrowth(i/100);
    const partial=prefixCurve(curve,progress);
    const expected=cubicAt(curve,progress);
    assert.ok(Math.hypot(partial[3].x-expected.x,partial[3].y-expected.y)<1e-8);
    assert.deepEqual(partial[0],curve[0]);
    for(const t of [0,.25,.5,.75,1]){
      const a=cubicAt(partial,t),b=cubicAt(curve,t*progress);
      assert.ok(Math.hypot(a.x-b.x,a.y-b.y)<1e-8);
    }
  }
  assert.equal(easedGrowth(0),0);
  assert.equal(easedGrowth(1),1);
});

test("tide impulses are bounded, signed and expire",()=>{
  const tide=createTide();
  for(let i=0;i<7;i++)tide.pulse(i,100,i*10,i%2?2:-2);
  const waves=tide.sample(100);
  assert.equal(waves.length,4);
  assert.deepEqual(waves.map(w=>w.x),[3,4,5,6]);
  assert.ok(waves.every(w=>Math.abs(w.amplitude)<=1&&w.age>=0));
  tide.pulse(NaN,0,100);
  assert.equal(tide.sample(100).length,4);
  assert.equal(tide.sample(2300).length,0);
  tide.pulse(1,2,2301);tide.clear();
  assert.equal(tide.sample(2302).length,0);
});
test("ocean resolution respects the pixel budget",()=>{
  for(const [w,h,dpr] of [[1440,900,2],[390,844,3],[3840,2160,3],[320,640,1]]){
    const [x,y]=oceanResolution(w,h,dpr);
    assert.ok(x>0&&y>0&&x*y<=482000);
    assert.ok(Math.abs(x/y-w/h)<.03);
    assert.ok(x<=w&&y<=h);
  }
});

test("current field is continuous, bounded and changes over time",()=>{
  for(const awake of [0,.5,1]){
    for(let x=-2;x<=2;x+=.2)for(let y=-1;y<=1;y+=.2){
      const p=currentPoint(x,y,12,0,0,awake);
      const q=currentPoint(x+.0001,y,12,0,0,awake);
      assert.ok(Number.isFinite(p.x)&&Number.isFinite(p.y));
      assert.ok(Math.hypot(p.x-x,p.y-y)<.5);
      assert.ok(Math.hypot(p.x-q.x,p.y-q.y)<.001);
      assert.ok(currentEnvelope(p.x,p.y)>=.48&&currentEnvelope(p.x,p.y)<=1);
    }
  }
  assert.notDeepEqual(currentPoint(.1,.2,0,0,0,1),currentPoint(.1,.2,10,0,0,1));
});

test("canvas current batches have a bounded stroke count",()=>{
  let strokes=0;
  const ctx={save(){},restore(){},beginPath(){},moveTo(x,y){assert.ok(Number.isFinite(x)&&Number.isFinite(y));},lineTo(x,y){assert.ok(Number.isFinite(x)&&Number.isFinite(y));},stroke(){strokes++;},createRadialGradient(){return{addColorStop(){}};},fillRect(){}};
  const colors={oceanLight:"103,195,176",oceanWater:"25,76,71"};
  const frame={width:1440,height:900,time:20,core:{x:720,y:450},pointer:{x:450,y:200},presence:1,focus:{x:1000,y:450},focused:1,waves:[{x:720,y:450,age:.7,amplitude:1}],awake:1};
  drawOceanFallback(ctx,frame,colors);
  assert.ok(strokes>0&&strokes<=228);
});

test("tidal input follows motion, bounds charge and cancels without a ghost release",()=>{
  const input=createTidalInput();
  input.move(40,40,0,400);
  input.move(440,40,10,400);
  let frame=input.sample(10,100);
  assert.ok(frame.motion.x>0&&Math.hypot(frame.motion.x,frame.motion.y)<=1.6);
  assert.ok(frame.pointer.x>40&&frame.pointer.x<440);
  assert.ok(input.begin(1,440,40,100,400,true));
  assert.equal(input.begin(2,440,40,110,400,true),false);
  for(let i=0;i<10;i++)frame=input.sample(1000+i*100,100);
  assert.ok(frame.charge>.9&&frame.charge<=1);
  assert.equal(input.end(2,440,40,2000,400),null);
  const release=input.end(1,440,40,2000,400);
  assert.ok(release.amplitude>.6&&release.amplitude<=.8);
  assert.equal(input.end(1,440,40,2001,400),null);
  input.begin(3,100,100,2100,400,true);
  input.cancel(3);
  assert.equal(input.end(3,100,100,2200,400),null);
  input.begin(4,100,100,2300,400,"drag");
  assert.equal(input.end(4,100,100,2400,400),null);
  input.begin(5,100,100,2500,400,"drag");
  input.move(150,100,2550,400);
  input.move(100,100,2600,400);
  assert.ok(input.end(5,100,100,2700,400));
  input.begin(6,100,100,2800,400,false);
  assert.equal(input.end(6,100,100,2900,400),null);
  input.reset();
  frame=input.sample(3000,100);
  assert.equal(frame.charge,0);
  assert.equal(frame.presence,0);
  assert.deepEqual(frame.motion,{x:0,y:0});
});

test("spatial projection begins at the visible location and settles exactly",()=>{
  const a={x:500,y:420},b={x:500,y:100},c={x:600,y:240};
  assert.deepEqual(spatialPoint(a,b,0),a);
  assert.deepEqual(spatialPoint(a,b,420),b);
  assert.deepEqual(spatialPoint(a,b,1000),b);
  const midway=spatialPoint(a,b,210);
  assert.deepEqual(midway,{x:500,y:260});
  assert.deepEqual(spatialPoint(midway,c,0),midway);
  assert.deepEqual(spatialPoint(midway,c,420),c);
  assert.deepEqual(spatialPoint(a,b,0,0),b);
});

test("ocean life is bounded, retires smoothly and never repeats immediately",()=>{
  const life=createOceanLife(()=>.25);
  life.reset(0);
  assert.equal(life.sample(100),null);
  const first=life.sample(9000);
  assert.ok(first&&first.energy===0);
  const active=life.sample(10300);
  assert.ok(active.energy>0&&active.energy<=.68);
  assert.equal(active.type,first.type);
  const retiring=life.sample(10300,false);
  assert.equal(retiring.energy,active.energy);
  assert.ok(life.sample(10560,false).energy<retiring.energy);
  assert.equal(life.sample(10820,false),null);
  const next=life.sample(20000);
  assert.ok(next&&next.type!==first.type);
  life.reset(21000);
  assert.equal(life.sample(21001),null);
  for(let t=22000;t<90000;t+=300)assert.equal(life.sample(t,false),null);
});
test("ocean life coordinates, displacement and shoal drawing stay bounded",()=>{
  for(const type of ["eddy","swell","bloom"]){
    const life={type,x:.4,y:.6,energy:.68,age:.5,spin:-1,angle:1.2,seed:42};
    for(let x=-1;x<=1;x+=.1)for(let y=-1;y<=1;y+=.1){
      const p=lifeDisplacement(x,y,life,1.6,1);
      assert.ok(Number.isFinite(p.x)&&Number.isFinite(p.y));
      assert.ok(Math.hypot(p.x-x,p.y-y)<.15);
    }
    assert.deepEqual(lifeDisplacement(.2,.4,{...life,energy:0}),{x:.2,y:.4});
    const shoal=bloomParticles(life,1440,900);
    assert.equal(shoal.length,type==="bloom"?32:0);
    assert.deepEqual(shoal,bloomParticles(life,1440,900));
    if(type==="bloom"){
      assert.equal(bloomParticles(life,390,844).length,18);
      assert.notDeepEqual(shoal,bloomParticles({...life,age:.8},1440,900));
      assert.ok(shoal.every(p=>Number.isFinite(p.x)&&Number.isFinite(p.y)&&p.radius<=1.5&&p.opacity>=0&&p.opacity<=.45));
      let draws=0;
      const ctx={save(){},restore(){},beginPath(){},arc(x,y,r){assert.ok(Number.isFinite(x+y+r));},fill(){draws++;}};
      drawOceanLife(ctx,{life,width:1440,height:900,focused:1,focus:{x:720,y:450}},{pearl:"228,244,224"});
      assert.equal(draws,32);
    }
  }
});

test("scene prioritizes motion and gestures without keeping settled editors at full speed",()=>{
  assert.equal(sceneInterval({moving:true,focused:true}),16);
  assert.equal(sceneInterval({gesturing:true,focused:true}),24);
  assert.equal(sceneInterval({active:true,focused:true}),32);
  assert.equal(sceneInterval({focused:true}),66);
  assert.equal(sceneInterval(),83);
});
test("unavailable WebGL keeps the software surface available",()=>{
  const root={dataset:{}},listeners={};
  const canvas={hidden:true,getContext(){return null;},addEventListener(name,fn){listeners[name]=fn;}};
  const ocean=createOcean(canvas,root,{oceanDeep:"5,18,22",oceanWater:"25,76,71",oceanLight:"103,195,176"});
  assert.equal(root.dataset.oceanRenderer,"canvas2d");
  assert.equal(canvas.hidden,true);
  ocean.resize(1440,900,2);
  assert.equal(ocean.render({}),false);
  listeners.webglcontextrestored();
  assert.equal(root.dataset.oceanRenderer,"canvas2d");
  assert.equal(ocean.render({}),false);
});
test("WebGL is shown after drawing and loss switches to fallback until restored",()=>{
  let lost=false,draws=0,invalidations=0;
  const gl={
    VERTEX_SHADER:1,FRAGMENT_SHADER:2,COMPILE_STATUS:3,LINK_STATUS:4,TRIANGLES:5,
    createShader(){return {};},shaderSource(){},compileShader(){},getShaderParameter(){return true;},deleteShader(){},
    createProgram(){return {};},attachShader(){},linkProgram(){},getProgramParameter(){return true;},deleteProgram(){},
    createVertexArray(){return {};},bindVertexArray(){},useProgram(){},getUniformLocation(_p,name){return name;},
    uniform3fv(){},uniform2f(){},uniform1f(){},uniform4f(){},uniform4fv(){},viewport(){},
    isContextLost(){return lost;},drawArrays(){draws++;}
  };
  const listeners={},root={dataset:{}},canvas={hidden:true,getContext(){return gl;},addEventListener(name,fn){listeners[name]=fn;}};
  const ocean=createOcean(canvas,root,{oceanDeep:"5,18,22",oceanWater:"25,76,71",oceanLight:"103,195,176"},()=>{invalidations++;});
  assert.equal(canvas.hidden,true);
  ocean.resize(800,600,1);
  const p={x:400,y:300},frame={width:800,height:600,time:0,core:p,pointer:p,focus:p,presence:0,focused:0,awake:0,waves:[]};
  assert.equal(ocean.render(frame),true);
  assert.equal(canvas.hidden,false);
  assert.equal(root.dataset.oceanRenderer,"webgl2");
  lost=true;
  listeners.webglcontextlost({preventDefault(){}});
  assert.equal(canvas.hidden,true);
  assert.equal(ocean.render(frame),false);
  lost=false;
  const beforeRestore=invalidations;
  listeners.webglcontextrestored();
  assert.equal(invalidations,beforeRestore+1);
  assert.equal(canvas.hidden,true);
  assert.equal(ocean.render(frame),true);
  assert.equal(root.dataset.oceanRenderer,"webgl2");
  assert.equal(draws,2);
});

const policySource=await readFile(new URL("../../../infrastructure/services/configuration_host/assets/static/control-policy.js",import.meta.url),"utf8");
const {configurationControls,providerOperation,recoverControlFocus}=await import("data:text/javascript;base64,"+Buffer.from(policySource).toString("base64"));
test("configuration controls derive all locks from one operation",()=>{
  for(const operation of [null,"load","save","activate","provider-save","provider-delete"]){
    assert.equal(providerOperation(operation),operation==="provider-save"||operation==="provider-delete");
    for(let mask=0;mask<16;mask++){
      const [loaded,editing,dirty,validDomain]=Array.from({length:4},(_,i)=>Boolean(mask&(1<<i)));
      const state=configurationControls({loaded,operation,editing,dirty,validDomain});
      const writable=loaded&&operation===null;
      assert.equal(state.save,writable&&dirty&&!editing&&validDomain);
      assert.equal(state.reload,operation===null&&!editing);
      assert.equal(state.browse,writable&&!editing);
      assert.equal(state.drafts,writable);
      assert.equal(state.editor,writable&&editing);
    }
  }
});

test("focus recovery respects visibility, disabled controls and subsequent user focus",()=>{
  const body={},other={},doc={body,activeElement:body};
  let calls=0,hidden=false;
  const target={isConnected:true,disabled:false,closest(){return hidden?{}:null;},focus(options){assert.equal(options.preventScroll,true);calls++;doc.activeElement=this;}};
  assert.equal(recoverControlFocus(target,doc),true);
  assert.equal(calls,1);
  doc.activeElement=other;
  assert.equal(recoverControlFocus(target,doc),false);
  doc.activeElement=body;target.disabled=true;
  assert.equal(recoverControlFocus(target,doc),false);
  target.disabled=false;hidden=true;
  assert.equal(recoverControlFocus(target,doc),false);
  hidden=false;target.isConnected=false;
  assert.equal(recoverControlFocus(target,doc),false);
  assert.equal(calls,1);
  hidden=false;target.isConnected=true;
  const retired={hidden:true,contains:node=>node===other};
  doc.activeElement=other;
  assert.equal(recoverControlFocus(target,doc,retired),true);
  assert.equal(calls,2);
  doc.activeElement=other;retired.hidden=false;
  assert.equal(recoverControlFocus(target,doc,retired),false);
  assert.equal(calls,2);
});

const agentSource=await readFile(new URL("../../../infrastructure/services/configuration_host/assets/static/agent.js",import.meta.url),"utf8");
test("agent ignores access from a closed view and joins its fresh request",async()=>{
  const nodes=new Map(),requests=[],writes=[];
  const element=id=>{
    if(!nodes.has(id)){
      const attrs=new Map();
      nodes.set(id,{id,dataset:{},classList:{remove(){},toggle(){}},hidden:["agent","key-panel"].includes(id),
        inert:id==="agent",value:"",textContent:"",type:"password",disabled:false,checked:true,tabIndex:-1,isConnected:true,
        setAttribute(k,v){attrs.set(k,String(v));},getAttribute(k){return attrs.get(k)??null;},
        removeAttribute(k){attrs.delete(k);},hasAttribute(k){return attrs.has(k);},closest(){return null;},
        contains(target){return target===this||id==="key-panel"&&["credential","reveal","copy-key","key-feedback"].includes(target?.id);},
        focus(){doc.activeElement=this;}});
    }
    return nodes.get(id);
  };
  const doc={hidden:false,body:{},activeElement:null,getElementById:element,querySelectorAll(){return[];},addEventListener(){}};
  doc.activeElement=doc.body;
  const win={addEventListener(){}};
  const fakeFetch=()=>new Promise(resolve=>requests.push(resolve));
  const source=agentSource.replace(/^import .*;\n/gm,"").replace(/^export /gm,"");
  const agent=new Function("document","window","fetch","showToast","recoverControlFocus","setInterval","clearInterval","setTimeout","clearTimeout","AbortSignal","navigator",
    source+"\nreturn {refresh,clearAccess};")(doc,win,fakeFetch,()=>{},recoverControlFocus,()=>1,()=>{},()=>1,()=>{},{timeout(){return undefined;}},{clipboard:{writeText:value=>new Promise(resolve=>writes.push({value,resolve}))}});
  assert.equal(requests.length,1);
  element("agent").hidden=false;element("agent").inert=false;
  const first=agent.refresh();
  agent.clearAccess();element("agent").hidden=true;element("agent").inert=true;
  element("agent").hidden=false;element("agent").inert=false;
  const next=agent.refresh(),joined=agent.refresh();
  const response=credential=>({ok:true,json:async()=>({ok:true,data:{state:"online",credential,session_id:"fake",web_url:"https://example.com/mind",updated_at_ms:Date.now()}})});
  requests[0](response("old-test-key"));
  for(let i=0;i<24&&requests.length<2;i++)await Promise.resolve();
  assert.equal(element("credential").value,"");
  assert.equal(element("key-panel").hidden,true);
  assert.equal(requests.length,2);
  requests[1](response("new-test-key"));
  await Promise.all([first,next,joined]);
  assert.equal(element("credential").value,"new-test-key");
  assert.equal(requests.length,2);
  assert.equal(element("key-panel").hidden,true);
  assert.equal(element("key-toggle").disabled,false);
  element("key-toggle").onclick();
  assert.equal(element("key-panel").hidden,false);
  element("reveal").onclick();
  assert.equal(element("credential").type,"text");
  assert.equal(element("reveal").getAttribute("aria-pressed"),"true");
  element("copy-key").onclick();
  assert.equal(writes.length,1);
  assert.equal(writes[0].value,"new-test-key");
  assert.equal(element("copy-key").dataset.copied,undefined);
  writes[0].resolve();
  await Promise.resolve();
  assert.equal(element("copy-key").dataset.copied,"true");
  assert.equal(element("key-feedback").textContent,"Copied");
  element("copy-key").onclick();
  assert.equal(writes.length,2);
  assert.equal(element("copy-key").dataset.copied,undefined);
  element("copy-key").onclick();
  assert.equal(writes.length,3);
  writes[1].resolve();
  await Promise.resolve();
  assert.equal(element("copy-key").dataset.copied,undefined);
  writes[2].resolve();
  await Promise.resolve();
  assert.equal(element("copy-key").dataset.copied,"true");
  element("key-toggle").onclick();
  assert.equal(element("key-panel").hidden,true);
  assert.equal(element("credential").type,"password");
  element("copy-key").onclick();
  assert.equal(writes.length,3);
  element("key-toggle").onclick();
  element("copy-key").onclick();
  assert.equal(writes.length,4);
  const manual=agent.refresh(true);
  assert.equal(element("refresh").getAttribute("aria-busy"),"true");
  assert.equal(requests.length,3);
  agent.clearAccess();
  assert.equal(element("refresh").disabled,false);
  assert.equal(element("refresh").getAttribute("aria-busy"),null);
  const fresh=agent.refresh(true);
  assert.equal(element("refresh").disabled,true);
  requests[2](response("retired-test-key"));
  for(let i=0;i<24&&requests.length<4;i++)await Promise.resolve();
  await manual;
  assert.equal(requests.length,4);
  assert.equal(element("refresh").getAttribute("aria-busy"),"true");
  requests[3](response("fresh-test-key"));
  await fresh;
  assert.equal(element("refresh").disabled,false);
  assert.equal(element("credential").value,"fresh-test-key");
  assert.equal(element("key-panel").hidden,true);
  element("key-toggle").onclick();
  element("reveal").onclick();
  element("credential").focus();
  assert.equal(element("credential").type,"text");
  const rotation=agent.refresh();
  assert.equal(requests.length,5);
  requests[4](response("rotated-test-key"));
  await rotation;
  assert.equal(element("credential").value,"rotated-test-key");
  assert.equal(element("credential").type,"password");
  assert.equal(element("key-panel").hidden,true);
  assert.equal(doc.activeElement,element("key-toggle"));
  agent.clearAccess();
  writes[3].resolve();
  await Promise.resolve();
  assert.equal(element("copy-key").dataset.copied,undefined);
  assert.equal(element("key-feedback").textContent,"");
  assert.equal(element("reveal").getAttribute("aria-pressed"),"false");
  assert.equal(element("credential").value,"");
  assert.equal(element("key-panel").hidden,true);
});

test("content links reverse from current strength and retire without overshoot",()=>{
  assert.equal(contentLink(0,true,140),.5);
  assert.equal(contentLink(.5,false,110),0);
  assert.equal(contentLink(.5,true,140),1);
  assert.equal(contentLink(1,false,55),.75);
  assert.equal(contentLink(.75,true,70),1);
  assert.equal(contentLink(0,false,1000),0);
  assert.equal(contentLink(1,true,1000),1);
});
test("reading region covers actual visible content rather than the full panel",()=>{
  const heading={left:100,right:500,top:80,bottom:110,width:400,height:30};
  const content={left:100,right:500,top:120,bottom:240,width:400,height:120};
  assert.deepEqual(readingRegion(heading,content),{x:300,y:160});
  assert.deepEqual(readingRegion(heading,null),{x:300,y:95});
  assert.equal(readingRegion(null,{width:0,height:0}),null);
});

test("scene coalesces resize notifications and pauses the single frame clock",()=>{
  let now=100,draws=0,measures=0,serial=0,resizeCallback;
  const callbacks=new Map(),docEvents={},windowEvents={},mediaEvents={};
  const rect={left:0,top:0,width:800,height:600,right:800,bottom:600};
  const noop=()=>{};
  const node=(domain,x,y)=>({dataset:domain?{domain}:{},classList:{contains(name){return name==="core"&&!domain;}},
    style:{translate:"",opacity:"",setProperty(name,value){this[name]=value;},removeProperty(name){this[name]="";}},
    querySelector(){return null;},addEventListener:noop,removeAttribute:noop,toggleAttribute:noop,
    getBoundingClientRect(){return {left:x,top:y,width:44,height:44};}});
  const root={dataset:{},getBoundingClientRect(){measures++;return rect;},querySelector(){return core;},querySelectorAll(){return [];},
    addEventListener:noop,removeAttribute:noop,setAttribute:noop};
  const core=node(null,378,278),nodes=[node("models",140,120),node("service",600,120),node("tools",140,450),node("agent",600,450),core];
  const ctx={clearRect(){draws++;},createRadialGradient(){return {addColorStop:noop};},
    fillRect:noop,beginPath:noop,arc:noop,fill:noop,moveTo:noop,bezierCurveTo:noop,stroke:noop,lineTo:noop,closePath:noop,save:noop,restore:noop,setTransform:noop};
  const canvas={width:0,height:0,getContext(){return ctx;}};
  // Canvas and domain sections have distinct native interfaces.
  const sections=new Map(["models","service","tools","agent"].map(id=>{
    const properties=new Map();
    return [id,{dataset:{},style:{
      getPropertyValue(name){return properties.get(name)||"";},
      setProperty(name,value){properties.set(name,String(value));},
      removeProperty(name){properties.delete(name);}
    },querySelector(){return null;},querySelectorAll(){return [];}}];
  }));
  const doc={hidden:false,getElementById(id){return sections.get(id)||(id==="consciousness"||id==="ocean"?canvas:null);},addEventListener(name,fn){docEvents[name]=fn;}};
  const win={addEventListener(name,fn){windowEvents[name]=fn;}};
  const media={matches:false,addEventListener(name,fn){mediaEvents[name]=fn;}};
  const raf=fn=>{callbacks.set(++serial,fn);return serial;};
  const cancel=id=>callbacks.delete(id);
  const advance=ms=>{now+=ms;const pending=[...callbacks.values()];callbacks.clear();for(const fn of pending)fn(now);};
  class Observer{constructor(fn){resizeCallback=fn;}observe(){}}
  class Mutation{observe(){}}
  const moduleSource=source.replace(/^import .*;\n/gm,"").replace(/^export /gm,"");
  const scene=new Function("document","window","getComputedStyle","matchMedia","ResizeObserver","MutationObserver","requestAnimationFrame","cancelAnimationFrame","performance","devicePixelRatio","createOcean","createTide","createTidalInput","createOceanLife","drawOceanLife","drawOceanFallback","depthPoint","sampleSymbiosis","coreExchange","lifeDisplacement","senseTidalInput",
    moduleSource+"\nreturn createScene;")(doc,win,()=>({getPropertyValue:()=>"100,150,140"}),()=>media,Observer,Mutation,raf,cancel,{now:()=>now},1,
    ()=>({resize:noop,render:()=>true}),createTide,createTidalInput,createOceanLife,drawOceanLife,drawOceanFallback,depthPoint,sampleSymbiosis,coreExchange,lifeDisplacement,senseTidalInput);
  const controller=scene(root,nodes,()=>true);
  assert.equal(draws,1);
  const projection=id=>sections.get(id).style.getPropertyValue("--instrument-growth");
  assert.ok([...sections.keys()].every(id=>projection(id)===""));
  assert.equal(callbacks.size,1);
  const before=measures;
  for(let i=0;i<10;i++)resizeCallback();
  assert.equal(draws,1);
  assert.equal(measures,before);
  advance(16);
  assert.equal(draws,2);
  assert.equal(measures,before+1);
  assert.equal(callbacks.size,1);
  doc.hidden=true;docEvents.visibilitychange();
  assert.equal(callbacks.size,0);
  resizeCallback();advance(100);
  assert.equal(draws,2);
  doc.hidden=false;docEvents.visibilitychange();
  assert.equal(draws,3);
  assert.equal(callbacks.size,1);
  // The clock must settle even before the media change notification arrives.
  media.matches=true;advance(16);
  assert.equal(draws,4);
  assert.equal(callbacks.size,0);
  resizeCallback();resizeCallback();
  assert.equal(callbacks.size,1);
  advance(16);
  assert.equal(draws,5);
  assert.equal(callbacks.size,0);
  windowEvents.pagehide();resizeCallback();
  assert.equal(callbacks.size,0);
  windowEvents.pageshow();
  assert.equal(draws,6);
  assert.equal(callbacks.size,0);
  // While hidden there is no draw, but ownership still changes synchronously.
  doc.hidden=true;docEvents.visibilitychange();
  controller.setNavigation({awake:true,domain:"service"});
  assert.equal(projection("service"),"1");
  controller.setNavigation({awake:true,domain:"agent"});
  assert.equal(projection("service"),"");
  assert.equal(projection("agent"),"1");
  controller.setNavigation({awake:false,domain:null});
  assert.ok([...sections.keys()].every(id=>projection(id)===""));
  assert.equal(draws,6);
  assert.equal(callbacks.size,0);
});

test("optical depths share a bounded continuous field with graded pointer response",()=>{
  const x=.12,y=.18,t=9;
  const strengths=[];
  for(let layer=0;layer<3;layer++){
    const rest=depthPoint(x,y,0,0,t,0,0,1,layer);
    const moved=depthPoint(x,y,.08,.06,t,0,0,1,layer);
    strengths.push(Math.hypot(rest.x-moved.x,rest.y-moved.y));
    const near=depthPoint(x+.0001,y,.08,.06,t,0,0,1,layer);
    assert.ok(Math.hypot(near.x-moved.x,near.y-moved.y)<.001);
    assert.ok(Math.hypot(moved.x-x,moved.y-y)<.5);
    assert.notDeepEqual(rest,depthPoint(x,y,0,0,t+10,0,0,1,layer));
  }
  assert.ok(strengths[0]<strengths[1]&&strengths[1]<strengths[2]);
  assert.notDeepEqual(depthPoint(x,y,0,0,t,0,0,1,0),depthPoint(x,y,0,0,t,0,0,1,2));
});

test("pearl shell is continuous, bounded and independent of native control geometry",()=>{
  const center={x:400,y:300};
  const body=pearlGeometry({center,time:4});
  assert.equal(body.center,center);
  assert.equal(body.shell.length,65);
  assert.ok(Math.hypot(body.shell[0].x-body.shell[64].x,body.shell[0].y-body.shell[64].y)<1e-8);
  const compact=pearlGeometry({center,time:4,compact:1});
  const pressed=pearlGeometry({center,time:4,pressure:1});
  assert.ok(compact.rx<body.rx&&compact.ry<body.ry);
  assert.ok(pressed.ry<body.ry&&pressed.energy>body.energy);
  assert.notDeepEqual(body.shell,pearlGeometry({center,time:5}).shell);
  for(const scale of [.62,1,1.25])for(const compact of [0,.5,1])for(const pressure of [0,.5,1]){
    const b=pearlGeometry({center,scale,compact,pressure,focus:1,time:9,tilt:{x:5,y:-4}});
    assert.ok(b.rx>0&&b.ry>0&&b.halo<130&&b.energy<=1);
    assert.ok(b.shell.every(p=>Number.isFinite(p.x+p.y)&&Math.hypot(p.x-center.x,p.y-center.y)<50));
    assert.ok(Math.hypot(b.nucleus.x-center.x,b.nucleus.y-center.y)<b.rx*.35);
  }
});
test("pearl material draws a bounded shell and uses ordered gradient stops",()=>{
  const body=pearlGeometry({center:{x:400,y:300},time:3,focus:1});
  let gradients=0,strokes=0,fills=0;
  const noop=()=>{};
  const ctx={save:noop,restore:noop,beginPath:noop,closePath:noop,moveTo:noop,lineTo:noop,
    fill(){fills++;},fillRect:noop,stroke(){strokes++;},
    createRadialGradient(x,y,r0,x1,y1,r1){
      gradients++;assert.ok(Number.isFinite(x+y+r0+x1+y1+r1)&&r1>0);
      let prev=-1;
      return {addColorStop(at,color){assert.ok(at>=prev&&at>=0&&at<=1);assert.ok(!color.includes("NaN"));prev=at;}};
    }};
  const colors=Object.fromEntries(["draftCore","coreHalo","pearl","oceanWater","oceanDeep","ring","white","oceanLight"].map(k=>[k,"100,150,140"]));
  drawPearl(ctx,body,colors,true);
  assert.equal(gradients,5);assert.equal(strokes,17);assert.equal(fills,1);
});

test("tidal curves follow local field tangents and retain exact growing endpoints",()=>{
  const start={x:400,y:300},end={x:140,y:120};
  const identity=p=>p,field=p=>({x:p.x+.18*p.y,y:p.y-.22*p.x});
  const a=tidalCurve(start,end,.15,1,5,identity),b=tidalCurve(start,end,.15,1,5,field);
  assert.deepEqual(b[0],start);assert.deepEqual(b[3],end);
  assert.notDeepEqual(a,b);
  for(const progress of [0,.1,.5,1]){
    const part=prefixCurve(b,progress);
    assert.deepEqual(part[0],start);
    assert.ok(Math.hypot(part[3].x-cubicAt(b,progress).x,part[3].y-cubicAt(b,progress).y)<1e-8);
  }
  assert.deepEqual(tidalCurve(start,start,.2,0,0,identity),[start,start,start,start]);
  for(const end of [{x:800,y:300},{x:0,y:300},{x:400,y:0},{x:400,y:600}]){
    const c=tidalCurve(start,end,.2,1,9,field);
    const dx=end.x-start.x,dy=end.y-start.y;
    let prev=-1;
    for(let i=0;i<=100;i++){
      const p=cubicAt(c,i/100),projection=((p.x-start.x)*dx+(p.y-start.y)*dy)/(dx*dx+dy*dy);
      assert.ok(projection>=prev-1e-8&&projection<=1+1e-8);
      prev=projection;
    }
  }
});
test("tidal volume tapers at both endpoints and remains bounded through reversals",()=>{
  const start={x:100,y:100},end={x:400,y:240};
  const curve=tidalCurve(start,end,.15,1,5,p=>p);
  assert.equal(tidalRibbon(prefixCurve(curve,0),1,1,0,0).length,0);
  for(const progress of [.01,.2,.7,1,.4,.1]){
    const ribbon=tidalRibbon(prefixCurve(curve,progress),1.25,1,4,1);
    assert.equal(ribbon.length,25);
    assert.equal(ribbon[0].width,0);assert.equal(ribbon[24].width,0);
    assert.ok(ribbon.every(s=>s.width>=0&&s.width<=20&&Number.isFinite(s.p.x+s.p.y+s.n.x+s.n.y)));
    assert.ok(ribbon[12].width>0);
  }
  const ribbon=tidalRibbon(curve,1,1,4,1);
  let fills=0;
  const ctx={beginPath(){},closePath(){},moveTo(x,y){assert.ok(Number.isFinite(x+y));},lineTo(x,y){assert.ok(Number.isFinite(x+y));},fill(){fills++;}};
  drawTidalRibbon(ctx,ribbon,{water:"103,195,176",light:"151,213,189"},1,4,1);
  assert.equal(fills,5);
  drawTidalRibbon(ctx,[],{water:"103,195,176",light:"151,213,189"},1,4,1);
  assert.equal(fills,5);
});

test("material reflection angle is finite, restrained and quantized",()=>{
  const center={x:100,y:200};
  for(const slope of [-5,-1,-.2,0,.2,1,5]){
    const angle=refractionAngle(p=>({x:p.x,y:p.y+slope*p.x}),center);
    assert.ok(angle>=120&&angle<=180&&angle%10===0);
  }
  assert.equal(refractionAngle(p=>p,center),150);
  assert.equal(refractionAngle(()=>({x:0,y:0}),center),150);
  assert.equal(refractionAngle(()=>({x:NaN,y:0}),center),150);
});

test("foreground resolution respects a bounded high-DPI pixel budget",()=>{
  for(const [w,h,dpr] of [[1440,900,2],[390,844,3],[3840,2160,3],[7680,4320,2],[320,640,1]]){
    const d=scenePixelRatio(w,h,dpr);
    assert.ok(d>0&&d<=1.75);
    assert.ok(Math.round(w*d)*Math.round(h*d)<=3005000);
  }
});
test("compact pearl fits its mark and refraction hysteresis avoids boundary churn",()=>{
  const body=pearlGeometry({center:{x:0,y:0},scale:1.25,focus:1,compact:1,markRadius:15});
  assert.ok(body.shell.every(p=>Math.hypot(p.x,p.y)<15));
  const center={x:0,y:0},field=angle=>p=>({x:p.x,y:p.y+Math.tan(angle*Math.PI/180)*p.x});
  assert.equal(refractionAngle(field(6),center,150),150);
  assert.equal(refractionAngle(field(8),center,150),160);
  assert.equal(refractionAngle(field(4),center,160),160);
  assert.equal(refractionAngle(field(2),center,160),150);
});

test("living rhythm integrates continuous bounded variation without frame cadence dependence",()=>{
  const sequence=[.13,.82,.36,.61,.05,.93,.44,.27];
  const source=()=>{let i=0;return()=>sequence[i++%sequence.length];};
  const a=createLivingRhythm(source()),b=createLivingRhythm(source());
  let previous=a.sample(0),varied=false;
  for(let i=0;i<400;i++){
    const x=a.sample(100,.7);
    let y;
    for(let j=0;j<5;j++)y=b.sample(20,.7);
    assert.ok(Math.abs(x.time-y.time)<1e-8&&Math.abs(x.breath-y.breath)<1e-8);
    assert.ok(Math.abs(x.arousal-y.arousal)<1e-8);
    assert.ok(x.rate>=.76&&x.rate<=1.2&&Math.abs(x.breath)<=1);
    assert.ok(x.time>previous.time&&x.time-previous.time<=.121);
    assert.ok(Math.abs(x.breath-previous.breath)<.07);
    if(Math.abs(x.rate-1)>.05)varied=true;
    previous=x;
  }
  assert.ok(varied);
  const held=a.sample(0,0);
  assert.deepEqual(held,previous);
  const initial=held.arousal;
  for(let i=0;i<60;i++)previous=a.sample(100,0);
  assert.ok(previous.arousal<initial*.1);
});
test("living breath influences the pearl without altering its native anchor",()=>{
  const center={x:0,y:0},base={center,scale:1,markRadius:15,compact:1};
  const quiet=pearlGeometry({...base,rhythm:{breath:-1,arousal:0}});
  const active=pearlGeometry({...base,rhythm:{breath:1,arousal:1}});
  assert.equal(active.center,center);
  assert.ok(active.rx>quiet.rx&&active.energy>quiet.energy);
  assert.ok(active.shell.every(p=>Math.hypot(p.x,p.y)<15));
});

test("symbiotic exchange is local bounded and quiet during configuration",()=>{
  const core={x:600,y:400},frame={width:1200,height:800,core,waves:[]};
  const rhythm={breath:1,arousal:1};
  const neutral=sampleSymbiosis(frame,{breath:0,arousal:0});
  assert.deepEqual(neutral,{energy:0,tilt:{x:0,y:0},exchange:{radial:0,spin:0}});
  const near={type:"eddy",x:.55,y:.5,energy:.68},far={...near,x:.98};
  const sensed=sampleSymbiosis({...frame,life:near},rhythm);
  assert.ok(sensed.energy>sampleSymbiosis({...frame,life:far},rhythm).energy&&sensed.tilt.x>0);
  const quiet=sampleSymbiosis({...frame,life:near,focused:1},rhythm);
  assert.ok(quiet.energy<sensed.energy*.1&&quiet.exchange.radial<sensed.exchange.radial*.1);
  assert.ok(sensed.exchange.radial<=.131&&sensed.exchange.spin<=.125);
  const wave={x:600,y:400,age:0,amplitude:1};
  assert.ok(sampleSymbiosis({...frame,waves:[wave]},rhythm).energy>0);
  assert.equal(sampleSymbiosis({...frame,waves:[{...wave,age:2.2}]},rhythm).energy,0);
  const pearl=pearlGeometry({center:core,environment:sensed.energy});
  assert.ok(pearl.energy>pearlGeometry({center:core}).energy);
});
test("core exchange is continuous decays away and leaves native center fixed",()=>{
  const e={radial:.13,spin:.125};
  assert.deepEqual(coreExchange(0,0,0,0,e),{x:0,y:0});
  assert.deepEqual(coreExchange(.2,.3,0,0,null),{x:.2,y:.3});
  const a=coreExchange(.18,0,0,0,e),b=coreExchange(.18001,0,0,0,e);
  assert.ok(Math.hypot(a.x-b.x,a.y-b.y)<.00002);
  assert.ok(a.x>.18&&a.y>0);
  const far=coreExchange(1,0,0,0,e);
  assert.ok(Math.hypot(far.x-1,far.y)<1e-6);
  for(let x=-1;x<=1;x+=.05)for(let y=-1;y<=1;y+=.05){
    const p=coreExchange(x,y,0,0,e);
    assert.ok(Math.hypot(p.x-x,p.y-y)<.021);
  }
});

test("ecology migrates continuously across aspect ratios and evolves spatial extent",()=>{
  for(const type of ["eddy","bloom","swell"])for(const [width,height] of [[1440,900],[390,844],[3840,720]]){
    const span=Math.min(width,height);
    const event={type,x:.52,y:.48,angle:1.1,spin:-1,aspectX:span/width,aspectY:span/height};
    let prev=evolveOceanEvent(event,0);
    assert.equal(prev.x,event.x);assert.equal(prev.y,event.y);
    for(let i=1;i<=100;i++){
      const next=evolveOceanEvent(event,i/100);
      assert.ok(next.x>=.06&&next.x<=.94&&next.y>=.06&&next.y<=.94);
      assert.ok(next.size>=.72&&next.size<=1.22+1e-8&&next.size>=prev.size);
      assert.ok(Math.hypot((next.x-prev.x)*width,(next.y-prev.y)*height)/span<.004);
      prev=next;
    }
    assert.ok(Math.hypot((prev.x-event.x)*width,(prev.y-event.y)*height)/span>.06);
  }
});
test("ecology preserves one retiring event and migration does not jump on resize",()=>{
  const life=createOceanLife(()=>.25);
  life.reset(0);
  life.sample(9000,true,{width:1440,height:900});
  const a=life.sample(10300,true,{width:1440,height:900});
  const b=life.sample(10300,true,{width:390,height:844});
  assert.deepEqual(a,b);
  const retiring=life.sample(10300,false);
  assert.deepEqual(retiring,a);
  const later=life.sample(10560,true);
  assert.equal(later.type,a.type);
  assert.ok(later.energy<a.energy&&later.age>a.age);
  assert.equal(life.sample(10820,true),null);
  const next=life.sample(20000,true);
  assert.ok(next&&next.type!==a.type&&next.energy===0);
});

test("tidal sensing fades continuously across leave and reentry without a ghost release",()=>{
  const input=createTidalInput();
  input.move(100,100,0,400);
  let a=input.sample(100,100);
  input.leave();
  const b=input.sample(200,100);
  assert.ok(b.presence>0&&b.presence<a.presence);
  input.move(350,200,200,400);
  const c=input.sample(200,0);
  assert.deepEqual(c.pointer,b.pointer);
  assert.equal(c.presence,b.presence);
  const d=input.sample(250,50);
  assert.ok(d.pointer.x>b.pointer.x&&d.pointer.x<350&&d.presence>c.presence);
  input.begin(1,350,200,260,400,true);
  assert.equal(input.end(1,350,200,290,400,false),null);
  input.reset();
  const reset=input.sample(300,100);
  assert.deepEqual(reset.pointer,{x:0,y:0});
  assert.deepEqual(reset.press,{x:0,y:0});
  assert.equal(reset.presence,0);
});
test("local perception attenuates distant and focused interaction",()=>{
  const core={x:600,y:400},sample=(x,y,focused=0,presence=1)=>senseTidalInput({pointer:{x,y},presence},core,1200,800,focused);
  const near=sample(680,400),far=sample(1100,400);
  assert.ok(near.proximity>far.proximity&&near.tilt.x>far.tilt.x);
  assert.equal(near.tilt.y,0);
  assert.ok(sample(680,400,1).proximity<near.proximity*.16);
  assert.deepEqual(sample(680,400,0,0),{proximity:0,tilt:{x:0,y:0},waterPresence:0});
  assert.deepEqual(sample(600,400).tilt,{x:0,y:0});
  for(const x of [0,400,600,800,1200])for(const y of [0,400,800]){
    const s=sample(x,y);
    assert.ok(s.proximity>=0&&s.proximity<=1&&Math.hypot(s.tilt.x,s.tilt.y)<=1);
  }
});

test("tide expiry tapers smoothly for both signed impulses",()=>{
  const tide=createTide();
  tide.pulse(0,0,0,1);tide.pulse(1,1,0,-1);
  assert.deepEqual(tide.sample(1700).map(w=>w.amplitude),[1,-1]);
  const middle=tide.sample(1950);
  assert.ok(Math.abs(middle[0].amplitude-.5)<1e-8);
  assert.ok(Math.abs(middle[1].amplitude+.5)<1e-8);
  assert.ok(Math.abs(tide.sample(2199)[0].amplitude)<.0001);
  assert.equal(tide.sample(2200).length,0);
});
test("mixed ecology and interaction remain bounded over a simulated hour",()=>{
  let seed=1234567;
  const random=()=>{seed=(Math.imul(seed,1664525)+1013904223)>>>0;return seed/4294967296;};
  const life=createOceanLife(random),rhythm=createLivingRhythm(random),tide=createTide(),input=createTidalInput();
  life.reset(0);
  const core={x:720,y:450},width=1440,height=900;
  let events=0,previous=null,lastTime=0;
  for(let now=100;now<=3600000;now+=100){
    const phase=now%37000,active=phase<1300,focused=phase>25000&&phase<28000;
    if(phase===100){input.begin(1,500,400,now,900,true);tide.pulse(600,400,now,1);}
    if(active)input.move(500+phase*.15,400,now,900);
    if(phase===1300){const pulse=input.end(1,695,400,now,900);if(pulse)tide.pulse(pulse.x,pulse.y,now,pulse.amplitude);input.leave();}
    const gesture=input.sample(now,100),state=rhythm.sample(100,active?1:0);
    const living=life.sample(now,!active&&!focused,{width,height}),waves=tide.sample(now);
    if(living&&(!previous||living.type!==previous.type))events++;
    previous=living;
    const sense=senseTidalInput(gesture,core,width,height,Number(focused));
    const coupled=sampleSymbiosis({width,height,core,life:living,waves,focused:Number(focused)},state);
    assert.ok(state.time>=lastTime&&state.time-lastTime<=.121);
    lastTime=state.time;
    assert.ok(waves.length<=4&&(!living||living.energy>=0&&living.energy<=.68));
    assert.ok(coupled.energy>=0&&coupled.energy<=1&&sense.waterPresence>=0&&sense.waterPresence<=1);
    const p=coreExchange(.2,.3,0,0,coupled.exchange);
    assert.ok(Number.isFinite(p.x+p.y));
  }
  assert.ok(events>50);
  const before=rhythm.sample(0,1);
  rhythm.clearArousal();
  const after=rhythm.sample(0,0);
  assert.equal(after.time,before.time);
  assert.equal(after.breath,before.breath);
  assert.equal(after.arousal,0);
});

test("branch morphology grows and retires the same bounded optical path",()=>{
  assert.deepEqual(branchMorphology(0),{connection:0,seam:0});
  assert.deepEqual(branchMorphology(.64),{connection:1,seam:0});
  assert.deepEqual(branchMorphology(1),{connection:1,seam:1});
  let previous=branchMorphology(0);
  for(let i=1;i<=100;i++){
    const next=branchMorphology(i/100);
    assert.ok(next.connection>=previous.connection&&next.seam>=previous.seam);
    assert.ok(next.connection<=1&&next.seam<=1);
    assert.ok(next.seam===0||next.connection===1);
    previous=next;
  }
  for(const width of [320,390,1440]){
    const root={left:0,top:0,width,height:600};
    const head={left:20,top:110,width:90,height:20};
    const content={left:15,top:138,width:width-30,height:300,bottom:438};
    const seam=branchSeam(head,content,root);
    assert.deepEqual(seam[0],{x:22.5,y:120});
    assert.equal(seam[3].x,16);
    assert.ok(seam[3].y<=242&&seam[3].y>=content.top);
    for(let i=0;i<=100;i++){
      const p=cubicAt(seam,i/100);
      assert.ok(p.x>=16&&p.x<=22.5&&p.y>=120&&p.y<=242);
    }
    assert.equal(branchSeam(head,{...content,height:0},root),null);
  }
});

test("domain embodiments follow visible native anchors with bounded tributaries",()=>{
  for(const width of [320,390,1440]){
    const root={left:0,top:0,width,height:600};
    const head={left:20,top:110,width:90,height:20};
    const content={left:15,top:138,width:width-30,height:300,bottom:438,right:width-15};
    const rect=(x,y,w,h)=>({left:x,top:y,width:w,height:h,right:x+w,bottom:y+h});
    const rows=[rect(28,146,32,32),rect(28,206,32,32),rect(28,266,32,32),rect(28,326,32,32),rect(28,430,32,32)];
    const models=branchEmbodiment("models",head,content,root,rows);
    const tools=branchEmbodiment("tools",head,content,root,[rect(20,148,width-40,52),rect(20,204,width-40,52)]);
    const service=branchEmbodiment("service",head,content,root,[rect(25,150,44,44)]);
    const agent=branchEmbodiment("agent",head,content,root,[rect(20,150,36,44)]);
    assert.equal(models.sprouts.length,3);
    assert.equal(tools.sprouts.length,2);
    assert.equal(service.sprouts.length,0);
    assert.deepEqual(service.trunk[3],{x:47,y:172});
    assert.deepEqual(agent.trunk[3],{x:38,y:172});
    assert.deepEqual(tools.sprouts[0].curve[3],{x:23,y:174});
    assert.deepEqual(models.sprouts[0].curve[3],{x:44,y:162});
    for(const sprout of models.sprouts){
      const [a,b,c,d]=sprout.curve;
      assert.ok(d.y-a.y>=3,"a colony tributary leaves upstream rather than at a right angle");
      assert.ok(a.y<b.y&&b.y<c.y&&c.y<d.y);
      assert.ok(a.x<=b.x&&b.x<=c.x&&c.x<=d.x);
      assert.ok(Math.abs(models.trunk[3].x-d.x)>0);
    }
    for(const body of [models,tools,service,agent]){
      assert.deepEqual(body.trunk[0],{x:22.5,y:120});
      const complete=embodimentFrame(body,1);
      assert.equal(complete.length,body.sprouts.length+1);
      assert.ok(complete.every(p=>p.strength===1));
      for(let i=0;i<=100;i++){
        const paths=embodimentFrame(body,i/100);
        assert.ok(paths.length<=4);
        for(const path of paths)for(const p of path.curve)
          assert.ok(Number.isFinite(p.x+p.y)&&p.x>=0&&p.x<=width&&p.y>=0&&p.y<=content.bottom);
      }
      assert.deepEqual(embodimentFrame(body,0)[0].curve,[body.trunk[0],body.trunk[0],body.trunk[0],body.trunk[0]]);
    }
    assert.equal(branchEmbodiment("models",head,content,root,[rows[4]]).sprouts.length,0);
  }
});

test("rapid branch retargeting shares a bounded optical budget without resetting phases",()=>{
  let phases=[1,0,0,0];
  const zero=transferBranches(phases,1,0);
  assert.deepEqual(zero.map(v=>v.phase),phases);
  for(let i=0;i<240;i++){
    const selected=Math.floor(i/3)%4;
    const frame=transferBranches(phases,selected,16);
    assert.ok(frame.reduce((sum,v)=>sum+v.weight,0)<=1.000000001);
    for(let j=0;j<4;j++){
      assert.ok(frame[j].phase>=0&&frame[j].phase<=1);
      assert.ok(Math.abs(frame[j].phase-phases[j])<=16/220+1e-8);
      assert.ok(j===selected?frame[j].phase>=phases[j]:frame[j].phase<=phases[j]);
    }
    phases=frame.map(v=>v.phase);
  }
  const settled=transferBranches(phases,2,1000);
  assert.deepEqual(settled.map(v=>v.phase),[0,0,1,0]);
  assert.deepEqual(settled.map(v=>v.weight),[0,0,1,0]);
  assert.deepEqual(transferBranches(phases,-1,1000).map(v=>v.weight),[0,0,0,0]);
  assert.deepEqual(transferBranches(phases,0,0,true).map(v=>v.phase),[1,0,0,0]);
});
test("retiring optical snapshots remap without losing attachment or growing geometry",()=>{
  const root={left:0,top:0,width:1440,height:900};
  const head={left:200,top:200,width:90,height:20};
  const content={left:195,top:230,width:600,height:300,right:795,bottom:530};
  const body=branchEmbodiment("models",head,content,root,[{left:215,top:240,width:32,height:32,right:247,bottom:272}]);
  const projected=remapEmbodiment(body,390/1440,844/900);
  assert.equal(projected.sprouts.length,body.sprouts.length);
  assert.equal(projected.sprouts[0].arrival,body.sprouts[0].arrival);
  for(const u of [0,.2,.6,1]){
    const a=embodimentFrame(body,u),b=embodimentFrame(projected,u);
    assert.equal(a.length,b.length);
    for(let i=0;i<a.length;i++)for(let j=0;j<4;j++){
      assert.ok(Math.abs(a[i].curve[j].x*390/1440-b[i].curve[j].x)<1e-8);
      assert.ok(Math.abs(a[i].curve[j].y*844/900-b[i].curve[j].y)<1e-8);
    }
  }
  assert.equal(remapEmbodiment(null,1,1),null);
});

test("dissolution retires content before outer currents at different frame cadences",()=>{
  assert.equal(dissolutionGrowth(1,false,[1,0,0,0],100),1);
  assert.ok(Math.abs(dissolutionGrowth(1,false,[.25,0,0,0],91)-.9)<1e-8);
  assert.equal(dissolutionGrowth(1,false,[0,0,0,0],360),0);
  assert.equal(dissolutionGrowth(.4,true,[.8,0,0,0],0),.4);
  assert.equal(dissolutionGrowth(.4,true,[.8,0,0,0],360),1);
  assert.equal(dissolutionGrowth(1,false,[1,1,1,1],0,true),0);
  for(const dt of [8,16,33,100]){
    let growth=1,phases=[1,.3,0,0],elapsed=0;
    while(growth>0&&elapsed<1000){
      const next=dissolutionGrowth(growth,false,phases,dt);
      assert.ok(next<=growth&&next>=0);
      if(Math.max(...phases)*220>=dt)assert.equal(next,growth);
      phases=transferBranches(phases,-1,dt).map(v=>v.phase);
      growth=next;elapsed+=dt;
    }
    assert.equal(growth,0);
    assert.deepEqual(phases,[0,0,0,0]);
    assert.ok(elapsed>=580-1e-8&&elapsed<=580+2*dt);
  }
});

test("model embodiment measures only the leading visible anchors in a large list",()=>{
  let rowsRead=0,anchorsRead=0;
  const rect=(x,y,w,h)=>({left:x,top:y,width:w,height:h,right:x+w,bottom:y+h});
  const rows=Array.from({length:10000},(_,i)=>({
    getBoundingClientRect(){rowsRead++;return rect(20,i*66,600,66);},
    querySelector(){return {getBoundingClientRect(){anchorsRead++;return rect(28,i*66+17,32,32);}};}
  }));
  const content=rect(15,66000+12,640,500);
  const measured=measureModelAnchors(rows,content);
  assert.equal(measured.length,3);
  assert.equal(measured[0].top,66017);
  assert.equal(measured[2].top,66149);
  assert.ok(rowsRead<24&&anchorsRead===3);
  assert.deepEqual(measureModelAnchors(rows,{...content,height:0}),[]);
  const end=measureModelAnchors(rows,rect(15,660001,640,500));
  assert.deepEqual(end,[]);
});

test("bloom morphology varies within fixed quadrants and survives continuous reversal",()=>{
  let seed=71;
  const random=()=>((seed=(Math.imul(seed,1664525)+1013904223)>>>0)/4294967296);
  const profiles=Array.from({length:128},()=>sampleBloom(random));
  assert.equal(new Set(profiles.map(p=>p.phase)).size,128);
  assert.ok(profiles.some(p=>p.bend<0)&&profiles.some(p=>p.bend>0));
  for(const profile of profiles){
    assert.ok(Math.abs(profile.x)<=3.2&&Math.abs(profile.y)<=4);
    assert.ok(profile.width>=.84&&profile.width<=1.26);
    for(const [x,y] of [[24,24],[76,24],[24,76],[76,76]]){
      assert.equal(Math.sign(x-50),Math.sign(x+profile.x-50));
      assert.equal(Math.sign(y-50),Math.sign(y+profile.y-50));
    }
    assert.equal(bloomProgress(0,profile.lag),0);
    assert.equal(bloomProgress(1,profile.lag),1);
    let last=0;
    for(let i=0;i<=100;i++){
      const v=bloomProgress(i/100,profile.lag);
      assert.ok(v>=last&&v<=1);last=v;
    }
    const t=(1-profile.pulse)/profile.flow;
    assert.ok(bloomPulse(t-.0001,profile).energy<.000001);
    assert.ok(bloomPulse(t+.0001,profile).energy<.000001);
  }
});

test("focused water retains broad volume without moving native navigation",()=>{
  const core={x:720,y:100},region={x:720,y:320};
  assert.deepEqual(oceanSpatialCenter(core,region,1440,900,0).core,core);
  const focused=oceanSpatialCenter(core,region,1440,900,1);
  assert.ok(focused.core.y>300&&focused.core.y<432);
  assert.ok(focused.confluence.y>core.y&&focused.confluence.y<region.y);
  assert.equal(core.y,100);
});
