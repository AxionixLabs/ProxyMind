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
void main(){
  vec2 uv=vec2(gl_FragCoord.x/u_resolution.x,1.0-gl_FragCoord.y/u_resolution.y);
  vec2 p=(uv-.5)*u_aspect;
  vec2 core=(u_core-.5)*u_aspect;
  vec2 ptr=(u_pointer-.5)*u_aspect;
  vec2 q=p;
  float t=u_time*.13;
  vec2 d=p-ptr;
  float pd=length(d);
  q+=d*envelope(pd,.024)*(.72*u_presence);
  vec2 c=p-core;
  float r=length(c);
  q+=vec2(-c.y,c.x)*envelope(r,.14)*(.22+.24*u_awake);
  float ripple=0.0;
  for(int i=0;i<4;i++){
    vec4 w=u_waves[i];
    vec2 wd=p-(w.xy-.5)*u_aspect;
    float dist=length(wd),front=dist-w.z*.49;
    float a=w.w*exp(-w.z*1.5)*envelope(front,.012);
    ripple+=a*sin(front*32.0);
    q+=wd/max(dist,.015)*a*.045;
  }
  float phase=q.y*6.8+q.x*2.1+1.05*sin(q.x*4.6+t)+.54*sin(q.x*9.2-q.y*3.2-t*.8);
  phase+=.45*sin(q.y*5.8+q.x*3.1+t*.7);
  float broad=pow(clamp(.5+.5*sin(phase-t),0.0,1.0),3.2);
  float fine=pow(clamp(.5+.5*sin(phase*5.0+.42*sin(q.x*13.0+t*1.5)),0.0,1.0),14.0);
  float second=pow(clamp(.5+.5*sin(q.x*9.0-q.y*3.5+1.4*sin(phase)+t*.7),0.0,1.0),10.0);
  float light=broad*.13+fine*(.025+.065*broad)+second*.023;
  float clearing=1.0-.77*u_focused*envelope(length((uv-u_focus)*vec2(.8,1.0)),.105);
  float edge=1.0-.50*smoothstep(.28,1.05,length(p));
  float halo=envelope(r,.11)*(.055+.06*u_awake);
  vec3 color=u_deep+u_water*(.23+broad*.17+halo);
  color+=u_light*clamp((light+max(0.0,ripple)*.07)*clearing*edge,0.0,.24);
  color*=.83+.17*edge;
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
      vao=gl.createVertexArray();gl.bindVertexArray(vao);gl.useProgram(program);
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
    if(!ready||gl.isContextLost())return false;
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
// No second clock or timer: a bounded Canvas current field is the fallback.
export function drawOceanFallback(ctx,frame,colors){
  const {width:w,height:h,time,core,pointer,presence,focus,focused,waves}=frame;
  const s=Math.max(1,Math.min(w,h)),t=time*.13;
  ctx.save();
  const light=colors.oceanLight;
  for(let i=0;i<24;i++){
    const base=(i/23-.08)*h*1.16;
    ctx.beginPath();
    for(let j=0;j<=64;j++){
      const x=j/64*w;
      let y=base+Math.sin(x/s*3.6+t+i*.11)*s*.10+Math.sin(x/s*8.1-t*.7+i*.22)*s*.026;
      const dx=x-pointer.x,dy=y-pointer.y;
      y+=dy*Math.exp(-(dx*dx+dy*dy)/(s*s*.024))*.72*presence;
      for(const wave of waves){
        const d=Math.hypot(x-wave.x,y-wave.y)/s-wave.age*.49;
        y+=Math.sin(d*32)*Math.exp(-d*d/.012-wave.age*1.5)*wave.amplitude*s*.025;
      }
      if(j===0)ctx.moveTo(x,y);else ctx.lineTo(x,y);
    }
    const gradient=ctx.createLinearGradient(0,0,w,0);
    gradient.addColorStop(0,"rgba("+light+",.015)");
    const crest=clamp(.5+.2*Math.sin(i*.7+t),.05,.95);
    const quiet=focused&&Math.abs(crest-focus.x/w)<.4;
    gradient.addColorStop(crest,"rgba("+light+","+(quiet?.025:.09)+")");
    gradient.addColorStop(1,"rgba("+light+",.012)");
    ctx.strokeStyle=gradient;
    if(i%5===0){ctx.globalAlpha=.24;ctx.lineWidth=s*.022;ctx.stroke();ctx.globalAlpha=1;}
    ctx.lineWidth=i%5===0?1.6:.75;ctx.stroke();
  }
  const g=ctx.createRadialGradient(core.x,core.y,0,core.x,core.y,s*.36);
  g.addColorStop(0,"rgba("+colors.oceanWater+",.22)");
  g.addColorStop(1,"rgba("+colors.oceanWater+",0)");
  ctx.fillStyle=g;ctx.fillRect(0,0,w,h);ctx.restore();
}
