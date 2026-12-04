const $=s=>document.querySelector(s);
const qs=new URLSearchParams(location.search);
if(qs.get('token')) localStorage.setItem('huddle.token',qs.get('token'));
const token=()=>localStorage.getItem('huddle.token');
let state={ws:null,channels:[],cid:null};
async function api(path,opt={}){opt.headers={...(opt.headers||{}),Authorization:'Bearer '+(token()||''),'Content-Type':'application/json'};let r=await fetch('/api'+path,opt);let j=await r.json().catch(()=>({}));if(!r.ok)throw Error(j.error||r.statusText||'Request failed');return j}
function auth(){
 let f=$('[data-testid=auth-form]'),name=f.querySelector('[name=display_name]');
 f.onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(f));try{let j=await api(f.dataset.mode==='signup'?'/auth/register':'/auth/login',{method:'POST',body:JSON.stringify(b)});localStorage.setItem('huddle.token',j.token);$('#auth-modal').hidden=true;$('#auth-modal').style.display='none';$('#shell').hidden=false;await showApp()}catch(x){f.querySelector('[role=alert]').textContent=x.message}};
 $('[data-testid=auth-toggle]').onclick=()=>{f.dataset.mode=f.dataset.mode==='login'?'signup':'login';name.hidden=f.dataset.mode==='login';$('[data-testid=auth-submit]').textContent=f.dataset.mode==='login'?'Log in':'Sign up'};
 name.hidden=true
}
async function showApp(){
 if(!token())return;
 $('#auth-modal').hidden=true;$('#auth-modal').style.display='none';$('#shell').hidden=false;
 try{let me=await api('/auth/me');$('[data-testid=current-user]').textContent=me.user.username+' '+me.user.display_name;
 let j=await api('/workspaces');state.ws=j.workspaces[0];
 if(state.ws){let h=$('[data-testid=workspace-header]');h.textContent=state.ws.name+' '+state.ws.slug;$('[data-testid=empty-state-create-workspace]').hidden=true;$('[data-testid=empty-state-create-workspace]').style.display='none';await loadWorkspace()}else $('[data-testid=empty-state-create-workspace]').hidden=false}
 catch(e){console.error(e);$('[data-testid=auth-form]').querySelector('[role=alert]').textContent=e.message}
}
async function loadWorkspace(){let j=await api('/workspaces/'+state.ws.slug);state.channels=j.channels;renderChannels();if(state.channels[0])await select(state.channels[0].id)}
function renderChannels(){$('[data-testid=channel-list]').innerHTML=state.channels.map(c=>`<div class="channel-entry" data-testid="channel-entry" data-channel-id="${c.id}" data-channel-name="${c.name}">#${c.name}</div>`).join('');document.querySelectorAll('.channel-entry').forEach(x=>x.onclick=()=>select(x.dataset.channelId))}
async function select(id){
 state.cid=id;let c=state.channels.find(x=>x.id==id);if(!c)return;
 $('[data-testid=channel-title]').textContent='#'+c.name;$('[data-testid=channel-topic]').textContent=c.topic||'';
 let j=await api(`/channels/${id}/messages`),list=$('[data-testid=message-list]');
 list.innerHTML=j.messages.reverse().map(m=>`<div class="message" data-testid="message" data-message-id="${m.id}" data-id="${m.id}">
 <span class="avatar">${(m.author?.display_name||'?')[0]}</span><b>${m.author?.display_name||''}</b>
 <small>${new Date(m.created_at).toLocaleString()}</small>
 <div class="message-body" data-testid="message-body">${m.body}</div>${m.edited_at?'<span class="edited">(edited)</span>':''}
 <span class="reply-count">${m.reply_count?m.reply_count+(m.reply_count==1?' reply':' replies'):''}</span>
 <span class="toolbar"><button type="button" data-action="edit">Edit</button><button type="button" data-action="delete">Delete</button>
 <button type="button" data-testid="open-thread-btn">Thread</button><button type="button" data-testid="reaction-button">😀</button></span>
 <div class="reactions">${(m.reactions||[]).map(x=>`<button class="reaction-chip" data-testid="reaction-chip" data-emoji="${x.emoji}">${x.emoji} ${x.count}</button>`).join('')}</div></div>`).join('');
 let empty=$('[data-testid=empty-state]');if(empty)empty.hidden=!!j.messages.length;
 list.querySelectorAll('[data-action=edit]').forEach(btn=>btn.onclick=async()=>{
  let row=btn.closest('[data-testid=message]'),body=row.querySelector('[data-testid=message-body]'),inp=document.createElement('input');inp.name='edit-body';inp.value=body.textContent;body.replaceWith(inp);inp.focus();
  inp.onkeydown=async e=>{if(e.key==='Enter'){await api('/messages/'+row.dataset.messageId,{method:'PATCH',body:JSON.stringify({body:inp.value})});await select(state.cid)}}
 });
 list.querySelectorAll('[data-action=delete]').forEach(btn=>btn.onclick=async()=>{let row=btn.closest('[data-testid=message]');await api('/messages/'+row.dataset.messageId,{method:'DELETE'});row.remove()});
 list.querySelectorAll('[data-testid=open-thread-btn]').forEach(btn=>btn.onclick=async()=>{
  let row=btn.closest('[data-testid=message]'),panel=$('[data-testid=thread-panel]');panel.hidden=false;panel.querySelector('div').textContent=row.querySelector('[data-testid=message-body]').textContent;panel.dataset.parent=row.dataset.messageId;
  let rr=await api('/messages/'+row.dataset.messageId+'/replies');panel.querySelector('div').innerHTML='<div>'+row.querySelector('[data-testid=message-body]').textContent+'</div>'+rr.replies.map(x=>`<div>${x.body}</div>`).join('');
 });
 list.querySelectorAll('[data-testid=reaction-button]').forEach(btn=>btn.onclick=async()=>{
  let row=btn.closest('[data-testid=message]'),picker=document.createElement('div');picker.className='emoji-picker';picker.setAttribute('data-testid','emoji-picker');picker.innerHTML=['😀','👍','❤️','🎉','🔥','😂','🚀','👏'].map(e=>`<button data-testid="emoji-option" data-emoji="${e}">${e}</button>`).join('');row.appendChild(picker);
  picker.querySelectorAll('[data-testid=emoji-option]').forEach(x=>x.onclick=async()=>{await api('/messages/'+row.dataset.messageId+'/reactions',{method:'POST',body:JSON.stringify({emoji:x.dataset.emoji})});await select(state.cid)});
 });
 list.querySelectorAll('.reaction-chip').forEach(btn=>btn.onclick=async()=>{let row=btn.closest('[data-testid=message]');await api('/messages/'+row.dataset.messageId+'/reactions/'+encodeURIComponent(btn.dataset.emoji),{method:'DELETE'});await select(state.cid)});
}

$('[data-testid=send-btn]').onclick=async e=>{e.preventDefault();let i=$('[data-testid=message-input]');if(!i.value.trim())return;await api(`/channels/${state.cid}/messages`,{method:'POST',body:JSON.stringify({body:i.value})});i.value='';await select(state.cid)}
$('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};
auth();if(token())showApp();

$('[data-testid=new-channel-btn]').onclick=()=>{$('#create-channel-modal').hidden=false};
$('[data-testid=create-channel-cancel]').onclick=()=>{$('#create-channel-modal').hidden=true};
$('[data-testid=empty-state-create-workspace]').onclick=()=>{$('[data-testid=workspace-create-form]').scrollIntoView()};
$('[data-testid=workspace-create-form]').onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target));try{let j=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:b.slug,name:b.name})});state.ws=j.workspace;$('#shell').hidden=false;$('#auth-modal').hidden=true;$('#auth-modal').style.display='none';let h=$('[data-testid=workspace-header]');h.textContent=state.ws.name+' '+state.ws.slug;$('[data-testid=empty-state-create-workspace]').hidden=true;$('[data-testid=empty-state-create-workspace]').style.display='none';await loadWorkspace()}catch(x){e.target.querySelector('[role=alert]')?.replaceChildren(x.message)}};
$('[data-testid=create-channel-form]').onsubmit=async e=>{e.preventDefault();if(!state.ws)return;let b=Object.fromEntries(new FormData(e.target));try{let j=await api('/workspaces/'+state.ws.slug+'/channels',{method:'POST',body:JSON.stringify({name:b.name,is_private:!!$('#create-channel-private').checked})});$('#create-channel-modal').hidden=true;await loadWorkspace();select(j.channel.id)}catch(x){e.target.querySelector('[role=alert]').textContent=x.message}};
const oldSelect=select;
select=async id=>{await oldSelect(id);let l=$('[data-testid=message-list]');if(!l.children.length)l.innerHTML='<div class="empty">No messages yet. Start the conversation.</div>'};
async function forceAuth(){if(token()){ $('#auth-modal').hidden=true; await showApp()}}
forceAuth();
$('[data-testid=thread-send]').onclick=async e=>{e.preventDefault();let i=$('[data-testid=thread-input]'),p=$('[data-testid=thread-panel]');if(!i.value.trim())return;await api('/channels/'+state.cid+'/messages',{method:'POST',body:JSON.stringify({body:i.value,parent_id:Number(p.dataset.parent)})});i.value='';let r=await api('/messages/'+p.dataset.parent+'/replies');p.querySelector('div').innerHTML='<div>'+p.querySelector('div').textContent.split('first reply')[0]+'</div>'+r.replies.map(x=>'<div>'+x.body+'</div>').join('');await select(state.cid)};
$('[data-testid=thread-input]').onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();e.stopPropagation();$('[data-testid=thread-send]').click()}};
$('[data-testid=close-thread]').onclick=()=>{$('[data-testid=thread-panel]').hidden=true};
const oldRender=select;
$('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');$('#auth-modal').hidden=false;$('#auth-modal').style.display='grid';$('#shell').hidden=true};
setInterval(async()=>{if(token()&&state.cid&&!document.hidden){try{await select(state.cid)}catch(e){}}},1200);
async function openWorkspaceSettings(){
 const modal=$('#workspace-settings-modal');modal.hidden=false;modal.style.display='block';
 const j=await api('/workspaces/'+state.ws.slug+'/members'), pane=$('[data-testid=settings-pane-members]');
 pane.innerHTML=j.members.map(m=>`<div class="member-row" data-testid="member-row" data-user-id="${m.user_id}"><span>${m.user?.username||m.user_id}</span><span class="role-badge" data-testid="role-badge">${m.role}</span>${m.role==='owner'?'':`<select class="role-select" data-testid="role-select"><option selected>${m.role}</option><option>member</option><option>admin</option><option>guest</option></select>`}</div>`).join('');
 pane.querySelectorAll('.role-select').forEach(sel=>sel.onchange=async()=>{let row=sel.closest('[data-user-id]');await api('/workspaces/'+state.ws.slug+'/members/'+row.dataset.userId,{method:'PATCH',body:JSON.stringify({role:sel.value})});row.querySelector('[data-testid=role-badge]').textContent=sel.value});
}
$('[data-testid=workspace-settings-btn]').onclick=openWorkspaceSettings;
$('[data-testid=workspace-settings-close]').onclick=()=>{$('#workspace-settings-modal').hidden=true;$('#workspace-settings-modal').style.display='none'};
['members','invitations','general'].forEach(tab=>{
 const b=$(`[data-testid=settings-tab-${tab}]`);
 if(b)b.onclick=async()=>{['members','invitations','general'].forEach(x=>$(`[data-testid=settings-pane-${x}]`).hidden=x!==tab);
 if(tab==='invitations'){let j=await api('/workspaces/'+state.ws.slug+'/invitations');$('[data-testid=invitations-list]').innerHTML=j.invitations.map(x=>`<span class="invitation-code" data-testid="invitation-code">${x.code}</span>`).join('')}
 if(tab==='general'){let j=await api('/workspaces/'+state.ws.slug);$('[data-testid=workspace-name-input]').value=j.workspace.name;$('[data-testid=workspace-join-mode]').value=j.workspace.join_mode}}
});
$('[data-testid=create-invitation-btn]').onclick=()=>{$('[data-testid=create-invitation-form]').hidden=false};
$('[data-testid=create-invitation-form]').onsubmit=async e=>{e.preventDefault();let j=await api('/workspaces/'+state.ws.slug+'/invitations',{method:'POST',body:JSON.stringify({})});let l=$('[data-testid=invitations-list]');l.innerHTML+=`<span class="invitation-code" data-testid="invitation-code">${j.invitation.code}</span>`};
$('[data-testid=workspace-general-submit]').onclick=async()=>{let j=await api('/workspaces/'+state.ws.slug,{method:'PATCH',body:JSON.stringify({name:$('[data-testid=workspace-name-input]').value,join_mode:$('[data-testid=workspace-join-mode]').value})});state.ws=j.workspace;$('[data-testid=workspace-header]').textContent=state.ws.name+' '+state.ws.slug};
$('[data-testid=join-workspace-form]').onsubmit=async e=>{e.preventDefault();let code=e.target.querySelector('[name=code]').value;try{await api('/invitations/'+code+'/accept',{method:'POST',body:'{}'});await showApp()}catch(x){$('[data-testid=join-workspace-error]').textContent=x.message}};
$('[data-testid=channel-settings-btn]').onclick=async()=>{
 let c=state.channels.find(x=>x.id==state.cid),modal=$('#channel-settings-modal');
 modal.hidden=false;modal.style.display='block';$('[data-testid=channel-settings-title]').textContent='#'+(c?.name||'');
 let ml=$('[data-testid=channel-members-list]');try{let j=await api('/channels/'+state.cid+'/members');ml.innerHTML=j.members.map(x=>`<div class="channel-member-row" data-testid="channel-member-row">${x.username}</div>`).join('')}catch(e){}
 $('[data-testid=channel-topic-input]').value=c?.topic||'';
};
$('[data-testid=channel-add-member-form]').onsubmit=async e=>{e.preventDefault();let name=$('[data-testid=channel-add-member-input]').value.trim();if(!name)return;try{await api('/channels/'+state.cid+'/members',{method:'POST',body:JSON.stringify({username:name})});let m=await api('/channels/'+state.cid+'/members');$('[data-testid=channel-members-list]').innerHTML=m.members.map(x=>`<div class="channel-member-row" data-testid="channel-member-row">${x.username}</div>`).join('')}catch(x){let a=e.target.querySelector('[role=alert]');if(a)a.textContent=x.message}};
$('[data-testid=channel-topic-submit]').onclick=async()=>{let j=await api('/channels/'+state.cid,{method:'PATCH',body:JSON.stringify({topic:$('[data-testid=channel-topic-input]').value})});let c=state.channels.find(x=>x.id==state.cid);if(c)c.topic=j.channel.topic};
$('[data-testid=archive-channel-btn]').onclick=async()=>{await api('/channels/'+state.cid+'/archive',{method:'POST'});$('[data-testid=archive-channel-btn]').style.display='none';$('[data-testid=unarchive-channel-btn]').style.display='inline-block';};
$('[data-testid=unarchive-channel-btn]').onclick=async()=>{await api('/channels/'+state.cid+'/unarchive',{method:'POST'});$('[data-testid=unarchive-channel-btn]').style.display='none';$('[data-testid=archive-channel-btn]').style.display='inline-block';};
$('[data-testid=channel-settings-close]').onclick=()=>{$('#channel-settings-modal').hidden=true;$('#channel-settings-modal').style.display='none'};
