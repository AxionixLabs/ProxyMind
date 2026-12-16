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
    editor:writable&&editing,
    navigation:!providerPending
  };
}
