import { test } from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const source = await readFile(new URL("../../../infrastructure/services/configuration_host/assets/static/scene.js", import.meta.url), "utf8");
const { cubicAt, filament, membranePlacement, createLivingEvents } = await import("data:text/javascript;base64," + Buffer.from(source).toString("base64"));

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

test("membrane stays within measured bounds and retains its origin",()=>{
  for(const width of [320,390,1440]){
    const panelWidth=Math.min(660,width-32),panelHeight=360;
    const top=72,bottom=500;
    for(const x of [width*.23,width*.5,width*.77]){
      const y=top+30;
      const p=membranePlacement({width,top,bottom,panelWidth,panelHeight,x,y});
      assert.equal(p.x,width/2);
      assert.equal(p.y,(top+bottom)/2);
      assert.ok(p.x-panelWidth/2>=16);
      assert.ok(p.x+panelWidth/2<=width-16);
      assert.ok(p.y-panelHeight/2>=top);
      assert.ok(p.y+panelHeight/2<=bottom);
      assert.equal(p.x-panelWidth/2+p.originX,x);
      assert.equal(p.y-panelHeight/2+p.originY,y);
    }
  }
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
