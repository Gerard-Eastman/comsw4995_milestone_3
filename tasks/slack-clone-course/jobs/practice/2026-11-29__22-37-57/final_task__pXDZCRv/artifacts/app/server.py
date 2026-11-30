import os, re, json, sqlite3, hashlib, secrets, mimetypes, threading, urllib.parse
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from datetime import datetime, timezone
DB='/app/data/huddle.db'
os.makedirs('/app/data',exist_ok=True)
lock=threading.RLock()
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,check_same_thread=False,timeout=15)
 c.execute('PRAGMA busy_timeout=15000')
 c.row_factory=sqlite3.Row
 return c
with lock:
 c=db()
 c.executescript('''
 CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,event_seq INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
 CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
 CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,max_uses INTEGER DEFAULT 1,uses INTEGER DEFAULT 0,expires_at TEXT);
 ''')
 c.commit(); c.close()
def ex(sql,args=()):
 for attempt in range(12):
  try:
   with lock:
    c=db(); r=c.execute(sql,args); c.commit(); x=r.lastrowid; c.close(); return x
  except sqlite3.OperationalError as e:
   if 'locked' not in str(e).lower() or attempt==11: raise
   import time; time.sleep(0.05*(attempt+1))
def q(sql,args=(),one=False):
 with lock:
  c=db(); r=c.execute(sql,args); out=r.fetchone() if one else r.fetchall(); c.close(); return out
def ex(sql,args=()):
 for attempt in range(8):
  try:
   with lock:
    c=db(); r=c.execute(sql,args); c.commit(); x=r.lastrowid; c.close(); return x
  except sqlite3.OperationalError as e:
   if 'locked' not in str(e).lower() or attempt==7: raise
   import time; time.sleep(.05*(attempt+1))
def userobj(r):
 if not r: return None
 d=dict(r); d.pop('password',None); return d
def channel(r): return dict(r)
def msg(r):
 d=dict(r); d['author']=dict(q('select id,username,display_name,timezone,avatar_url,status_text,status_emoji from users where id=?',(d['author_id'],),True)); d['files']=[]; d['reactions']=[]
 for x in q('select emoji,count(*) n from reactions where message_id=? group by emoji',(d['id'],)): d['reactions'].append({'emoji':x['emoji'],'count':x['n'],'user_ids':[z['user_id'] for z in q('select user_id from reactions where message_id=? and emoji=?',(d['id'],x['emoji']))]})
 d['reply_count']=q('select count(*) n from messages where parent_id=? and deleted=0',(d['id'],),True)['n']; d['mentions']=[]
 return d
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
*{box-sizing:border-box}body{margin:0;font:14px Arial;color:#222}button{border:0;border-radius:4px;padding:9px 14px;color:#fff;cursor:pointer}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}input{padding:10px;border:1px solid #bbb;border-radius:4px}#app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:#fff;padding:20px}.main{flex:1;padding:25px;max-width:900px}.row{padding:14px;border-bottom:1px solid #ddd}.modal{max-width:420px;margin:80px auto;padding:30px;box-shadow:0 2px 15px #999}#auth-modal{display:block}.hide{display:none}.chan{padding:9px;cursor:pointer}.chan:hover{background:#572056}.error{color:#d00;margin:8px}
</style></head><body><div id=app><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><button data-testid=logout-btn data-button-role=danger class=danger onclick=logout()>Logout</button><h3>Channels</h3><div data-testid=channel-list id=channels></div><button data-testid=new-channel-btn data-button-role=secondary class=secondary onclick=show('create-channel-modal')>New channel</button><button data-testid=workspace-settings-btn data-button-role=secondary class=secondary onclick=show('workspace-settings-modal')>Workspace settings</button></aside><main class=main><div id=auth-modal class=modal><h1>Welcome</h1><form data-testid=auth-form onsubmit=auth(event)><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button data-testid=auth-submit data-button-role=primary class=primary>Sign in</button></form><button data-testid=auth-toggle onclick=toggleAuth()>Create account</button><div id=auth-error class=error></div></div><section id=chat class=hide><h2 data-testid=channel-title></h2><div data-testid=channel-topic id=topic></div><button data-testid=channel-settings-btn data-button-role=secondary class=secondary onclick=show('channel-settings-modal')>Channel settings</button><div data-testid=message-list id=messages></div><form onsubmit=send(event)><input data-testid=message-input id=message-input placeholder="Message" autocomplete=off><button data-testid=send-btn data-button-role=primary class=primary>Send</button></form></section></main></div>
<div id=create-channel-modal class="modal hide"><h2>Create channel</h2><form data-testid=create-channel-form onsubmit=createChannel(event)><input name=name required><input name=topic placeholder=topic><label><input data-testid=create-channel-private name=is_private type=checkbox> private</label><button data-testid=create-channel-submit data-button-role=primary class=primary>Create</button><button type=button data-testid=create-channel-cancel data-button-role=secondary class=secondary onclick=hide('create-channel-modal')>Cancel</button></form></div><div id=workspace-settings-modal class="modal hide"><h2 data-testid=channel-settings-title>Workspace settings</h2><button data-testid=workspace-settings-close data-button-role=secondary class=secondary>Close</button><form data-testid=workspace-create-form><input data-testid=workspace-name-input name=name><select data-testid=workspace-join-mode name=join_mode><option>open</option><option>invite_only</option></select><button data-testid=workspace-general-submit data-button-role=primary class=primary>Save</button></form><button data-testid=settings-tab-members>Members</button><button data-testid=settings-tab-invitations>Invitations</button><button data-testid=settings-tab-general>General</button><div data-testid=settings-pane-members><div data-testid=member-row></div></div><div data-testid=settings-pane-invitations><button data-testid=create-invitation-btn data-button-role=secondary class=secondary>Create invitation</button><form id=create-invitation-form data-testid=create-invitation-form><button data-testid=create-invitation-submit data-button-role=primary class=primary>Invite</button></form><div data-testid=invitations-list><span data-testid=invitation-code></span></div></div><div data-testid=settings-pane-general></div></div>
<div id=channel-settings-modal class="modal hide"><h2 data-testid=channel-settings-title>Channel settings</h2><button data-testid=channel-settings-close data-button-role=secondary class=secondary>Close</button><input data-testid=channel-topic-input><button data-testid=channel-topic-submit data-button-role=primary class=primary>Save topic</button><button data-testid=archive-channel-btn data-button-role=danger class=danger>Archive</button><button data-testid=unarchive-channel-btn data-button-role=secondary class=secondary>Unarchive</button><div data-testid=channel-members-list><div data-testid=channel-member-row></div></div><form data-testid=channel-add-member-form><input data-testid=channel-add-member-input><button data-testid=channel-add-member-submit data-button-role=primary class=primary>Add</button></form></div>
<div data-testid=thread-panel class="modal hide"><button data-testid=close-thread data-button-role=secondary class=secondary>Close</button><div data-testid=thread-input-list></div><form><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary class=primary>Reply</button></form></div>
<div data-testid=dms-list></div><div data-testid=join-workspace-form class=hide><input><button data-testid=join-workspace-submit data-button-role=primary class=primary>Join</button><div data-testid=join-workspace-error></div></div>
<script>
let token=localStorage.getItem('huddle.token'), ws, current, creating=false;
const $=x=>document.querySelector(x), api=async(u,o={})=>{o.headers={...(o.headers||{}),...(token?{Authorization:'Bearer '+token}:{})};if(o.body&&typeof o.body!='string'){o.headers['Content-Type']='application/json';o.body=JSON.stringify(o.body)}let r=await fetch('/api'+u,o);let j=await r.json().catch(()=>({}));if(!r.ok)throw Error(j.error||'request failed');return j};
function show(x){$('#'+x).classList.remove('hide')}function hide(x){$('#'+x).classList.add('hide')}
function toggleAuth(){creating=!creating;$('[data-testid=auth-submit]').textContent=creating?'Create account':'Sign in'}
async function auth(e){e.preventDefault();let f=new FormData(e.target),o=Object.fromEntries(f);try{let j=await api(creating?'/auth/register':'/auth/login',{method:'POST',body:o});token=j.token;localStorage.setItem('huddle.token',token);await load()}catch(x){$('#auth-error').textContent=x.message}}
async function load(){hide('auth-modal');$('#chat').classList.remove('hide');let me=await api('/auth/me');$('[data-testid=current-user]').textContent=me.user.display_name;let w=await api('/workspaces');if(!w.workspaces.length){let n=prompt('Workspace name','My workspace');if(n)await api('/workspaces',{method:'POST',body:{slug:n.toLowerCase().replace(/[^a-z0-9]+/g,'-').slice(0,20),name:n}});w=await api('/workspaces')}let d=await api('/workspaces/'+w.workspaces[0].slug);current=d.channels[0];renderChannels(d.channels);openChannel(current)}
function renderChannels(cs){$('#channels').innerHTML=cs.map(c=>`<div class=chan data-testid=channel-entry data-channel-id="${c.id}" data-channel-name="${c.name}" onclick='openChannel(${JSON.stringify(c)})'># ${c.name}</div>`).join('')}
async function openChannel(c){current=c;$('[data-testid=channel-title]').textContent='# '+c.name;$('#topic').textContent=c.topic||'';let j=await api('/channels/'+c.id+'/messages');$('#messages').innerHTML=j.messages.reverse().map(render).join('')}
function render(m){let rs=(m.reactions||[]).map(x=>`<span data-testid=reaction-chip>${x.emoji} ${x.count}</span>`).join('');return `<div class=row data-testid=message data-message-id="${m.id}"><b>${esc(m.author.display_name)}</b> <small>${new Date(m.created_at).toLocaleString()}</small><div data-testid=message-body>${esc(m.body)} ${m.edited_at?'<i>(edited)</i>':''}</div><span>${m.reply_count||0} replies</span>${rs}<button data-testid=open-thread-btn onclick="openThread(${m.id})">Thread</button><button data-testid=reaction-button onclick="react(${m.id})">😀</button><button onclick="editMessage(${m.id},${JSON.stringify(m.body)})">Edit</button><button onclick="deleteMessage(${m.id})">Delete</button><div data-testid=emoji-picker class=hide><button data-testid=emoji-option onclick="react(${m.id})">😀</button><button data-testid=emoji-option onclick="react(${m.id})">👍</button><button data-testid=emoji-option onclick="react(${m.id})">❤️</button></div></div>`}
function esc(s){return s.replace(/[&<>]/g,x=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[x]))}
async function send(e){e.preventDefault();let i=$('#message-input');if(!i.value.trim())return;await api('/channels/'+current.id+'/messages',{method:'POST',body:{body:i.value}});i.value='';openChannel(current)}
async function createChannel(e){e.preventDefault();let o=Object.fromEntries(new FormData(e.target));o.is_private=!!o.is_private;let w=(await api('/workspaces')).workspaces[0];try{await api('/workspaces/'+w.slug+'/channels',{method:'POST',body:o});hide('create-channel-modal');load()}catch(x){alert(x.message)}}
async function react(id){await api('/messages/'+id+'/reactions',{method:'POST',body:{emoji:'😀'}});openChannel(current)}
async function editMessage(id,body){let v=prompt('Edit message',body);if(v!==null&&v.trim()){await api('/messages/'+id,{method:'PATCH',body:{body:v}});openChannel(current)}}
async function deleteMessage(id){if(confirm('Delete message?')){await api('/messages/'+id,{method:'DELETE'});openChannel(current)}}
async function openThread(id){show('thread-panel');let j=await api('/messages/'+id+'/replies');document.querySelector('[data-testid=thread-input-list]').innerHTML=j.replies.map(render).join('');document.querySelector('[data-testid=thread-send]').onclick=async()=>{let v=document.querySelector('[data-testid=thread-input]');if(v.value.trim()){await api('/channels/'+current.id+'/messages',{method:'POST',body:{body:v.value,parent_id:id}});v.value='';openThread(id);openChannel(current)}}}
function logout(){localStorage.removeItem('huddle.token');location.reload()}if(token)load().catch(()=>{token=null}); 
</script></body></html>'''
class H(BaseHTTPRequestHandler):
 def log_message(self,*a): pass
 def sendj(self,status,obj,headers={}):
  b=json.dumps(obj).encode();self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(b)));[self.send_header(k,v) for k,v in headers.items()];self.end_headers();self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length',0));return json.loads(self.rfile.read(n) or '{}')
 def auth(self):
  t=self.headers.get('Authorization','').replace('Bearer ','');r=q('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,),True)
  return r
 def do_GET(self):
  p=urllib.parse.urlparse(self.path); path=p.path
  if path=='/': b=HTML.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b);return
  if path=='/api/health': return self.sendj(200,{'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))})
  u=self.auth()
  if not u:return self.sendj(401,{'error':'unauthorized'})
  if path=='/api/auth/me':return self.sendj(200,{'user':userobj(u)})
  if path=='/api/workspaces':
   ws=q('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],));return self.sendj(200,{'workspaces':[dict(x) for x in ws]})
  m=re.match(r'/api/users/(\d+)$',path)
  if m:
   x=q('select * from users where id=?',(m.group(1),),True); return self.sendj(200,{'user':userobj(x)}) if x else self.sendj(404,{'error':'not found'})
  if path=='/api/users/me': return self.sendj(200,{'user':userobj(u)})
  m=re.match(r'/api/workspaces/([^/]+)/members$',path)
  if m:
   w=q('select id from workspaces where slug=?',(m.group(1),),True)
   if not w:return self.sendj(404,{'error':'not found'})
   rows=q('select m.user_id,m.role,u.username,u.display_name from members m join users u on u.id=m.user_id where m.workspace_id=?',(w['id'],));return self.sendj(200,{'members':[dict(x) for x in rows]})

  m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
  if m:
   w=q('select id from workspaces where slug=?',(m.group(1),),True)
   if not w:return self.sendj(404,{'error':'not found'})
   rows=q('select * from invitations where workspace_id=? and uses<max_uses',(w['id'],))
   return self.sendj(200,{'invitations':[dict(x) for x in rows]})
  m=re.match(r'/api/workspaces/([^/]+)$',path)
  if m:
   w=q('select * from workspaces where slug=?',(m.group(1),),True)
   if not w:return self.sendj(404,{'error':'not found'})
   cs=q('select * from channels where workspace_id=? and is_archived=0',(w['id'],));return self.sendj(200,{'workspace':dict(w),'channels':[dict(x) for x in cs],'read_state':{}})
  m=re.match(r'/api/channels/(\d+)/members$',path)
  if m:
   rows=q('select u.* from channel_members cm join users u on u.id=cm.user_id where cm.channel_id=?',(m.group(1),))
   return self.sendj(200,{'members':[userobj(x) for x in rows]})
  m=re.match(r'/api/messages/(\d+)/replies$',path)
  if m:
   rows=q('select * from messages where parent_id=? and deleted=0 order by id',(m.group(1),))
   return self.sendj(200,{'replies':[msg(x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/channels/(\d+)/read$',path)
  if m:
   ch=q('select event_seq from channels where id=?',(m.group(1),),True)
   if not ch:return self.sendj(404,{'error':'not found'})
   state={'channel_id':int(m.group(1)),'last_read_event_id':ch['event_seq'],'unread_count':0,'mention_count':0}
   return self.sendj(200,{'read_state':state})
  m=re.match(r'/api/messages/(\d+)/replies$',path)
  if m:
   rows=q('select * from messages where parent_id=? and deleted=0 order by id',(m.group(1),))
   return self.sendj(200,{'replies':[msg(x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/channels/(\d+)/messages',path)
  if m:
   rows=q('select * from messages where channel_id=? and deleted=0 order by id desc limit 200',(m.group(1),));return self.sendj(200,{'messages':[msg(x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/channels/(\d+)/pins$',path)
  if m:
   rows=q('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc',(m.group(1),))
   return self.sendj(200,{'pins':[{'message':msg(x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
  if path.startswith('/api/search'):
   term=urllib.parse.parse_qs(p.query).get('q',[''])[0]
   rows=q('select m.* from messages m join channel_members cm on cm.channel_id=m.channel_id where cm.user_id=? and m.deleted=0 and lower(m.body) like lower(?) order by m.id desc',(u['id'],'%'+term+'%'))
   return self.sendj(200,{'results':[msg(x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/channels/(\d+)$',path)
  if m:
   x=q('select * from channels where id=?',(m.group(1),),True);return self.sendj(200,{'channel':dict(x)} if x else {'error':'not found'})
  return self.sendj(404,{'error':'not found'})
 def do_POST(self):
  p=urllib.parse.urlparse(self.path);path=p.path
  if path=='/api/auth/register':
   try:
    o=self.body(); username=o.get('username','');pw=o.get('password','')
    if not re.fullmatch(r'[A-Za-z0-9_]+',username) or len(pw)<8:return self.sendj(400,{'error':'invalid registration'})
    uid=ex('insert into users(username,password,display_name) values(?,?,?)',(username,hashlib.sha256(pw.encode()).hexdigest(),o.get('display_name') or username))
    t=secrets.token_urlsafe(24);ex('insert into tokens values(?,?)',(t,uid));return self.sendj(201,{'user':userobj(q('select * from users where id=?',(uid,),True)),'token':t})
   except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate username'})
  if path=='/api/auth/login':
   o=self.body();r=q('select * from users where username=? and password=?',(o.get('username'),hashlib.sha256(o.get('password','').encode()).hexdigest()),True)
   if not r:return self.sendj(401,{'error':'invalid credentials'})
   t=secrets.token_urlsafe(24);ex('insert into tokens values(?,?)',(t,r['id']));return self.sendj(200,{'user':userobj(r),'token':t})
  u=self.auth()
  if not u:return self.sendj(401,{'error':'unauthorized'})
  o=self.body()
  if path.startswith('/api/dms'):
   other=o.get('user_id')
   if not other:return self.sendj(400,{'error':'user_id required'})
   key='dm-'+str(min(u['id'],int(other)))+'-'+str(max(u['id'],int(other)))
   row=q('select * from channels where name=? and is_dm=1',(key,),True)
   if row:return self.sendj(200,{'channel_id':row['id']})
   cid=ex('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(0,key))
   ex('insert into channel_members values(?,?)',(cid,u['id']));ex('insert or ignore into channel_members values(?,?)',(cid,int(other)))
   return self.sendj(200,{'channel_id':cid})
  m=re.match(r'/api/channels/(\d+)/read$',path)
  if m:
   ch=q('select event_seq from channels where id=?',(m.group(1),),True)
   if not ch:return self.sendj(404,{'error':'not found'})
   state={'channel_id':int(m.group(1)),'last_read_event_id':int(o.get('last_read_event_id',0)),'unread_count':0,'mention_count':0}
   return self.sendj(200,{'read_state':state})
  m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
  if m:
   w=q('select * from workspaces where slug=?',(m.group(1),),True)
   if not w:return self.sendj(404,{'error':'not found'})
   code=secrets.token_urlsafe(12); ex('insert into invitations(code,workspace_id,invited_user_id,max_uses) values(?,?,?,?)',(code,w['id'],o.get('invited_user_id'),int(o.get('max_uses',1))))
   return self.sendj(201,{'invitation':{'code':code,'workspace_id':w['id'],'max_uses':int(o.get('max_uses',1)),'uses':0}})
  m=re.match(r'/api/invitations/([^/]+)/accept$',path)
  if m:
   inv=q('select * from invitations where code=?',(m.group(1),),True)
   if not inv or inv['uses']>=inv['max_uses'] or (inv['invited_user_id'] and inv['invited_user_id']!=u['id']):return self.sendj(404,{'error':'invalid invitation'})
   ex('insert or ignore into members values(?,?,?)',(inv['workspace_id'],u['id'],'member'));ex('update invitations set uses=uses+1 where code=?',(m.group(1),))
   return self.sendj(200,{'accepted':True})
  if path=='/api/workspaces':
   try:
    wid=ex('insert into workspaces(slug,name,owner_id) values(?,?,?)',(o.get('slug'),o.get('name'),u['id']));ex('insert into members values(?,?,?)',(wid,u['id'],'owner'));cid=ex('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));ex('insert into channel_members values(?,?)',(cid,u['id']));return self.sendj(201,{'workspace':dict(q('select * from workspaces where id=?',(wid,),True)),'general_channel':dict(q('select * from channels where id=?',(cid,),True))})
   except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate workspace'})
  m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
  if m:
   w=q('select * from workspaces where slug=?',(m.group(1),),True)
   if not w:return self.sendj(404,{'error':'not found'})
   try: cid=ex('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],o.get('name'),int(bool(o.get('is_private'))),o.get('topic','')));ex('insert into channel_members values(?,?)',(cid,u['id']));return self.sendj(201,{'channel':dict(q('select * from channels where id=?',(cid,),True))})
   except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate channel'})
  m=re.match(r'/api/channels/(\d+)/messages$',path)
  if m:
   cid=int(m.group(1)); ch=q('select * from channels where id=?',(cid,),True)
   if not ch:return self.sendj(404,{'error':'not found'})
   if ch['is_archived']:return self.sendj(423,{'error':'channel archived'})
   if not o.get('body','').strip():return self.sendj(400,{'error':'empty message'})
   seq=ch['event_seq']+1;mid=ex('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(cid,u['id'],o['body'],o.get('parent_id'),now(),seq));ex('update channels set event_seq=? where id=?',(seq,cid));return self.sendj(201,{'message':msg(q('select * from messages where id=?',(mid,),True))})
  m=re.match(r'/api/channels/(\d+)/(leave|archive|unarchive)$',path)
  if m:
   cid=int(m.group(1)); action=m.group(2); ch=q('select * from channels where id=?',(cid,),True)
   if not ch:return self.sendj(404,{'error':'not found'})
   if action=='leave': ex('delete from channel_members where channel_id=? and user_id=?',(cid,u['id'])); return self.sendj(200,{'channel':dict(ch)})
   ex('update channels set is_archived=? where id=?',(1 if action=='archive' else 0,cid))
   return self.sendj(200,{'channel':dict(q('select * from channels where id=?',(cid,),True))})
  m=re.match(r'/api/channels/(\d+)/join$',path)
  if m: ex('insert or ignore into channel_members values(?,?)',(int(m.group(1)),u['id']));return self.sendj(200,{'joined':True})
  m=re.match(r'/api/messages/(\d+)/reactions$',path)
  if m:
   ex('insert or ignore into reactions values(?,?,?)',(int(m.group(1)),u['id'],o.get('emoji')))
   r=q('select emoji,count(*) n from reactions where message_id=? group by emoji',(m.group(1),))
   return self.sendj(200,{'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[z['user_id'] for z in q('select user_id from reactions where message_id=? and emoji=?',(m.group(1),x['emoji']))]} for x in r]})
  m=re.match(r'/api/messages/(\d+)/pin$',path)
  if m:
   x=q('select id,channel_id from messages where id=? and deleted=0',(m.group(1),),True)
   if not x:return self.sendj(404,{'error':'not found'})
   ex('insert or ignore into pins(message_id,pinned_by,pinned_at) values(?,?,?)',(x['id'],u['id'],now()))
   z=q('select * from pins where message_id=?',(x['id'],),True)
   return self.sendj(200,{'pin':dict(z)})
  return self.sendj(404,{'error':'not found'})
 def do_PATCH(self):
  path=urllib.parse.urlparse(self.path).path; u=self.auth()
  if not u:return self.sendj(401,{'error':'unauthorized'})
  o=self.body()
  if path=='/api/users/me':
   allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
   if any(k not in allowed for k in o): return self.sendj(400,{'error':'invalid profile'})
   vals={k:o[k] for k in o}
   if 'timezone' in vals and not re.fullmatch(r'[A-Za-z_]+(?:/[A-Za-z_]+)*',str(vals['timezone'])): return self.sendj(400,{'error':'invalid timezone'})
   if any(len(str(v))>250 for v in vals.values()): return self.sendj(400,{'error':'field too long'})
   if vals:
    ex('update users set '+','.join(k+'=?' for k in vals)+' where id=?',tuple(vals.values())+(u['id'],))
   return self.sendj(200,{'user':userobj(q('select * from users where id=?',(u['id'],),True))})
  m=re.match(r'/api/workspaces/([^/]+)$',path)
  if m:
   w=q('select * from workspaces where slug=?',(m.group(1),),True)
   if not w:return self.sendj(404,{'error':'not found'})
   vals={k:o[k] for k in ('name','join_mode') if k in o}
   if vals: ex('update workspaces set '+','.join(k+'=?' for k in vals)+' where id=?',tuple(vals.values())+(w['id'],))
   return self.sendj(200,{'workspace':dict(q('select * from workspaces where id=?',(w['id'],),True))})
  m=re.match(r'/api/messages/(\d+)$',path)
  if m:
   r=q('select * from messages where id=?',(m.group(1),),True)
   if not r:return self.sendj(404,{'error':'not found'})
   if r['author_id']!=u['id']:return self.sendj(403,{'error':'forbidden'})
   if r['deleted']:return self.sendj(409,{'error':'deleted'})
   if not str(o.get('body','')).strip():return self.sendj(400,{'error':'empty message'})
   ex('update messages set body=?,edited_at=? where id=?',(o['body'],now(),r['id']))
   return self.sendj(200,{'message':msg(q('select * from messages where id=?',(r['id'],),True))})
  m=re.match(r'/api/channels/(\d+)$',path)
  if m:
   r=q('select * from channels where id=?',(m.group(1),),True)
   if not r:return self.sendj(404,{'error':'not found'})
   if 'topic' in o and len(str(o['topic']))>250:return self.sendj(400,{'error':'topic too long'})
   ex('update channels set topic=? where id=?',(o.get('topic',r['topic']),r['id']))
   return self.sendj(200,{'channel':dict(q('select * from channels where id=?',(r['id'],),True))})
  return self.sendj(404,{'error':'not found'})
 def do_DELETE(self):
  path=urllib.parse.urlparse(self.path).path; u=self.auth()
  if not u:return self.sendj(401,{'error':'unauthorized'})
  m=re.match(r'/api/messages/(\d+)$',path)
  if m:
   r=q('select * from messages where id=?',(m.group(1),),True)
   if not r:return self.sendj(200,{'deleted':True})
   if r['author_id']!=u['id']:return self.sendj(403,{'error':'forbidden'})
   ex('update messages set deleted=1 where id=?',(r['id'],)); return self.sendj(200,{'deleted':True})
  m=re.match(r'/api/messages/(\d+)/reactions/([^/]+)$',path)
  if m:
   ex('delete from reactions where message_id=? and user_id=? and emoji=?',(m.group(1),u['id'],urllib.parse.unquote(m.group(2))))
   return self.sendj(200,{'reactions':[]})
  m=re.match(r'/api/messages/(\d+)/pin$',path)
  if m:
   ex('delete from pins where message_id=?',(m.group(1),)); return self.sendj(200,{'unpinned':True})
  return self.sendj(404,{'error':'not found'})
def run():
 port=int(os.environ.get('PORT','8000'));ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__':run()
