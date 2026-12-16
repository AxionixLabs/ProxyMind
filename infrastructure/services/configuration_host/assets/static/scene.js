// Purely visual projection. The DOM owns all interactions and configuration facts.
export function createScene(root, nodes) {
  const canvas = document.getElementById("consciousness");
  const ctx = canvas.getContext("2d");
  if(!ctx) return {focus(){}};
  const media = matchMedia("(prefers-reduced-motion: reduce)");
  const anchors = nodes.filter(node => !node.classList.contains("core"));
  const core = nodes.find(node => node.classList.contains("core"));
  const stars = Array.from({length:100},()=>({x:Math.random(),y:Math.random(),size:.35+Math.random()*.95,phase:Math.random()*6.28}));
  const fibers = Array.from({length:36},(_,i)=>({angle:i*2.39996,phase:Math.random()*6.28,length:.5+Math.random()*.5}));
  let width=0,height=0,frame=0,last=0,selected=null,hover=null,px=0,py=0,targetX=0,targetY=0,feedbackTime=-10000;
  const center = node => {const a=node.getBoundingClientRect(),b=root.getBoundingClientRect();return {x:a.left+a.width/2-b.left,y:a.top+a.height/2-b.top};};
  let origin={x:0,y:0},points=[];
  function resize(){
    const r=root.getBoundingClientRect(),d=Math.min(devicePixelRatio||1,1.75);
    width=r.width;height=r.height;canvas.width=Math.round(width*d);canvas.height=Math.round(height*d);
    ctx.setTransform(d,0,0,d,0,0);origin=center(core);points=anchors.map(center);draw(performance.now());
  }
  function glow(x,y,r,color,alpha){
    const g=ctx.createRadialGradient(x,y,0,x,y,r);
    g.addColorStop(0,"rgba("+color+","+alpha+")");g.addColorStop(.22,"rgba("+color+","+alpha*.48+")");g.addColorStop(1,"rgba("+color+",0)");
    ctx.fillStyle=g;ctx.fillRect(x-r,y-r,r*2,r*2);
  }
  function draw(now){
    const t=media.matches?0:now/1000, s=Math.min(1.4,Math.max(.55,width/740));
    px+=(targetX-px)*.065;py+=(targetY-py)*.065;
    const cx=origin.x+px*8,cy=origin.y+py*7;
    ctx.clearRect(0,0,width,height);
    glow(cx,cy,Math.min(width*.42,330),"83,51,126",.23);
    for(const star of stars){
      const a=.12+.17*(.5+.5*Math.sin(t*.45+star.phase));
      ctx.fillStyle="rgba(213,197,239,"+a+")";ctx.beginPath();ctx.arc(star.x*width,star.y*height,star.size,0,Math.PI*2);ctx.fill();
    }
    for(let i=0;i<fibers.length;i++){
      const f=fibers[i],a=f.angle+.11*Math.sin(t*.34+f.phase),l=(24+42*f.length)*s*(1+.09*Math.sin(t*.8+f.phase));
      const x=cx+Math.cos(a)*l,y=cy+Math.sin(a)*l*.8;
      ctx.beginPath();ctx.moveTo(cx+Math.sin(a)*9*s,cy+Math.cos(a)*9*s);
      ctx.bezierCurveTo(cx+Math.cos(a-.7)*l*.52,cy+Math.sin(a-.7)*l*.6,x+Math.sin(a)*16*s,y-Math.cos(a)*13*s,x,y);
      ctx.strokeStyle="rgba(200,178,239,"+(.12+.18*(.5+.5*Math.sin(t+f.phase)))+")";ctx.lineWidth=.7;ctx.stroke();
      if(i%4===0)glow(x,y,8*s,"194,160,237",.27);
    }
    for(let i=0;i<points.length;i++){
      const p=points[i],node=anchors[i],dx=p.x-cx,dy=p.y-cy,lit=selected?.dataset.domain===node.dataset.domain||hover===node;
      const alpha=lit?.65:.24, bend=i%2===0?1:-1;
      for(let j=0;j<5;j++){
        const wave=Math.sin(t*.55+j+i)*9*s;
        ctx.beginPath();ctx.moveTo(cx+Math.sin(j)*13*s,cy+Math.cos(j)*12*s);
        ctx.bezierCurveTo(cx+dx*.3-dy*.16*bend+wave,cy+dy*.34+dx*.12*bend,p.x-dx*.23+dy*.12*bend,p.y-dy*.2-dx*.08*bend,p.x,p.y);
        ctx.strokeStyle="rgba(190,159,231,"+(alpha*(j===0?1:.35))+")";ctx.lineWidth=j===0?.9:.48;ctx.stroke();
      }
      // A pulse follows the same cubic as the main branch.
      const u=media.matches?.62:(t*.16+i*.23)%1,v=1-u;
      const c1={x:cx+dx*.3-dy*.16*bend+Math.sin(t*.55+i)*9*s,y:cy+dy*.34+dx*.12*bend},c2={x:p.x-dx*.23+dy*.12*bend,y:p.y-dy*.2-dx*.08*bend};
      glow(v*v*v*cx+3*v*v*u*c1.x+3*v*u*u*c2.x+u*u*u*p.x,v*v*v*(cy+12*s)+3*v*v*u*c1.y+3*v*u*u*c2.y+u*u*u*p.y,9*s,"214,183,250",lit?.56:.27);
      glow(p.x,p.y,lit?54*s:30*s,"158,111,219",lit?.39:.17);
    }
    const dirty=root.dataset.dirty==="true";
    const elapsed = now-feedbackTime;
    if(!media.matches && elapsed>=0 && elapsed<1100 && root.dataset.feedback==="ok") {
      const u=elapsed/1100;
      ctx.beginPath();ctx.arc(cx,cy,(105-91*u)*s,0,Math.PI*2);ctx.strokeStyle="rgba(224,203,255,"+(.36*Math.sin(Math.PI*u))+")";ctx.lineWidth=1;ctx.stroke();
    }
    glow(cx,cy,(87+6*Math.sin(t*1.4))*s,dirty?"216,170,140":"158,116,220",.39);
    glow(cx,cy,28*s,"224,203,255",.7);glow(cx,cy,8*s,"255,244,255",.95);
  }
  function tick(now){frame=0;if(document.hidden||media.matches)return;if(now-last>32){draw(now);last=now;}frame=requestAnimationFrame(tick);}
  function sync(){if(frame)cancelAnimationFrame(frame);frame=0;draw(performance.now());if(!document.hidden&&!media.matches)frame=requestAnimationFrame(tick);}
  root.addEventListener("pointermove",e=>{const r=root.getBoundingClientRect();targetX=(e.clientX-r.left-width/2)/Math.max(width/2,1);targetY=(e.clientY-r.top-height/2)/Math.max(height/2,1);});
  root.addEventListener("pointerleave",()=>{targetX=0;targetY=0;});
  anchors.forEach(node=>{node.addEventListener("pointerenter",()=>{hover=node;if(media.matches)draw(0);});node.addEventListener("pointerleave",()=>{hover=null;if(media.matches)draw(0);});});
  const observer=new ResizeObserver(resize);observer.observe(root);observer.observe(core);
  const stateObserver=new MutationObserver(records=>{if(records.some(record=>record.attributeName==="data-feedback")) feedbackTime=performance.now();if(media.matches)draw(0);});stateObserver.observe(root,{attributes:true,attributeFilter:["data-dirty","data-feedback","data-agent-state"]});
  document.addEventListener("visibilitychange",sync);media.addEventListener("change",sync);
  window.addEventListener("pagehide",()=>{if(frame)cancelAnimationFrame(frame);frame=0;});
  window.addEventListener("pageshow",sync);
  resize();sync();return {focus(node){selected=node;if(media.matches)draw(0);}};
}
