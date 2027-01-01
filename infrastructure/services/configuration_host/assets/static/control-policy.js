// Pure availability contract for configuration actions and editors.
// Provider writes lock navigation until their result is known.
export function providerOperation(operation){
  return operation==="provider-save"||operation==="provider-delete";
}
export function configurationControls({loaded,operation=null,editing}){
  const busy=operation!==null;
  const writable=loaded&&!busy;
  return {
    reload:!busy&&!editing,
    browse:writable&&!editing,
    editor:writable&&editing
  };
}

// A write may disable its initiating button and move focus to body.
// Restore only when no subsequent action has claimed focus.
export function recoverControlFocus(target,doc=document,retired=null){
  if(!target||!target.isConnected||target.disabled||target.closest("[hidden],[inert]"))return false;
  const active=doc.activeElement;
  const retiring=retired&&(retired.hidden||retired.inert)&&retired.contains(active);
  if(active&&active!==doc.body&&active!==target&&!retiring)return false;
  target.focus({preventScroll:true});
  return true;
}
