// Pure availability contract for configuration actions and editors.
// Loading, writes, drafts and editor lifetime are independent concerns.
export function providerOperation(operation){
  return operation==="provider-save"||operation==="provider-delete";
}
export function configurationControls({loaded,operation=null,editing,dirty,validDomain}){
  const busy=operation!==null;
  const writable=loaded&&!busy;
  return {
    save:writable&&dirty&&!editing&&validDomain,
    reload:!busy&&!editing,
    browse:writable&&!editing,
    drafts:writable,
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
