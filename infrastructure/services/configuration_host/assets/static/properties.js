// Native fields remain the only source of values and validation. Properties
// are projections; an open editor is a single transient interaction.
export function createProperties(root){
  const entries=new Map(),groups=new Map();
  const model=root.querySelector("#provider-editor-body");
  const layouts=[
    {id:"identity",label:"Identity",fields:["provider-name","provider-id","provider-kind"],summary:["provider-kind"]},
    {id:"inference",label:"Inference",fields:["provider-model","provider-route","provider-effort"],summary:["provider-effort"]},
    {id:"connection",label:"Connection",fields:["provider-base-url","provider-api-key"],summary:["provider-api-key"]},
    {id:"capacity",label:"Capacity",fields:["provider-context-window","provider-compact-limit","provider-image-input","provider-apply-patch"],summary:["capacity-summary"]}
  ];
  let active=null,currentGroup=null;
  const byId=id=>document.getElementById(id);
  function valueOf(field){
    if(field.id==="provider-api-key")return byId("provider-api-key-status").textContent||"Not configured";
    if(field.tagName==="SELECT")return field.selectedOptions[0]?.textContent||"Choose";
    if(field.id==="service-domain")return field.value||"Built-in service";
    return field.value|| (field.type==="number"?"Automatic":"Not set");
  }
  function sync(){
    for(const entry of entries.values()){
      const {field,trigger,value,host}=entry;
      const next=valueOf(field);
      if(value.textContent!==next)value.textContent=next;
      trigger.disabled=field.disabled;
      host.toggleAttribute("data-invalid",field.getAttribute("aria-invalid")==="true");
      if(active===entry&&field.disabled)close();
      if(active===entry&&field.tagName==="SELECT")syncChoices(entry);
    }
    for(const group of groups.values()){
      const id=group.summary[0],field=byId(id);
      const value=id==="capacity-summary"?field.textContent:valueOf(field);
      if(group.value.textContent!==value)group.value.textContent=value;
    }
  }
  function close(focus=false){
    if(!active)return;
    const entry=active;active=null;
    entry.trigger.setAttribute("aria-expanded","false");
    entry.editor.hidden=true;entry.editor.inert=true;
    entry.host.removeAttribute("data-active");
    if(entry.field.id==="service-domain")root.dispatchEvent(new CustomEvent("property-change",{detail:{id:entry.field.id}}));
    if(focus){
      const target=entry.field.id==="service-domain"&&!entry.field.value?byId("service-built-in"):entry.trigger;
      if(!target.disabled&&!target.closest("[hidden],[inert]"))target.focus({preventScroll:true});
    }
  }
  function selectGroup(id,focus=false){
    if(currentGroup===id)return;
    close();currentGroup=id;
    for(const group of groups.values()){
      const on=group.id===id;
      group.button.setAttribute("aria-expanded",String(on));group.panel.hidden=!on;group.panel.inert=!on;
    }
    if(focus&&id)groups.get(id)?.button.focus({preventScroll:true});
  }
  function syncChoices(entry){
    const {field,editor}=entry;
    const options=[...field.options];
    const signature=JSON.stringify(options.map(o=>[o.value,o.textContent,o.disabled]));
    const previousFocus=editor.contains(document.activeElement)?document.activeElement.dataset.value:null;
    const changed=editor.dataset.signature!==signature;
    if(changed){
      editor.dataset.signature=signature;
      editor.replaceChildren(...options.map((option,i)=>{
        const button=document.createElement("button");
        button.type="button";button.className="property-option";
        button.dataset.value=option.value;button.textContent=option.textContent;
        button.setAttribute("role","radio");
        button.addEventListener("click",()=>{
          if(field.disabled||option.disabled)return;
          if(field.selectedIndex!==i){
            field.selectedIndex=i;
            field.dispatchEvent(new Event("input",{bubbles:true}));
            field.dispatchEvent(new Event("change",{bubbles:true}));
          }
          sync();close(true);
        });
        return button;
      }));
    }
    [...editor.children].forEach((button,i)=>{
      button.disabled=options[i].disabled||field.disabled;
      button.setAttribute("aria-checked",String(options[i].selected));
    });
    const available=[...editor.children].filter(button=>!button.disabled);
    const tab=(previousFocus!==null&&available.find(button=>button.dataset.value===previousFocus))||
      available.find(button=>button.getAttribute("aria-checked")==="true")||available[0];
    for(const button of editor.children)button.tabIndex=button===tab?0:-1;
    if(changed&&previousFocus!==null&&active===entry){
      if(tab)tab.focus({preventScroll:true});
      else close(true);
    }
  }
  function open(id,focus=true){
    const entry=entries.get(id);
    if(!entry||entry.field.disabled)return false;
    if(entry.group?model.closest("[hidden],[inert]"):entry.host.closest("[hidden],[inert]"))return false;
    if(entry.group)selectGroup(entry.group);
    if(active!==entry){
      close();active=entry;
      entry.host.setAttribute("data-active","");
      entry.trigger.setAttribute("aria-expanded","true");
      entry.editor.hidden=false;entry.editor.inert=false;
      if(entry.field.tagName==="SELECT")syncChoices(entry);
    }
    if(focus){
      const node=entry.field.tagName==="SELECT"?entry.editor.querySelector('[tabindex="0"]'):entry.field;
      node?.focus({preventScroll:true});
    }
    if(id==="service-domain")root.dispatchEvent(new CustomEvent("property-change",{detail:{id}}));
    return true;
  }
  function add(field,group=null){
    const host=field.closest(".pair-item,.field");
    const label=field.labels?.[0]?.textContent?.trim()||field.id;
    host.classList.add("living-property");host.dataset.propertyId=field.id;
    const trigger=document.createElement("button");trigger.type="button";
    trigger.id=field.id+"-trigger";trigger.className="property-trigger";
    trigger.setAttribute("aria-expanded","false");trigger.setAttribute("aria-controls",field.id+"-editor");
    const title=document.createElement("span");title.className="property-label";title.textContent=label;
    const value=document.createElement("span");value.className="property-value";
    const mark=document.createElement("i");mark.className="property-mark";mark.setAttribute("aria-hidden","true");
    trigger.append(title,value,mark);
    const editor=document.createElement("div");editor.id=field.id+"-editor";editor.className="property-editor";
    editor.hidden=true;editor.inert=true;
    const isChoice=field.tagName==="SELECT";
    host.dataset.propertyKind=isChoice?"choice":"text";
    const original=host.querySelector(".label-row");
    if(original)original.classList.add("property-native-label");
    if(isChoice){
      field.hidden=true;field.tabIndex=-1;field.setAttribute("aria-hidden","true");
      editor.classList.add("property-options");editor.setAttribute("role","radiogroup");editor.setAttribute("aria-label",label);
    }else{
      if(field.id==="provider-api-key")field.setAttribute("aria-describedby","provider-api-key-status");
      editor.append(field.closest(".clearable-input")||field);
    }
    host.append(trigger,editor);
    if(!isChoice){
      const done=document.createElement("button");
      done.type="button";done.className="property-done optical-action";
      done.setAttribute("aria-label","Finish "+label);
      // The original disclosure mark reverses in the same trailing slot.
      done.title="Finish "+label;
      done.addEventListener("click",()=>close(true));
      editor.append(done);
    }
    const entry={field,group,host,trigger,value,editor};entries.set(field.id,entry);
    trigger.addEventListener("click",()=>active===entry?close(true):open(field.id));
    field.addEventListener("input",sync);
    field.addEventListener("change",sync);
    host.addEventListener("keydown",event=>{
      if(active!==entry)return;
      if(event.key==="Escape"&&!event.isComposing){event.preventDefault();event.stopPropagation();close(true);return;}
      if(!isChoice&&event.key==="Enter"&&!event.isComposing){event.preventDefault();close(true);return;}
      if(isChoice&&["ArrowLeft","ArrowRight","ArrowUp","ArrowDown","Home","End"].includes(event.key)){
        event.preventDefault();
        const choices=[...editor.children].filter(node=>!node.disabled);
        if(!choices.length)return;
        const at=choices.indexOf(document.activeElement);
        const index=event.key==="Home"?0:event.key==="End"?choices.length-1:
          (Math.max(0,at)+(["ArrowLeft","ArrowUp"].includes(event.key)?-1:1)+choices.length)%choices.length;
        for(const node of choices)node.tabIndex=node===choices[index]?0:-1;
        choices[index].focus();
      }
    });

    return host;
  }
  const nav=document.createElement("div");nav.className="property-domains";
  const panels=document.createElement("div");panels.className="property-panels";
  const capacitySummary=byId("capacity-summary");
  for(const layout of layouts){
    const button=document.createElement("button");button.type="button";button.className="property-domain";
    button.dataset.propertyGroup=layout.id;button.setAttribute("aria-expanded","false");
    const dot=document.createElement("i");dot.setAttribute("aria-hidden","true");
    const label=document.createElement("span");label.textContent=layout.label;
    const value=document.createElement("small");
    button.append(dot,label,value);
    const panel=document.createElement("div");panel.id="property-group-"+layout.id;
    panel.className="property-grid";panel.hidden=true;panel.inert=true;
    button.setAttribute("aria-controls",panel.id);
    for(const id of layout.fields)panel.append(add(byId(id),layout.id));
    groups.set(layout.id,{...layout,button,panel,value});
    button.addEventListener("click",()=>selectGroup(currentGroup===layout.id?null:layout.id));
    nav.append(button);panels.append(panel);
  }
  capacitySummary.hidden=true;
  model.replaceChildren(nav,panels,capacitySummary);
  add(byId("service-domain"));
  // Do not mutate geometry between pointerdown and click. A control can
  // replace the active property itself; outside clicks retire only the
  // entry that was active when the click started.
  let pressed=null;
  root.addEventListener("pointerdown",event=>{if(event.isPrimary)pressed=event.button===0?active:null;},true);
  root.addEventListener("pointercancel",event=>{if(event.isPrimary)pressed=null;},true);
  window.addEventListener("blur",()=>{pressed=null;});
  root.addEventListener("click",event=>{
    const previous=event.detail>0?pressed:null;pressed=null;
    if(previous&&active===previous&&!previous.host.contains(event.target)&&
      !event.target.closest("#service-custom"))close();
  });
  new MutationObserver(()=>{
    if(active&&active.trigger.closest("[hidden],[inert]"))close();
  }).observe(root,{subtree:true,attributes:true,attributeFilter:["hidden","inert"]});
  function resetModel(isNew=false){
    close();selectGroup(isNew?"identity":null);sync();
  }
  sync();
  return {sync,open,close,resetModel};
}
