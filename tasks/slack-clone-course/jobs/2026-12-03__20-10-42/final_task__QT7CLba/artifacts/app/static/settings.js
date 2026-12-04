(function(){
function q(t){return $(t)}
function modal(id,on){var e=document.getElementById(id);if(e)e.hidden=!on}
async function channelSettings(){
 if(!S.cur)return; modal('channel-settings-modal',true); setText('channel-settings-title','#'+S.cur.name);
 q('channel-topic-input').value=S.cur.topic||''; setError('channel-settings-error','');
 var r=await api('GET','/api/channels/'+S.cur.id+'/members');var ul=q('channel-members-list');ul.textContent='';
 (r.data.members||[]).forEach(function(u){var li=document.createElement('li');li.dataset.testid='channel-member-row';li.textContent=u.display_name+' @'+u.username;ul.append(li)});
 q('unarchive-channel-btn').hidden=!S.cur.is_archived;q('archive-channel-btn').hidden=!!S.cur.is_archived
}
async function saveTopic(e){e.preventDefault();var r=await api('PATCH','/api/channels/'+S.cur.id,{topic:q('channel-topic-input').value});if(r.status===200){updateChannel(r.data.channel);modal('channel-settings-modal',false)}else setError('channel-settings-error',errText(r,'Could not update topic.'))}
async function addMember(e){e.preventDefault();var n=q('channel-add-member-input').value.trim();if(!n)return;var r=await api('POST','/api/channels/'+S.cur.id+'/messages',{body:'/invite @'+n});if(r.status===201){q('channel-add-member-input').value='';channelSettings()}else setError('channel-settings-error',errText(r,'Could not add member.'))}
async function archive(on){var r=await api('POST','/api/channels/'+S.cur.id+'/'+(on?'archive':'unarchive'));if(r.status===200){updateChannel(r.data.channel);channelSettings()}else setError('channel-settings-error',errText(r,'Could not update channel.'))}
async function workspaceSettings(){
 if(!S.ws)return;modal('workspace-settings-modal',true);await membersTab()
}
async function membersTab(){
 q('settings-pane-members').hidden=false;q('settings-pane-invitations').hidden=true;q('settings-pane-general').hidden=true;
 var r=await api('GET','/api/workspaces/'+S.ws.slug+'/members'),ul=q('members-list');ul.textContent='';
 (r.data.members||[]).forEach(function(m){var li=document.createElement('li');li.dataset.testid='member-row';li.textContent=m.display_name+' ';var b=document.createElement('span');b.dataset.testid='role-badge';b.textContent=m.role;li.append(b);if(m.user_id!==S.ws.owner_id){var sel=document.createElement('select');sel.dataset.testid='role-select';['admin','member','guest'].forEach(function(x){var o=document.createElement('option');o.value=x;o.textContent=x;o.selected=x===m.role;sel.append(o)});sel.onchange=async function(){await api('PATCH','/api/workspaces/'+S.ws.slug+'/members/'+m.user_id,{role:sel.value});membersTab()};li.append(sel)}ul.append(li)})
}
async function invitationsTab(){q('settings-pane-members').hidden=true;q('settings-pane-invitations').hidden=false;q('settings-pane-general').hidden=true;var r=await api('GET','/api/workspaces/'+S.ws.slug+'/invitations'),u=q('invitations-list');u.textContent='';(r.data.invitations||[]).forEach(function(x){var li=document.createElement('li');li.dataset.testid='invitation-code';li.textContent=x.code;u.append(li)})}
function generalTab(){q('settings-pane-members').hidden=true;q('settings-pane-invitations').hidden=true;q('settings-pane-general').hidden=false;q('workspace-name-input').value=S.ws.name;q('workspace-join-mode').value=S.ws.join_mode}
async function saveGeneral(e){e.preventDefault();var r=await api('PATCH','/api/workspaces/'+S.ws.slug,{name:q('workspace-name-input').value,join_mode:q('workspace-join-mode').value});if(r.status===200){S.ws=r.data.workspace;setText('workspace-header',S.ws.name);generalTab()}else setError('workspace-settings-error',errText(r,'Could not update workspace.'))}
async function createInvitation(e){e.preventDefault();var r=await api('POST','/api/workspaces/'+S.ws.slug+'/invitations',{max_uses:Number(q('invitation-max-uses').value||1)});if(r.status===201){q('create-invitation-form').hidden=true;invitationsTab()}else setError('workspace-settings-error',errText(r,'Could not create invitation.'))}
document.addEventListener('DOMContentLoaded',function(){
 q('channel-settings-btn').onclick=channelSettings;q('channel-settings-close').onclick=function(){modal('channel-settings-modal',false)};q('channel-topic-form').onsubmit=saveTopic;q('channel-add-member-form').onsubmit=addMember;q('archive-channel-btn').onclick=function(){archive(true)};q('unarchive-channel-btn').onclick=function(){archive(false)};
 q('workspace-settings-btn').onclick=workspaceSettings;q('workspace-settings-close').onclick=function(){modal('workspace-settings-modal',false)};q('settings-tab-members').onclick=membersTab;q('settings-tab-invitations').onclick=invitationsTab;q('settings-tab-general').onclick=generalTab;q('workspace-general-form').onsubmit=saveGeneral;q('create-invitation-btn').onclick=function(){q('create-invitation-form').hidden=false};q('create-invitation-form').onsubmit=createInvitation
});
})();
