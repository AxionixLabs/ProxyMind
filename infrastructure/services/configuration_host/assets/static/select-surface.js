// One native value owner per field; the optical select supplies presentation.
export function createSelectSurface(root){
  const entries=new Map();
  let active=null,index=-1,typed="",typedAt=0;
  function close(){
    if(!active)return;
    const {trigger,popup}=active;
    active=null;index=-1;typed="";
    if(popup.matches(":popover-open"))popup.hidePopover();
    trigger.setAttribute("aria-expanded","false");
    trigger.removeAttribute("aria-activedescendant");
  }
  function syncEntry(entry){
    const {select,trigger,label}=entry;
    const text=select.selectedOptions[0]?.textContent||"—";
    if(label.textContent!==text)label.textContent=text;
    if(trigger.disabled!==select.disabled)trigger.disabled=select.disabled;
    if(active===entry&&(trigger.disabled||trigger.closest("[hidden],[inert]")))close();
  }
  function sync(){for(const entry of entries.values())syncEntry(entry);}
  const unavailable=option=>option.disabled||Boolean(option.parentElement?.tagName==="OPTGROUP"&&option.parentElement.disabled);
  function highlight(i){
    if(!active)return;
    const options=[...active.popup.children];
    if(i<0||i>=options.length)return;
    index=i;
    options.forEach((node,j)=>node.toggleAttribute("data-highlight",j===index));
    const option=options[index];
    active.trigger.setAttribute("aria-activedescendant",option.id);
    const box=option.getBoundingClientRect(),area=active.popup.getBoundingClientRect();
    if(box.top<area.top+4)active.popup.scrollTop-=area.top+4-box.top;
    else if(box.bottom>area.bottom-4)active.popup.scrollTop+=box.bottom-area.bottom+4;
  }
  function edge(direction){
    if(!active)return;
    const options=[...active.select.options];
    for(let i=direction>0?0:options.length-1;i>=0&&i<options.length;i+=direction){
      if(!unavailable(options[i])){highlight(i);return;}
    }
  }
  function move(direction){
    if(!active)return;
    const options=[...active.select.options];
    for(let i=index+direction;i>=0&&i<options.length;i+=direction){
      if(!unavailable(options[i])){highlight(i);return;}
    }
  }
  function choose(i){
    if(!active)return;
    const {select,trigger}=active,option=select.options[i];
    if(!option||unavailable(option)||select.disabled)return;
    const changed=select.selectedIndex!==i;
    select.selectedIndex=i;close();
    if(changed){
      select.dispatchEvent(new Event("input",{bubbles:true}));
      select.dispatchEvent(new Event("change",{bubbles:true}));
    }
    sync();if(!trigger.disabled)trigger.focus({preventScroll:true});
  }
  function open(entry){
    if(entry.trigger.disabled||entry.trigger.closest("[hidden],[inert]"))return;
    close();
    const {select,trigger,popup}=entry;
    if(!select.options.length)return;
    popup.replaceChildren(...Array.from(select.options,(option,i)=>{
      const node=document.createElement("div");
      node.id=select.id+"-choice-"+i;node.className="select-choice";
      node.setAttribute("role","option");node.dataset.value=option.value;
      node.setAttribute("aria-selected",String(option.selected));
      node.setAttribute("aria-disabled",String(unavailable(option)));
      node.textContent=option.textContent;return node;
    }));
    const rect=trigger.getBoundingClientRect(),w=document.documentElement.clientWidth,h=document.documentElement.clientHeight;
    const width=Math.min(w-16,Math.max(rect.width,150));
    const below=h-rect.bottom-8,above=rect.top-8;
    const up=below<Math.min(220,popup.children.length*40+12)&&above>below;
    popup.style.width=width+"px";
    popup.style.left=Math.max(8,Math.min(rect.left,w-width-8))+"px";
    popup.style.maxHeight=Math.max(40,Math.min(280,up?above:below)-6)+"px";
    popup.style.top=up?"auto":rect.bottom+5+"px";
    popup.style.bottom=up?h-rect.top+5+"px":"auto";
    popup.dataset.direction=up?"up":"down";
    active=entry;trigger.setAttribute("aria-expanded","true");
    popup.showPopover();
    if(select.selectedIndex>=0&&!unavailable(select.options[select.selectedIndex]))highlight(select.selectedIndex);
    else edge(1);
  }
  for(const select of root.querySelectorAll("select:not([data-property-native])")){
    const shell=document.createElement("div");shell.className="select-shell";shell.dataset.selectId=select.id;
    const name=select.getAttribute("aria-label")||select.labels?.[0]?.textContent?.trim()||select.id;
    select.before(shell);shell.append(select);
    const trigger=document.createElement("button");
    trigger.type="button";trigger.className="select-trigger";trigger.id=select.id+"-trigger";
    trigger.setAttribute("role","combobox");trigger.setAttribute("aria-haspopup","listbox");
    trigger.setAttribute("aria-expanded","false");trigger.setAttribute("aria-label",name);
    const label=document.createElement("span");label.className="select-value";
    const arrow=document.createElement("i");arrow.className="select-chevron";arrow.setAttribute("aria-hidden","true");
    trigger.append(label,arrow);
    const popup=document.createElement("div");popup.className="select-popup";popup.id=select.id+"-options";
    popup.setAttribute("popover","manual");popup.setAttribute("role","listbox");popup.setAttribute("aria-label",name);
    trigger.setAttribute("aria-controls",popup.id);shell.append(trigger,popup);
    select.hidden=true;select.tabIndex=-1;select.setAttribute("aria-hidden","true");
    const entry={select,trigger,label,popup,shell};entries.set(select,entry);
    for(const item of select.labels||[])item.addEventListener("click",event=>{event.preventDefault();if(!trigger.disabled)trigger.focus();});
    trigger.addEventListener("click",()=>active===entry?close():open(entry));
    popup.addEventListener("mousedown",event=>event.preventDefault());
    popup.addEventListener("click",event=>{
      const option=event.target.closest(".select-choice");if(active===entry&&option)choose([...popup.children].indexOf(option));
    });
    trigger.addEventListener("keydown",event=>{
      const key=event.key,opened=active===entry;
      if(key==="Tab"){if(opened)close();return;}
      if(key==="Escape"&&opened){event.preventDefault();event.stopPropagation();close();return;}
      if(["ArrowDown","ArrowUp","Home","End","Enter"," "].includes(key)){
        event.preventDefault();
        if(!opened){open(entry);if(key==="Home")edge(1);if(key==="End")edge(-1);}
        else if(key==="ArrowDown")move(1);
        else if(key==="ArrowUp")move(-1);
        else if(key==="Home")edge(1);
        else if(key==="End")edge(-1);
        else choose(index);
        return;
      }
      if(key.length===1&&!event.ctrlKey&&!event.metaKey&&!event.altKey){
        event.preventDefault();if(!opened)open(entry);
        if(active!==entry)return;
        const now=performance.now();typed=now-typedAt<650?typed+key.toLocaleLowerCase():key.toLocaleLowerCase();typedAt=now;
        const i=Array.from(select.options).findIndex(option=>!unavailable(option)&&option.textContent.toLocaleLowerCase().startsWith(typed));
        if(i>=0)highlight(i);
      }
    });
    select.addEventListener("change",()=>syncEntry(entry));
  }
  document.addEventListener("pointerdown",event=>{if(active&&!active.shell.contains(event.target))close();},true);
  document.addEventListener("focusin",event=>{if(active&&!active.shell.contains(event.target))close();});
  document.addEventListener("scroll",event=>{if(active&&!active.popup.contains(event.target))close();},true);
  window.addEventListener("resize",close);
  new MutationObserver(records=>{
    if(active&&(active.trigger.closest("[hidden],[inert]")||records.some(record=>record.target===active.select&&record.type==="childList")))close();
    sync();
  }).observe(root,{subtree:true,childList:true,attributes:true,attributeFilter:["hidden","inert","disabled"]});
  window.addEventListener("pagehide",close);
  sync();return {sync,close};
}
