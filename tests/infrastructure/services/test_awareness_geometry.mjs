import { test } from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const source = await readFile(new URL("../../../infrastructure/services/configuration_host/assets/static/scene.js", import.meta.url), "utf8");
const { cubicAt, filament, branchGrowth, createLivingEvents } = await import("data:text/javascript;base64," + Buffer.from(source).toString("base64"));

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
