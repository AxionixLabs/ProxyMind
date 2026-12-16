// Own the native dialog and its one pending decision. A delayed close
// notification from a previous decision must never settle a new one.
export function createConfirmation(dialog) {
  const find = id => dialog.querySelector("#"+id);
  let resolveDecision=null;
  function settle(confirmed) {
    if(!resolveDecision)return;
    const resolve=resolveDecision;
    resolveDecision=null;
    if(dialog.open)dialog.close();
    resolve(confirmed);
  }
  function request({title,message,target,confirmLabel="Confirm"}) {
    if(resolveDecision || dialog.open)return Promise.resolve(false);
    find("confirm-dialog-title").textContent=title;
    find("confirm-dialog-message").textContent=message;
    find("confirm-dialog-target").textContent=target;
    find("accept-confirm-dialog").textContent=confirmLabel;
    return new Promise(resolve=>{
      resolveDecision=resolve;
      try{dialog.showModal();}
      catch{settle(false);}
    });
  }
  find("close-confirm-dialog").addEventListener("click",()=>settle(false));
  find("cancel-confirm-dialog").addEventListener("click",()=>settle(false));
  find("accept-confirm-dialog").addEventListener("click",()=>settle(true));
  dialog.addEventListener("cancel",event=>{event.preventDefault();settle(false);});
  dialog.addEventListener("click",event=>{if(event.target===dialog)settle(false);});
  dialog.addEventListener("close",()=>{if(!dialog.open)settle(false);});
  return {request, get pending(){return resolveDecision!==null||dialog.open;}};
}
