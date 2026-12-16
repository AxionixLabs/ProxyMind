export function createToast(stage) {
  let timer,exitTimer,frame;
  function clear(){clearTimeout(timer);clearTimeout(exitTimer);cancelAnimationFrame(frame);stage.replaceChildren();}
  function element(tag,className,text=""){const node=document.createElement(tag);node.className=className;node.textContent=text;return node;}
  window.addEventListener("pagehide",clear);
  return function showToast(title,detail,kind="ok"){
    clear();const toast=element("div",kind==="err"?"toast err":"toast ok");
    toast.append(element("span","toast-led"),element("strong","toast-title",title));
    if(detail)toast.append(element("span","toast-body",detail));stage.append(toast);
    frame=requestAnimationFrame(()=>{toast.classList.add("show");timer=setTimeout(()=>{toast.classList.remove("show");exitTimer=setTimeout(()=>toast.remove(),240);},kind==="err"?4200:2100);});
  };
}
