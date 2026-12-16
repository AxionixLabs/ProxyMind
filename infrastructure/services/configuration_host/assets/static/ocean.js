// A bounded, shared tide state. The GPU and Canvas renderers consume the same frame.
const clamp=(v,a,b)=>Math.max(a,Math.min(b,v));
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
    sample(now){waves=waves.filter(w=>now-w.at<2200);return waves.map(w=>({x:w.x,y:w.y,age:Math.max(0,now-w.at)/1000,amplitude:w.amplitude}));},
    clear(){waves=[];}
  };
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
const vertex=`#version 300 es
void main(){vec2 p=vec2(float((gl_VertexID<<1)&2),float(gl_VertexID&2));gl_Position=vec4(p*2.0-1.0,0.0,1.0);}`;
const fragment=`#version 300 es
precision highp float;
out vec4 frag;
uniform vec2 u_resolution,u_aspect,u_core,u_pointer,u_focus;
uniform vec4 u_waves[4];
uniform float u_time,u_awake,u_presence,u_focused;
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
  float r=length(p-core);
  float ripple=0.0;
  for(int i=0;i<4;i++){
    vec4 w=u_waves[i];
    vec2 wd=p-(w.xy-.5)*u_aspect;
    float dist=length(wd),front=dist-w.z*.49;
    float a=w.w*exp(-w.z*1.5)*envelope(front,.012);
    ripple+=a*sin(front*32.0);
    q+=wd/max(dist,.015)*a*.045;
  }
  q=currentPoint(q,core,u_time,u_awake);
  float phase=q.y*9.4+q.x*2.8+1.05*sin(q.x*4.6+t)+.54*sin(q.x*9.2-q.y*3.2-t*.8);
  float phase2=q.y*17.0-q.x*4.7+.85*sin(q.x*6.1+q.y*2.8+t*.61);
  float sheet=pow(clamp(.5+.5*sin(phase-t),0.0,1.0),2.7);
  float crest=pow(clamp(.5+.5*sin(phase*3.4+.42*sin(q.x*13.0+t*1.5)),0.0,1.0),12.0);
  float crossing=pow(clamp(.5+.5*sin(phase2),0.0,1.0),9.0);
  float foam=pow(clamp(.5+.5*sin(phase*9.2+phase2*.7),0.0,1.0),20.0);
  float variation=currentEnvelope(q);
  float clearing=1.0-.84*u_focused*envelope(length((uv-u_focus)*vec2(.83,1.0)),.075);
  float edge=1.0-.64*smoothstep(.32,1.22,length(p));
  float halo=envelope(r,.095)*(.055+.07*u_awake);
  float light=(sheet*.10+crest*(.025+.09*sheet)+crossing*.025+foam*crest*.045)*variation;
  vec3 color=u_deep+u_water*(.19+sheet*.18*variation+halo);
  color+=u_light*clamp((light+max(0.0,ripple)*.065)*clearing*edge,0.0,.26);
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
    root.dataset.oceanRenderer=mode;
    canvas.hidden=mode!=="webgl2";
    onChange();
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
      uniforms=Object.fromEntries(["resolution","aspect","core","pointer","focus","waves[0]","time","awake","presence","focused","deep","water","light"].map(name=>[name,gl.getUniformLocation(program,"u_"+name)]));
      for(const [name,value] of Object.entries(colorUniforms))gl.uniform3fv(uniforms[name],value);
      ready=true;setMode("webgl2");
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
  canvas.addEventListener("webglcontextrestored",initialize);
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
    if(!size[0]||!size[1])return false;
    const {width,height,time,core,pointer,presence,focus,focused,awake,waves}=frame;
    const short=Math.max(1,Math.min(width,height));
    gl.viewport(0,0,...size);gl.useProgram(program);gl.bindVertexArray(vao);
    const v2=(name,a,b)=>gl.uniform2f(uniforms[name],a,b);
    v2("resolution",...size);v2("aspect",width/short,height/short);
    for(const [name,p] of [["core",core],["pointer",pointer],["focus",focus]])v2(name,p.x/width,p.y/height);
    for(const [name,value] of Object.entries({time,awake,presence,focused}))gl.uniform1f(uniforms[name],value);
    packed.fill(0);
    waves.slice(-4).forEach((w,i)=>packed.set([w.x/width,w.y/height,w.age,w.amplitude],i*4));
    gl.uniform4fv(uniforms["waves[0]"],packed);
    gl.drawArrays(gl.TRIANGLES,0,3);return true;
  }
  return {resize,render};
}
// Canvas fallback follows the same flow map, with a bounded mesh of translucent
// ribbons and narrow broken crests. No image buffers or per-frame textures.
export function drawOceanFallback(ctx,frame,colors){
  const {width:w,height:h,time,core,pointer,presence,focus,focused,waves,awake}=frame;
  const s=Math.max(1,Math.min(w,h)),cx=(core.x-w/2)/s,cy=(core.y-h/2)/s;
  const light=colors.oceanLight;
  const rows=w<620?20:30,steps=w<620?32:52;
  ctx.save();
  ctx.lineCap="round";ctx.lineJoin="round";
  for(let i=0;i<rows;i++){
    const y0=(i/(rows-1)-.5)*h/s*1.34;
    const positions=[];
    for(let j=0;j<=steps;j++){
      const x0=(j/steps-.5)*w/s*1.14;
      let x=x0*s+w/2,y=y0*s+h/2;
      const dx=x-pointer.x,dy=y-pointer.y;
      const influence=Math.exp(-(dx*dx+dy*dy)/(s*s*.024))*.58*presence;
      x+=dx*influence;y+=dy*influence;
      for(const wave of waves){
        const wx=x-wave.x,wy=y-wave.y,dist=Math.max(1,Math.hypot(wx,wy));
        const d=dist/s-wave.age*.49;
        const a=Math.sin(d*32)*Math.exp(-d*d/.012-wave.age*1.5)*wave.amplitude*s*.027;
        x+=wx/dist*a;y+=wy/dist*a;
      }
      const p=currentPoint((x-w/2)/s,(y-h/2)/s,time,cx,cy,awake);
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
        ctx.strokeStyle="rgba("+light+","+(opacity*.024)+")";
        ctx.lineWidth=s*.032;ctx.stroke();
      }
      ctx.strokeStyle="rgba("+light+","+(opacity*(i%4===0?.14:.048))+")";
      ctx.lineWidth=i%4===0?1.25:.65;ctx.stroke();
    }
  }
  const g=ctx.createRadialGradient(core.x,core.y,0,core.x,core.y,s*.38);
  g.addColorStop(0,"rgba("+colors.oceanWater+",.21)");
  g.addColorStop(1,"rgba("+colors.oceanWater+",0)");
  ctx.fillStyle=g;ctx.fillRect(0,0,w,h);ctx.restore();
}
