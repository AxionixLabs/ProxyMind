import { test } from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const source = await readFile(new URL("../../../infrastructure/services/configuration_host/assets/static/scene.js", import.meta.url), "utf8");
const { cubicAt, filament, branchGrowth, createLivingEvents, prefixCurve, easedGrowth } = await import("data:text/javascript;base64," + Buffer.from(source).toString("base64"));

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
test("opposing neural branches bend differently while retaining endpoints", () => {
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
test("cosmetic events are bounded, cancellable and do not immediately repeat",()=>{
  const events=createLivingEvents(["models","service","tools","agent"],()=>.25);
  events.reset(0);
  assert.equal(events.sample(100),null);
  const first=events.sample(7000);
  assert.ok(first);
  assert.equal(first.progress,0);
  assert.equal(events.sample(7100,false),null);
  const next=events.sample(20000);
  assert.ok(next);
  assert.notEqual(first.type,next.type);
  events.reset(21000);
  assert.equal(events.sample(21001),null);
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
