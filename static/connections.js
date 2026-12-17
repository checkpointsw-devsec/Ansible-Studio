'use strict';

const serviceConnections=(()=>{
  const sessions=new Map();
  function connect(container,service,initial,redraw) {
    const session=sessions.get(service);
    const box=el('details');box.open=!session;
    box.append(el('summary','',session?service+' · '+session.base:'Connect to '+service));
    const form=el('div','work-form');
    const base=executionUI.input(form,'Service URL',session?.base || initial);
    const token=executionUI.input(form,'Access token','','password');token.autocomplete='off';
    form.append(workbench.action('Connect',()=>{
      const u=new URL(base.value.trim());
      if(u.protocol!=='https:' && !(u.protocol==='http:' && ['localhost','127.0.0.1','[::1]'].includes(u.hostname))) throw Error('Enter an HTTPS service URL.');
      sessions.set(service,{base:base.value.trim().replace(/\/+$/,''),token:token.value});return redraw();
    }));
    if(session) form.append(workbench.action('Disconnect',()=>{sessions.delete(service);return redraw();}));
    box.append(form);container.append(box);
    return session;
  }
  async function call(service,route,operation,values={}){
    const connection=sessions.get(service);
    if(!connection) throw Error('Connect to '+service+' first.');
    return api(route,{...values,operation,connection});
  }
  function link(label,url) {
    const dest=new URL(url);
    if(!['https:','http:'].includes(dest.protocol)) throw Error('Unsupported service link.');
    const node=el('a','work-external',label);node.href=dest.href;node.target='_blank';node.rel='noopener noreferrer';return node;
  }
  return {connect,call,link,get:service=>sessions.get(service)};
})();
