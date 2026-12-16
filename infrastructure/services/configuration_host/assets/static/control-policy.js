// Pure availability contract for configuration actions and editors.
// Loading, writes, drafts and editor lifetime are independent concerns.
export function configurationControls({loaded,pending,editing,providerPending,dirty,validDomain}){
  const busy=pending||providerPending;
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
export function recoverControlFocus(target,doc=document){
  if(!target||!target.isConnected||target.disabled||target.closest("[hidden],[inert]"))return false;
  const active=doc.activeElement;
  if(active&&active!==doc.body&&active!==target)return false;
  target.focus({preventScroll:true});
  return true;
}
