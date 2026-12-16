// A bounded, shared tide state. The GPU and Canvas renderers consume the same frame.
const clamp=(v,a,b)=>Math.max(a,Math.min(b,v));
const smooth=v=>{const t=clamp(v,0,1);return t*t*(3-2*t);};
const tideFade=age=>1-smooth((age-1.7)/.5);
export function createTide(limit=4){
  let waves=[];
  limit=Math.max(1,Math.min(4,Math.floor(limit)||4));
  return {
    pulse(x,y,now,amplitude=1){
      if(![x,y,now,amplitude].every(Number.isFinite))return;
      waves=waves.filter(w=>now-w.at<2200);
      waves.push({x,y,at:now,amplitude:clamp(amplitude,-1,1)});
      if(waves.length>limit)waves.shift();
    },
    sample(now){waves=waves.filter(w=>now-w.at<2200);return waves.map(w=>{const age=Math.max(0,now-w.at)/1000;return {x:w.x,y:w.y,age,amplitude:w.amplitude*tideFade(age)};});},
    clear(){waves=[];}
  };
}
// Passive optical input: no DOM ownership, timers, capture, or business actions.
// Positions are CSS pixels; velocity is normalized to the short viewport axis.
export function createTidalInput(){
  const pt=(x=0,y=0)=>({x,y});
  const mix=(a,b,k)=>a+(b-a)*k;
  let target=pt(),position=pt(),velocity=pt(),speed=pt(),seen=false,inside=false,last=0,down=null,presence=0,charge=0,pressPoint=pt();
  function move(x,y,now,span){
    if(![x,y,now,span].every(Number.isFinite)||span<=0)return;
    if(!seen||!inside){
      if(!seen||presence<.015)position=pt(x,y);
      velocity=pt();seen=true;
    }
    else{
      const elapsed=Math.max(8,now-last);
      const factor=1000/elapsed/span;
      const vx=(x-target.x)*factor,vy=(y-target.y)*factor;
      const magnitude=Math.hypot(vx,vy);
      const scale=magnitude>1.6?1.6/magnitude:1;
      velocity=pt(vx*scale,vy*scale);
    }
    target=pt(x,y);inside=true;last=now;
    if(down)down.travel=Math.max(down.travel,Math.hypot(x-down.x,y-down.y)/span);
  }
  function begin(id,x,y,now,span,releaseWave){
    if(down||!Number.isFinite(now))return false;
    move(x,y,now,span);
    down={id,x,y,at:now,travel:0,releaseWave};
    pressPoint=pt(x,y);return true;
  }
  function end(id,x,y,now,span,allow=true){
    if(!down||down.id!==id)return null;
    move(x,y,now,span);
    const gesture=down;down=null;
    if(!allow||!gesture.releaseWave||(gesture.releaseWave==="drag"&&gesture.travel<.025))return null;
    return {x,y,amplitude:clamp(.16+clamp((now-gesture.at)/900,0,1)*.48+gesture.travel*.38,.16,.8)};
  }
  function sample(now,elapsed){
    const dt=clamp(elapsed,0,100);
    const k=1-Math.exp(-dt/65);
    const v=now-last>100?Math.exp(-dt/100):1;
    velocity.x*=v;velocity.y*=v;
    position=pt(mix(position.x,target.x,k),mix(position.y,target.y,k));
    speed=pt(mix(speed.x,velocity.x,k),mix(speed.y,velocity.y,k));
    presence=mix(presence,inside?1:0,1-Math.exp(-dt/(inside?95:220)));
    charge=mix(charge,down?clamp(.12+(now-down.at)/750,.12,1):0,1-Math.exp(-dt/85));
    return {pointer:{...position},motion:{...speed},presence,charge,press:{...pressPoint}};
  }
  function leave(){inside=false;velocity=pt();}
  function cancel(id){if(id===undefined||down?.id===id)down=null;}
  function reset(){down=null;seen=false;inside=false;presence=0;charge=0;target=pt();position=pt();velocity=pt();speed=pt();pressPoint=pt();last=0;}
  return {move,begin,end,sample,leave,cancel,reset};
}
// Local perception is a projection, never a second gesture owner.
export function senseTidalInput(gesture,core,width,height,focused=0){
  const span=Math.max(1,Math.min(width,height));
  const dx=(gesture.pointer.x-core.x)/span,dy=(gesture.pointer.y-core.y)/span;
  const proximity=Math.exp(-(dx*dx+dy*dy)/.13)*clamp(gesture.presence,0,1);
  const quiet=1-.85*clamp(focused,0,1);
  return {proximity:proximity*quiet,tilt:{x:clamp(dx*2,-1,1)*proximity*quiet,y:clamp(dy*2,-1,1)*proximity*quiet},
    waterPresence:clamp(gesture.presence,0,1)*quiet};
}
// Ocean life has no timer or independent render loop. One event owns the
// environment at a time; interaction may retire it but never restart it.
// A bounded analytic trajectory avoids frame-dependent particle simulation.
export function evolveOceanEvent(event,age){
  const u=clamp(age,0,1),a=event.angle,spin=event.spin;
  const travel=event.type==="swell"?.065:event.type==="eddy"?.10:.14;
  const bend=spin*Math.sin(Math.PI*u)*travel*.34;
  const x=clamp(event.x+event.aspectX*(Math.cos(a)*travel*u-Math.sin(a)*bend),.06,.94);
  const y=clamp(event.y+event.aspectY*(Math.sin(a)*travel*u+Math.cos(a)*bend),.06,.94);
  const size=.72+.50*smooth(u);
  return {x,y,size,angle:a+spin*.42*u};
}
export function createOceanLife(random=Math.random){
  const types=["eddy","bloom","swell"];
  const rand=()=>clamp(random(),0,.999999);
  let active=null,previous=null,next=Infinity;
  function schedule(now){next=now+6500+rand()*6500;}
  function reset(now){active=null;previous=null;schedule(now);}
  function strength(event,now){
    const age=clamp((now-event.at)/event.duration,0,1);
    return event.energy*smooth(age/.22)*smooth((1-age)/.32);
  }
  function sample(now,allowed=true,viewport=null){
    if(active){
      const {retire}=active;
      if(now>=active.at+active.duration||(retire&&now>=retire.at+520)){
        active=null;schedule(now);
      }
    }
    if(!allowed){
      if(active&&!active.retire)active.retire={at:now,energy:strength(active,now)};
      if(!active&&now>=next)schedule(now);
    }else if(!active&&now>=next){
      const options=types.filter(type=>type!==previous);
      const type=options[Math.floor(rand()*options.length)];
      const w=Math.max(1,viewport?.width??1),h=Math.max(1,viewport?.height??1),span=Math.min(w,h);
      active={type,x:.18+rand()*.64,y:.19+rand()*.62,at:now,duration:3600+rand()*2400,
        energy:.38+rand()*.30,angle:rand()*Math.PI*2,spin:rand()<.5?-1:1,seed:rand()*1000,
        aspectX:span/w,aspectY:span/h,retire:null};
      previous=type;
    }
    if(!active)return null;
    const age=clamp((now-active.at)/active.duration,0,1);
    const energy=active.retire?Math.min(strength(active,now),active.retire.energy*(1-smooth((now-active.retire.at)/520))):strength(active,now);
    const {type,spin,seed}=active;
    return {type,...evolveOceanEvent(active,age),age,energy,spin,seed};
  }
  return {reset,sample};
}
// Both directions of exchange are sampled from the same frame. No event is
// created by the response itself: the coupling cannot feed back indefinitely.
export function sampleSymbiosis({width,height,core,life=null,waves=[],focused=0},rhythm){
  const span=Math.max(1,Math.min(width,height)),quiet=1-.92*clamp(focused,0,1);
  let energy=0,tx=0,ty=0;
  function receive(x,y,strength){
    const dx=(x-core.x)/span,dy=(y-core.y)/span,r=Math.hypot(dx,dy);
    const weight=clamp(strength,0,1)*Math.exp(-r*r/.19)*quiet;
    energy+=weight;
    tx+=dx/Math.max(.08,r)*weight;ty+=dy/Math.max(.08,r)*weight;
  }
  if(life)receive(life.x*width,life.y*height,life.energy);
  for(const wave of waves){
    const r=Math.hypot(wave.x-core.x,wave.y-core.y)/span;
    const front=r-wave.age*.49;
    if(wave.age<2.2)receive(wave.x,wave.y,Math.abs(wave.amplitude)*Math.exp(-front*front/.018-wave.age*1.5)*.55);
  }
  const sensed=clamp(energy,0,1);
  const breath=clamp(rhythm.breath,-1,1),arousal=clamp(rhythm.arousal,0,1);
  return {energy:sensed,tilt:{x:clamp(tx,-1,1),y:clamp(ty,-1,1)},
    exchange:{radial:(breath*.085+arousal*.045)*quiet,spin:(arousal*.09+sensed*.035)*quiet}};
}
// Bounded local refraction around the core; the field vanishes at the center
// and decays with distance. The same coefficients are used in GLSL.
export function coreExchange(x,y,cx,cy,exchange){
  const dx=x-cx,dy=y-cy,local=Math.exp(-(dx*dx+dy*dy)/.065);
  const radial=clamp(exchange?.radial??0,-.13,.13),spin=clamp(exchange?.spin??0,0,.125);
  return {x:x+local*(dx*radial-dy*spin),y:y+local*(dy*radial+dx*spin)};
}
// One normalized local field is used by the software renderer and mirrored in GLSL.
export function lifeDisplacement(x,y,life,aspectX=1,aspectY=1){
  if(!life||life.energy<=0)return {x,y};
  const dx=x-(life.x-.5)*aspectX,dy=y-(life.y-.5)*aspectY;
  const r=Math.hypot(dx,dy),e=life.energy,size=clamp(life.size??1,.72,1.22);
  const local=Math.exp(-r*r/(.048*size*size));
  if(life.type==="eddy")return {x:x-dy*local*e*life.spin*.72,y:y+dx*local*e*life.spin*.72};
  if(life.type==="swell"){
    const a=(Math.sin((r-life.age*.30*size)*21)*Math.exp(-r*r/(.12*size*size)))*e*.035;
    return {x:x+dx/Math.max(.015,r)*a,y:y+dy/Math.max(.015,r)*a};
  }
  return {x:x+dx*local*e*.12,y:y+dy*local*e*.12};
}
const hash=v=>{const n=Math.sin(v*12.9898+78.233)*43758.5453;return n-Math.floor(n);};
// Not a starfield: a bounded, moving shoal exists only for one bloom.
export function bloomParticles(life,width,height){
  if(!life||life.type!=="bloom"||life.energy<=0)return [];
  const s=Math.min(width,height),count=width<620?18:32;
  return Array.from({length:count},(_,i)=>{
    const key=life.seed+i*7.13,a=hash(key)*Math.PI*2;
    const radius=(.018+.085*Math.sqrt(hash(key+1)))*s*clamp(life.size??1,.72,1.22);
    const turn=a+life.age*.65*life.spin;
    return {x:life.x*width+Math.cos(turn)*radius,
      y:life.y*height+Math.sin(turn)*radius*.62,
      radius:.45+hash(key+2)*1.05,
      opacity:life.energy*(.14+.52*hash(key+3))*(.72+.28*Math.sin(life.age*9+key))};
  });
}
export function drawOceanLife(ctx,frame,colors){
  const {life,width,height,focus,focused}=frame;
  if(!life||life.energy<=0)return;
  const particles=bloomParticles(life,width,height);
  if(!particles.length)return;
  ctx.save();
  for(const p of particles){
    const quiet=1-.86*focused*Math.exp(-(((p.x-focus.x)/width)**2+((p.y-focus.y)/height)**2)/.075);
    const a=p.opacity*quiet;
    ctx.beginPath();ctx.arc(p.x,p.y,p.radius,0,Math.PI*2);
    ctx.fillStyle="rgba("+colors.pearl+","+a+")";ctx.fill();
  }
  ctx.restore();
}
export function oceanResolution(width,height,dpr=1){
  const scale=Math.min(Math.max(.5,dpr)*.8,1,Math.sqrt(480000/Math.max(1,width*height)));
  return [Math.max(1,Math.round(width*scale)),Math.max(1,Math.round(height*scale))];
}
// Analytic flow map: no persistent simulation textures, no extra animation clock.
export function currentPoint(x,y,time,coreX,coreY,awake){
  const t=time*.105;
  const dx=x-coreX,dy=y-coreY;
  const turn=Math.exp(-(dx*dx+dy*dy)/.19)*(.18+.24*awake);
  const a=x-dy*turn,b=y+dx*turn;
  return {
    x:a+.055*Math.sin(b*5.2+t)+.025*Math.sin(a*9.1-b*3.4-t*.71),
    y:b+.12*Math.sin(a*3.2+t*.73)+.045*Math.sin(a*7.4+b*2.1-t*.51)
  };
}
export function currentEnvelope(x,y){
  return .48+.52*Math.pow(.5+.5*Math.sin(x*3.7+y*2.3),2);
}
// Optical depth is a projection of one field, not three independent simulations.
// The same calibrated profiles drive the GPU and bounded software renderer.
const depthProfiles=Object.freeze([
  Object.freeze({rate:.34,response:.18,turn:.42,drift:.024,phase:0,width:.066,opacity:.065}),
  Object.freeze({rate:.68,response:.57,turn:.73,drift:.018,phase:2.1,width:.028,opacity:.095}),
  Object.freeze({rate:1,response:1,turn:1,drift:.012,phase:4.2,width:.005,opacity:.14})
]);
export function depthPoint(x,y,dx,dy,time,coreX,coreY,awake,layer){
  const p=depthProfiles[layer],t=time*.105*p.rate+p.phase;
  return currentPoint(x+dx*p.response+p.drift*Math.sin(t),y+dy*p.response+p.drift*Math.cos(t*.71),
    time*p.rate,coreX,coreY,awake*p.turn);
}
const depthArgs=layer=>{
  const p=depthProfiles[layer];
  return [p.rate,p.response,p.turn,p.drift,p.phase].map(v=>v.toFixed(3)).join(",");
};
const vertex=`#version 300 es
void main(){vec2 p=vec2(float((gl_VertexID<<1)&2),float(gl_VertexID&2));gl_Position=vec4(p*2.0-1.0,0.0,1.0);}`;
const fragment=`#version 300 es
precision highp float;
out vec4 frag;
uniform vec2 u_resolution,u_aspect,u_core,u_pointer,u_focus,u_motion,u_press,u_confluence;
uniform vec4 u_waves[4];
uniform vec4 u_life;
uniform vec4 u_lifeShape;
uniform vec2 u_exchange;
uniform float u_time,u_awake,u_presence,u_focused,u_charge;
uniform vec3 u_deep,u_water,u_light;
float envelope(float x,float s){return exp(-x*x/s);}
vec2 currentPoint(vec2 p,vec2 core,float time,float awake){
  float t=time*.105;
  vec2 d=p-core;
  float turn=exp(-dot(d,d)/.19)*(.18+.24*awake);
  vec2 a=p+vec2(-d.y,d.x)*turn;
  return a+vec2(.055*sin(a.y*5.2+t)+.025*sin(a.x*9.1-a.y*3.4-t*.71),
                .12*sin(a.x*3.2+t*.73)+.045*sin(a.x*7.4+a.y*2.1-t*.51));
}
vec2 depthPoint(vec2 p,vec2 delta,vec2 core,float time,float awake,float rate,float response,float turn,float drift,float phase){
  float t=time*.105*rate+phase;
  return currentPoint(p+delta*response+drift*vec2(sin(t),cos(t*.71)),core,time*rate,awake*turn);
}
float currentEnvelope(vec2 q){
  return .48+.52*pow(.5+.5*sin(q.x*3.7+q.y*2.3),2.0);
}
void main(){
  vec2 uv=vec2(gl_FragCoord.x/u_resolution.x,1.0-gl_FragCoord.y/u_resolution.y);
  vec2 p=(uv-.5)*u_aspect;
  vec2 core=(u_core-.5)*u_aspect;
  vec2 ptr=(u_pointer-.5)*u_aspect;
  vec2 q=p;
  float t=u_time*.105;
  vec2 d=p-ptr;
  float pd=length(d);
  q+=d*envelope(pd,.024)*(.72*u_presence);
  // Directional wake follows pointer velocity, rather than a radial hover glow.
  vec2 velocity=u_motion;
  float speed=length(velocity);
  vec2 direction=velocity/max(speed,.001);
  vec2 wake=d+direction*.11;
  float along=dot(wake,direction),across=dot(wake,vec2(-direction.y,direction.x));
  q-=velocity*.095*exp(-along*along/.052-across*across/.009)*u_presence;
  vec2 press=p-(u_press-.5)*u_aspect;
  float pressure=length(press);
  q+=press*envelope(pressure,.018)*u_charge*.75;
  vec2 inlet=p-(u_confluence-.5)*u_aspect;
  float convergence=envelope(length(inlet),.095)*u_focused;
  q+=inlet*convergence*.19;
  float r=length(p-core);
  float ripple=0.0;
  for(int i=0;i<4;i++){
    vec4 w=u_waves[i];
    vec2 wd=p-(w.xy-.5)*u_aspect;
    float dist=length(wd),front=dist-w.z*.49;
    float a=w.w*exp(-w.z*1.5)*envelope(front,.012);
    ripple+=a*sin(front*32.0);
    q+=wd/max(dist,.015)*a*sin(front*32.0)*.035;
  }
  vec2 living=p-(u_life.xy-.5)*u_aspect;
  float livingR=length(living),lifeEnergy=u_life.z,lifeKind=u_life.w;
  float lifeSize=clamp(u_lifeShape.z,.72,1.22);
  float lifeLocal=exp(-livingR*livingR/(.048*lifeSize*lifeSize));
  if(lifeKind==1.0)q+=vec2(-living.y,living.x)*lifeLocal*lifeEnergy*u_lifeShape.y*.72;
  else if(lifeKind==3.0)q+=living/max(.015,livingR)*sin((livingR-u_lifeShape.x*.30*lifeSize)*21.0)*exp(-livingR*livingR/(.12*lifeSize*lifeSize))*lifeEnergy*.035;
  else if(lifeKind==2.0)q+=living*lifeLocal*lifeEnergy*.12;
  // Far sheets drift softly; middle ribbons refract; near crests follow input.
  vec2 localCore=p-core;
  q+=exp(-dot(localCore,localCore)/.065)*(localCore*u_exchange.x+vec2(-localCore.y,localCore.x)*u_exchange.y);
  vec2 delta=q-p;
  vec2 farQ=depthPoint(p,delta,core,u_time,u_awake,${depthArgs(0)});
  vec2 midQ=depthPoint(p,delta,core,u_time,u_awake,${depthArgs(1)});
  vec2 nearQ=depthPoint(p,delta,core,u_time,u_awake,${depthArgs(2)});
  float farPhase=farQ.y*5.6+farQ.x*1.5+.8*sin(farQ.x*3.2+t*.34)-t*.34;
  float sheet=pow(clamp(.5+.5*sin(farPhase),0.0,1.0),2.3);
  float midPhase=midQ.y*9.4+midQ.x*2.8+1.05*sin(midQ.x*4.6+t*.68)+.54*sin(midQ.x*9.2-midQ.y*3.2-t*.54);
  float ribbon=pow(clamp(.5+.5*sin(midPhase-t*.68),0.0,1.0),3.7);
  float phase=nearQ.y*17.0-nearQ.x*4.7+.85*sin(nearQ.x*6.1+nearQ.y*2.8+t*.61);
  float crest=pow(clamp(.5+.5*sin(phase*1.7+.42*sin(nearQ.x*13.0+t*1.5)),0.0,1.0),12.0);
  float foam=pow(clamp(.5+.5*sin(phase*4.9+midPhase*.7),0.0,1.0),20.0);
  float variation=currentEnvelope(midQ);
  float nearVariation=currentEnvelope(nearQ);
  float clearing=1.0-.84*u_focused*envelope(length((uv-u_focus)*vec2(.83,1.0)),.075);
  float edge=1.0-.64*smoothstep(.32,1.22,length(p));
  float halo=envelope(r,.095)*(.055+.07*u_awake);
  float pressLight=envelope(pressure-.055*u_charge,.0018)*u_charge*.045;
  float wakeLight=envelope(across,.003)*envelope(along,.035)*min(speed,1.0)*u_presence*.023;
  float livingLight=lifeLocal*lifeEnergy*(lifeKind==2.0?.035:.018)*(sheet+.45*crest);
  float light=sheet*.047+ribbon*(.025+.065*sheet)*variation+
    (crest*(.016+.046*ribbon)+foam*crest*.032)*nearVariation+pressLight+wakeLight+livingLight;
  vec3 color=u_deep+u_water*(.15+sheet*.29+ribbon*.085*variation+halo);
  color+=u_light*clamp((light+ripple*.035)*clearing*edge,0.0,.26);
  color*=.81+.19*edge;
  frag=vec4(color,1.0);
}`;
function compile(gl,type,source){
  const shader=gl.createShader(type);
  if(!shader)throw Error("Ocean shader unavailable");
  gl.shaderSource(shader,source);gl.compileShader(shader);
  if(!gl.getShaderParameter(shader,gl.COMPILE_STATUS)){
    const log=gl.getShaderInfoLog(shader);gl.deleteShader(shader);
    throw Error(log||"Ocean shader compilation failed");
  }
  return shader;
}
export function createOcean(canvas,root,colors,onChange=()=>{}){
  let gl=null,program=null,uniforms=null,vao=null,ready=false;
  let size=[0,0];
  const normalized=name=>colors[name].split(",").map(v=>Number(v)/255);
  const colorUniforms={deep:normalized("oceanDeep"),water:normalized("oceanWater"),light:normalized("oceanLight")};
  const packed=new Float32Array(16);
  const setMode=mode=>{
    const changed=root.dataset.oceanRenderer!==mode;
    root.dataset.oceanRenderer=mode;
    canvas.hidden=mode!=="webgl2";
    if(changed)onChange();
  };
  function initialize(){
    let vs=null,fs=null;
    program=null;vao=null;ready=false;
    try{
      gl=canvas.getContext("webgl2",{alpha:false,antialias:false,depth:false,stencil:false,powerPreference:"low-power"});
      if(!gl)throw Error("WebGL2 unavailable");
      vs=compile(gl,gl.VERTEX_SHADER,vertex);fs=compile(gl,gl.FRAGMENT_SHADER,fragment);
      program=gl.createProgram();
      if(!program)throw Error("Ocean program unavailable");
      gl.attachShader(program,vs);gl.attachShader(program,fs);gl.linkProgram(program);
      if(!gl.getProgramParameter(program,gl.LINK_STATUS))throw Error(gl.getProgramInfoLog(program));
      vao=gl.createVertexArray();
      if(!vao)throw Error("Ocean vertex array unavailable");
      gl.bindVertexArray(vao);gl.useProgram(program);
      uniforms=Object.fromEntries(["resolution","aspect","core","pointer","focus","motion","press","confluence","waves[0]","life","lifeShape","exchange","time","awake","presence","focused","charge","deep","water","light"].map(name=>[name,gl.getUniformLocation(program,"u_"+name)]));
      for(const [name,value] of Object.entries(colorUniforms))gl.uniform3fv(uniforms[name],value);
      ready=true;
    }catch{
      if(gl&&program)gl.deleteProgram(program);
      if(gl&&vao)gl.deleteVertexArray(vao);
      program=null;vao=null;ready=false;setMode("canvas2d");
    }finally{
      if(gl&&vs)gl.deleteShader(vs);
      if(gl&&fs)gl.deleteShader(fs);
    }
  }
  canvas.addEventListener("webglcontextlost",event=>{event.preventDefault();ready=false;setMode("canvas2d");});
  canvas.addEventListener("webglcontextrestored",()=>{
    initialize();
    // In reduced-motion mode there is no continuous clock to discover recovery.
    if(ready)onChange();
  });
  initialize();
  function resize(w,h,dpr){
    const next=oceanResolution(w,h,dpr);
    if(size[0]!==next[0]||size[1]!==next[1]){
      size=next;canvas.width=next[0];canvas.height=next[1];
    }
  }
  function render(frame){
    if(!ready)return false;
    if(gl.isContextLost()){ready=false;setMode("canvas2d");return false;}
    if(!size[0]||!size[1]||frame.width<=0||frame.height<=0)return false;
    const {width,height,time,core,pointer,presence,focus,focused,awake,waves,motion={x:0,y:0},charge=0,press=pointer,confluence=core,life=null,exchange=null}=frame;
    const short=Math.max(1,Math.min(width,height));
    gl.viewport(0,0,...size);gl.useProgram(program);gl.bindVertexArray(vao);
    const v2=(name,a,b)=>gl.uniform2f(uniforms[name],a,b);
    v2("resolution",...size);v2("aspect",width/short,height/short);
    for(const [name,p] of [["core",core],["pointer",pointer],["focus",focus],["press",press],["confluence",confluence]])v2(name,p.x/width,p.y/height);
    for(const [name,value] of Object.entries({time,awake,presence,focused,charge}))gl.uniform1f(uniforms[name],value);
    v2("motion",motion.x,motion.y);
    gl.uniform4f(uniforms.life,life?.x??.5,life?.y??.5,life?.energy??0,life?({eddy:1,bloom:2,swell:3}[life.type]||0):0);
    gl.uniform4f(uniforms.lifeShape,life?.age??0,life?.spin??0,life?.size??1,0);
    v2("exchange",clamp(exchange?.radial??0,-.13,.13),clamp(exchange?.spin??0,0,.125));
    packed.fill(0);
    waves.slice(-4).forEach((w,i)=>packed.set([w.x/width,w.y/height,w.age,w.amplitude],i*4));
    gl.uniform4fv(uniforms["waves[0]"],packed);
    gl.drawArrays(gl.TRIANGLES,0,3);
    if(gl.isContextLost()){ready=false;setMode("canvas2d");return false;}
    if(root.dataset.oceanRenderer!=="webgl2")setMode("webgl2");
    return true;
  }
  return {resize,render};
}
// Canvas fallback follows the same flow map, with a bounded mesh of translucent
// ribbons and narrow broken crests. No image buffers or per-frame textures.
export function drawOceanFallback(ctx,frame,colors){
  const {width:w,height:h,time,core,pointer,presence,focus,focused,waves,awake,motion={x:0,y:0},charge=0,press=pointer,confluence=core,life=null,exchange=null}=frame;
  const s=Math.max(1,Math.min(w,h)),cx=(core.x-w/2)/s,cy=(core.y-h/2)/s;
  const light=colors.oceanLight;
  const speed=Math.hypot(motion.x,motion.y);
  const ux=motion.x/Math.max(.001,speed),uy=motion.y/Math.max(.001,speed);
  const rows=w<620?20:30,steps=w<620?32:52;
  ctx.save();
  ctx.lineCap="round";ctx.lineJoin="round";
  // Partition the existing row budget among depths; no extra mesh or passes.
  for(let i=0;i<rows;i++){
    const layer=i%3,profile=depthProfiles[layer];
    const index=Math.floor(i/3),count=Math.ceil((rows-layer)/3);
    const y0=((index+.5)/count-.5)*h/s*1.34+(layer-1)*.025;
    const positions=[];
    for(let j=0;j<=steps;j++){
      const x0=(j/steps-.5)*w/s*1.14;
      let x=x0*s+w/2,y=y0*s+h/2;
      const dx=x-pointer.x,dy=y-pointer.y;
      const influence=Math.exp(-(dx*dx+dy*dy)/(s*s*.024))*.58*presence;
      x+=dx*influence;y+=dy*influence;
      const wx=dx/s+ux*.11,wy=dy/s+uy*.11;
      const along=wx*ux+wy*uy,across=-wx*uy+wy*ux;
      const wake=Math.exp(-along*along/.052-across*across/.009)*presence*.095*s;
      x-=motion.x*wake;y-=motion.y*wake;
      const px0=x-press.x,py0=y-press.y;
      const pressure=Math.exp(-(px0*px0+py0*py0)/(s*s*.018))*charge*.75;
      x+=px0*pressure;y+=py0*pressure;
      const fx=x-confluence.x,fy=y-confluence.y;
      const converge=Math.exp(-(fx*fx+fy*fy)/(s*s*.095))*focused*.19;
      x+=fx*converge;y+=fy*converge;
      for(const wave of waves){
        const wx=x-wave.x,wy=y-wave.y,dist=Math.max(1,Math.hypot(wx,wy));
        const d=dist/s-wave.age*.49;
        const a=Math.sin(d*32)*Math.exp(-d*d/.012-wave.age*1.5)*wave.amplitude*s*.027;
        x+=wx/dist*a;y+=wy/dist*a;
      }
      const displaced=lifeDisplacement((x-w/2)/s,(y-h/2)/s,life,w/s,h/s);
      const coupled=coreExchange(x0,y0,cx,cy,exchange);
      const p=depthPoint(x0,y0,displaced.x+coupled.x-2*x0,displaced.y+coupled.y-2*y0,time,cx,cy,awake,layer);
      const px=p.x*s+w/2,py=p.y*s+h/2;
      const quiet=1-.84*focused*Math.exp(-(((px-focus.x)/w*.83)**2+((py-focus.y)/h)**2)/.075);
      const fade=Math.max(0,Math.sin(Math.PI*j/steps))**.7;
      positions.push({x:px,y:py,a:quiet*fade*currentEnvelope(p.x,p.y)});
    }
    // Quantize opacity into six bands and batch disjoint segments.
    const bands=Array.from({length:6},()=>[]);
    for(let j=1;j<positions.length;j++){
      const a=positions[j-1],b=positions[j],opacity=(a.a+b.a)/2;
      if(!Number.isFinite(opacity)||opacity<.008)continue;
      const band=Math.min(5,Math.floor(opacity*6));
      bands[band].push([a,b]);
    }
    for(let band=0;band<bands.length;band++){
      const segments=bands[band];
      if(!segments.length)continue;
      const opacity=(band+.5)/6;
      ctx.beginPath();
      for(const [a,b] of segments){ctx.moveTo(a.x,a.y);ctx.lineTo(b.x,b.y);}
      if(i%4===0){
        ctx.strokeStyle="rgba("+light+","+(opacity*(layer===0?.035:layer===1?.023:.012))+")";
        ctx.lineWidth=s*profile.width;ctx.stroke();
      }
      ctx.strokeStyle="rgba("+light+","+(opacity*profile.opacity)+")";
      ctx.lineWidth=layer===0?3:layer===1?1.55:.72;ctx.stroke();
    }
  }
  if(charge>.01){
    const r=s*(.025+.055*charge);
    const pressure=ctx.createRadialGradient(press.x,press.y,0,press.x,press.y,r);
    pressure.addColorStop(0,"rgba("+light+","+(charge*.08)+")");
    pressure.addColorStop(.65,"rgba("+light+","+(charge*.04)+")");
    pressure.addColorStop(1,"rgba("+light+",0)");
    ctx.fillStyle=pressure;ctx.fillRect(press.x-r,press.y-r,r*2,r*2);
  }
  const g=ctx.createRadialGradient(core.x,core.y,0,core.x,core.y,s*.38);
  g.addColorStop(0,"rgba("+colors.oceanWater+",.21)");
  g.addColorStop(1,"rgba("+colors.oceanWater+",0)");
  ctx.fillStyle=g;ctx.fillRect(0,0,w,h);ctx.restore();
}
