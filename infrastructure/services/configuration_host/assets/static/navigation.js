// State is a single destination: sleep, awake, or one known domain.
export function createNavigation(domains, {canLeave=()=>true, onChange=()=>{}, blocked=()=>false}={}) {
  const known = new Set(domains);
  let state = "sleep", pending = false;
  const domainOf = value => known.has(value) ? value : null;
  function snapshot() {
    const domain = domainOf(state);
    return {state,domain,phase:domain?"focused":state,awake:state!=="sleep"};
  }
  async function go(next) {
    if(pending || blocked() || next===state || (!known.has(next)&&next!=="awake"&&next!=="sleep"))return false;
    pending=true;
    try{
      const previous=snapshot();
      if(previous.domain && !await canLeave(previous.domain,next))return false;
      state=next;
      onChange(snapshot(),previous);
      return true;
    }finally{pending=false;}
  }
  return {
    snapshot, go,
    toggle:()=>go(state==="sleep"?"awake":"sleep"),
    select:domain=>known.has(domain)&&state!=="sleep"?go(state===domain?"awake":domain):Promise.resolve(false),
    fold:()=>go("sleep"),
    back:()=>go(domainOf(state)?"awake":"sleep")
  };
}
