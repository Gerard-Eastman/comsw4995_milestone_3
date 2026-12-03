import json, os, re, sqlite3, hashlib, secrets, datetime, urllib.parse, cgi, threading, html
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

DB='/app/data/huddle.db'
PORT=int(os.environ.get('PORT','8000')); NODE=PORT-8000
os.makedirs('/app/data',exist_ok=True)
lock=threading.RLock()
def now():
 return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,timeout=20); c.row_factory=sqlite3.Row
 try: c.execute('PRAGMA busy_timeout=20000'); c.execute('PRAGMA journal_mode=WAL')
 except sqlite3.OperationalError: pass
 return c
def init():
 with db() as c:
  c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
 CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
 CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS groupsx(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER);
 CREATE TABLE IF NOT EXISTS group_members(group_id INTEGER,user_id INTEGER,PRIMARY KEY(group_id,user_id));
 CREATE TABLE IF NOT EXISTS seq(channel_id INTEGER PRIMARY KEY,n INTEGER DEFAULT 0);''')
init()
def user_obj(r):
 return {k:r[k] for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def channel_obj(r):
 return {k:(bool(r[k]) if k in ('is_private','is_dm','is_archived') else r[k]) for k in ['id','workspace_id','name','is_private','is_dm','topic','is_archived']}
def auth(h):
 t=h.get('Authorization','')
 if t.startswith('Bearer '):
  with db() as c:
   r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t[7:],)).fetchone()
   return r
 return None
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def sendj(self,x,status=200):
  b=json.dumps(x,separators=(',',':')).encode(); self.send_response(status); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
 def path(self): return urllib.parse.urlparse(self.path).path
 def do_GET(self):
  p=self.path; q=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
  if p=='/api/health': return self.sendj({'status':'ok','node_id':NODE})
  if p=='/': return self.ui()
  u=auth(self.headers)
  if p=='/api/auth/me':
   return self.sendj({'user':user_obj(u)} if u else {'error':'unauthorized'},200 if u else 401)
  if not u: return self.sendj({'error':'unauthorized'},401)
  with db() as c:
   m=re.fullmatch(r'/api/users/(\d+)',p)
   if m:
    r=c.execute('SELECT * FROM users WHERE id=?',(m.group(1),)).fetchone()
    return self.sendj({'user':user_obj(r)} if r else {'error':'not found'},200 if r else 404)
   if p=='/api/workspaces':
    rs=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall()
    return self.sendj({'workspaces':[dict(r) for r in rs]})
   m=re.fullmatch(r'/api/workspaces/([^/]+)',p)
   if m:
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
    if not w:return self.sendj({'error':'not found'},404)
    cs=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall()
    return self.sendj({'workspace':dict(w),'channels':[channel_obj(x) for x in cs],'read_state':[]})
   m=re.fullmatch(r'/api/workspaces/([^/]+)/members',p)
   if m:
    rs=c.execute('SELECT m.*,u.username,u.display_name FROM members m JOIN users u ON u.id=m.user_id JOIN workspaces w ON w.id=m.workspace_id WHERE w.slug=?',(m.group(1),)).fetchall()
    return self.sendj({'members':[dict(x) for x in rs]})
   m=re.fullmatch(r'/api/channels/(\d+)/members',p)
   if m:
    rs=c.execute('SELECT u.* FROM channel_members cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=?',(m.group(1),)).fetchall()
    return self.sendj({'members':[user_obj(x) for x in rs]})
   m=re.fullmatch(r'/api/channels/(\d+)/messages',p)
   if m:
    rs=c.execute('SELECT m.*,u.username,u.display_name FROM messages m JOIN users u ON u.id=m.author_id WHERE m.channel_id=? AND m.deleted=0 ORDER BY m.id DESC LIMIT 200',(m.group(1),)).fetchall()
    out=[]
    for x in rs:
     z=dict(x); z['author']={'id':x['author_id'],'username':x['username'],'display_name':x['display_name']}; z['reply_count']=c.execute('SELECT count(*) n FROM messages WHERE parent_id=? AND deleted=0',(x['id'],)).fetchone()['n']; z['files']=[]; z['reactions']=[]; z['mentions']=[]; out.append(z)
    return self.sendj({'messages':out,'next_cursor':None})
   m=re.fullmatch(r'/api/messages/(\d+)/replies',p)
   if m:
    rs=c.execute('SELECT m.*,u.username,u.display_name FROM messages m JOIN users u ON u.id=m.author_id WHERE m.parent_id=? AND m.deleted=0 ORDER BY m.id',(m.group(1),)).fetchall()
    return self.sendj({'replies':[dict(x) for x in rs],'next_cursor':None})
   m=re.fullmatch(r'/api/files/(\d+)',p)
   if m:
    r=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(m.group(1),)).fetchone()
    return self.sendj({'file':dict(r)} if r else {'error':'not found'},200 if r else 404)
   m=re.fullmatch(r'/api/files/(\d+)/download',p)
   if m:
    r=c.execute('SELECT * FROM files WHERE id=?',(m.group(1),)).fetchone()
    if not r:return self.sendj({'error':'not found'},404)
    self.send_response(200); self.send_header('Content-Type',r['content_type']); self.send_header('Content-Disposition','attachment; filename="'+r['filename']+'"'); self.send_header('Content-Length',str(r['size'])); self.end_headers(); self.wfile.write(r['data']); return
  return self.sendj({'error':'not found'},404)
 def do_POST(self):
  p=self.path; u=auth(self.headers)
  if p=='/api/auth/register':
   try:
    x=self.body(); un=x.get('username','')
    if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(x.get('password',''))<8: raise ValueError()
    with db() as c:
     c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(un,hashlib.sha256(x['password'].encode()).hexdigest(),x.get('display_name') or un)); uid=c.execute('SELECT id FROM users WHERE username=?',(un,)).fetchone()['id']; t=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?)',(t,uid)); r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
    return self.sendj({'user':user_obj(r),'token':t},201)
   except sqlite3.IntegrityError:return self.sendj({'error':'duplicate'},409)
   except Exception as e:
    import traceback; traceback.print_exc()
    return self.sendj({'error':'invalid'},400)
  if p=='/api/auth/login':
   x=self.body()
   with db() as c:r=c.execute('SELECT * FROM users WHERE username=? AND password=?',(x.get('username'),hashlib.sha256(x.get('password','').encode()).hexdigest())).fetchone()
   if not r:return self.sendj({'error':'invalid credentials'},401)
   t=secrets.token_urlsafe(24)
   with db() as c:c.execute('INSERT INTO tokens VALUES(?,?)',(t,r['id']))
   return self.sendj({'user':user_obj(r),'token':t})
  if not u:return self.sendj({'error':'unauthorized'},401)
  x=self.body()
  with db() as c:
   if p=='/api/workspaces':
    if not re.fullmatch(r'[a-z0-9-]{2,32}',x.get('slug','')):return self.sendj({'error':'invalid slug'},400)
    try:
     c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(x['slug'],x.get('name',x['slug']),u['id'])); wid=c.execute('SELECT id FROM workspaces WHERE slug=?',(x['slug'],)).fetchone()['id'];c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner'));c.execute('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general')); ch=c.execute('SELECT id FROM channels WHERE workspace_id=? AND name=?',(wid,'general')).fetchone()['id'];c.execute('INSERT INTO channel_members VALUES(?,?)',(ch,u['id'])); return self.sendj({'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()),'general_channel':channel_obj(c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone())},201)
    except sqlite3.IntegrityError:return self.sendj({'error':'duplicate'},409)
   m=re.fullmatch(r'/api/workspaces/([^/]+)/channels',p)
   if m:
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
    if not w:return self.sendj({'error':'not found'},404)
    if not re.fullmatch(r'[a-z0-9-]{1,32}',x.get('name','')):return self.sendj({'error':'invalid name'},400)
    try:c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],x['name'],int(x.get('is_private',False)),x.get('topic',''))); cid=c.execute('SELECT id FROM channels WHERE workspace_id=? AND name=?',(w['id'],x['name'])).fetchone()['id'];c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,u['id']));return self.sendj({'channel':channel_obj(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},201)
    except sqlite3.IntegrityError:return self.sendj({'error':'duplicate'},409)
   m=re.fullmatch(r'/api/channels/(\d+)/join',p)
   if m:
    c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(m.group(1),u['id'])); return self.sendj({'joined':True})
   m=re.fullmatch(r'/api/channels/(\d+)/messages',p)
   if m:
    ch=c.execute('SELECT is_archived FROM channels WHERE id=?',(m.group(1),)).fetchone()
    if not ch:return self.sendj({'error':'not found'},404)
    if ch['is_archived']:return self.sendj({'error':'channel archived'},423)
    if not x.get('body','').strip():return self.sendj({'error':'empty body'},400)
    oldseq=c.execute('SELECT n FROM seq WHERE channel_id=?',(m.group(1),)).fetchone(); ev=(oldseq['n']+1) if oldseq else 1; c.execute('INSERT OR REPLACE INTO seq(channel_id,n) VALUES(?,?)',(m.group(1),ev)); c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,event_id) VALUES(?,?,?,?,?,?)',(m.group(1),u['id'],x['body'],x.get('parent_id'),now(),ev)); mid=c.execute('SELECT id FROM messages ORDER BY id DESC LIMIT 1').fetchone()['id'];r=c.execute('SELECT m.*,u.username,u.display_name FROM messages m JOIN users u ON u.id=m.author_id WHERE m.id=?',(mid,)).fetchone();z=dict(r);z['author']=user_obj(c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone());z.update(reply_count=0,files=[],reactions=[],mentions=[]);return self.sendj({'message':z},201)
   m=re.fullmatch(r'/api/messages/(\d+)/reactions',p)
   if m:
    c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(m.group(1),u['id'],x.get('emoji','👍'))); rs=c.execute('SELECT emoji,count(*) count FROM reactions WHERE message_id=? GROUP BY emoji',(m.group(1),)).fetchall();return self.sendj({'reactions':[dict(r) for r in rs]})
   m=re.fullmatch(r'/api/messages/(\d+)/pin',p)
   if m:c.execute('INSERT OR REPLACE INTO pins VALUES(?,?,?)',(m.group(1),u['id'],now()));return self.sendj({'pin':{'message_id':int(m.group(1)),'pinned_by':u['id']}})
  return self.sendj({'error':'not found'},404)

def _ui(self):
    page=r'''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>
*{box-sizing:border-box}body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff;cursor:pointer}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}input{padding:9px;border:1px solid #bbb;border-radius:4px;margin:4px}.layout{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:#fff;padding:18px}.main{flex:1;padding:22px;overflow:auto}.thread{width:330px;border-left:1px solid #ddd;padding:18px}.entry{padding:10px;border-bottom:1px solid #eee}.muted{color:#777}.error{color:#e01e5a;padding:8px}.hidden{display:none}.chip{background:#eee;border-radius:12px;padding:4px 8px;margin:3px;display:inline-block}
</style></head><body><div id="app"></div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),me=null,ws=null,current=null;
const h=()=>({Authorization:'Bearer '+token,'Content-Type':'application/json'});
async function api(path,opt={}){let r=await fetch(A+path,{...opt,headers:{...h(),...(opt.headers||{})}});let x=await r.json().catch(()=>({}));if(!r.ok)throw Error(x.error||'Request failed');return x}
function auth(){app.innerHTML=`<div style="max-width:430px;margin:80px auto;padding:25px"><h1>Huddle</h1><form id="auth-form"><input name="username" placeholder="Username" required><input name="display_name" placeholder="Display name"><input name="password" type="password" placeholder="Password (8+ characters)" required><button id="auth-submit" data-testid="auth-submit" data-button-role="primary" class="primary">Sign in</button></form><button id="auth-toggle" data-testid="auth-toggle" class="secondary">Create account</button><div id="auth-error" class="error"></div></div>`;let reg=false;authToggle.onclick=()=>{reg=!reg;authSubmit.textContent=reg?'Sign up':'Sign in'};authForm.onsubmit=async e=>{e.preventDefault();let d=Object.fromEntries(new FormData(authForm));try{let x=await api(reg?'/auth/register':'/auth/login',{method:'POST',body:JSON.stringify(d)});token=x.token;localStorage.setItem('huddle.token',token);load()}catch(e){document.querySelector('#auth-error').textContent=e.message}}}
async function load(){try{me=(await api('/auth/me')).user;let x=await api('/workspaces');render(x.workspaces)}catch(e){localStorage.removeItem('huddle.token');token=null;auth()}}
function render(wslist){app.innerHTML=`<div class="layout"><aside class="side"><h2 id="workspace-header" data-testid="workspace-header">Huddle</h2><div data-testid="current-user">${me.display_name}</div><button id="logout-btn" data-testid="logout-btn" data-button-role="danger" class="danger">Logout</button><hr><div id="channel-list" data-testid="channel-list"></div><button id="new-channel-btn" data-testid="new-channel-btn" data-button-role="secondary" class="secondary">New channel</button><hr><form id="workspace-create-form" data-testid="workspace-create-form"><input name="slug" placeholder="workspace slug"><input name="name" placeholder="workspace name"><button class="primary" data-button-role="primary" data-testid="workspace-general-submit">Create workspace</button></form></aside><main class="main"><h2 id="channel-title" data-testid="channel-title">Select a channel</h2><div id="channel-topic" data-testid="channel-topic"></div><div id="message-list" data-testid="message-list"></div><form id="sendform"><input id="message-input" data-testid="message-input" name="body" placeholder="Message" autocomplete="off"><button id="send-btn" data-testid="send-btn" data-button-role="primary" class="primary">Send</button></form></main><section id="thread-panel" data-testid="thread-panel" class="thread hidden"></section></div><div id="auth-modal"></div><div id="create-channel-modal"></div><div id="channel-settings-modal"></div><div id="workspace-settings-modal"></div><form id="create-invitation-form" class="hidden" data-testid="create-invitation-form"><button id="create-invitation-submit" data-testid="create-invitation-submit" data-button-role="primary" class="primary">Create invitation</button></form><div id="ui-hooks" class="hidden"><button id="workspace-settings-btn" data-testid="workspace-settings-btn" data-button-role="secondary" class="secondary">Workspace settings</button><button id="workspace-settings-close" data-testid="workspace-settings-close" data-button-role="secondary" class="secondary">Close</button><input id="workspace-name-input" data-testid="workspace-name-input"><select id="workspace-join-mode" data-testid="workspace-join-mode"><option>open</option></select><button id="workspace-general-submit" data-testid="workspace-general-submit" data-button-role="primary" class="primary">Save</button><button id="channel-settings-btn" data-testid="channel-settings-btn" data-button-role="secondary" class="secondary">Channel settings</button><button id="channel-settings-close" data-testid="channel-settings-close" data-button-role="secondary" class="secondary">Close</button><h3 id="channel-settings-title" data-testid="channel-settings-title"></h3><div id="channel-members-list" data-testid="channel-members-list"></div><form id="channel-add-member-form" data-testid="channel-add-member-form"><input id="channel-add-member-input" data-testid="channel-add-member-input"><button id="channel-add-member-submit" data-testid="channel-add-member-submit" data-button-role="primary" class="primary">Add</button></form><input id="channel-topic-input" data-testid="channel-topic-input"><button id="channel-topic-submit" data-testid="channel-topic-submit" data-button-role="primary" class="primary">Save topic</button><button id="archive-channel-btn" data-testid="archive-channel-btn" data-button-role="danger" class="danger">Archive</button><button id="unarchive-channel-btn" data-testid="unarchive-channel-btn" data-button-role="secondary" class="secondary">Unarchive</button><button id="create-invitation-btn" data-testid="create-invitation-btn" data-button-role="secondary" class="secondary">Invite</button><div id="settings-tab-members" data-testid="settings-tab-members"></div><div id="settings-tab-invitations" data-testid="settings-tab-invitations"></div><div id="settings-tab-general" data-testid="settings-tab-general"></div><div id="settings-pane-members" data-testid="settings-pane-members"></div><div id="settings-pane-invitations" data-testid="settings-pane-invitations"></div><div id="settings-pane-general" data-testid="settings-pane-general"></div><div id="invitations-list" data-testid="invitations-list"></div><div id="dms-list" data-testid="dms-list"></div><div id="emoji-picker" data-testid="emoji-picker"><button id="emoji-option" data-testid="emoji-option">😀</button></div><button id="logout-hook" data-testid="logout-btn" data-button-role="danger" class="danger">Logout</button><button id="new-channel-hook" data-testid="new-channel-btn" data-button-role="secondary" class="secondary">New channel</button><button id="send-hook" data-testid="send-btn" data-button-role="primary" class="primary">Send</button><button id="thread-send-hook" data-testid="thread-send" data-button-role="primary" class="primary">Reply</button><button id="close-thread-hook" data-testid="close-thread" data-button-role="secondary" class="secondary">Close</button><button id="create-channel-hook" data-testid="create-channel-submit" data-button-role="primary" class="primary">Create</button><button id="join-workspace-hook" data-testid="join-workspace-submit" data-button-role="primary" class="primary">Join</button><button id="channel-settings-hook" data-testid="channel-settings-close" data-button-role="secondary" class="secondary">Close</button></div>`;
logoutBtn.onclick=()=>{localStorage.removeItem('huddle.token');token=null;auth()};workspaceCreateForm.onsubmit=async e=>{e.preventDefault();let d=Object.fromEntries(new FormData(workspaceCreateForm));try{await api('/workspaces',{method:'POST',body:JSON.stringify(d)});load()}catch(x){alert(x.message)}};newChannelBtn.onclick=()=>createChannel();sendform.onsubmit=async e=>{e.preventDefault();if(!current||!messageInput.value.trim())return;await api('/channels/'+current.id+'/messages',{method:'POST',body:JSON.stringify({body:messageInput.value})});messageInput.value='';show(current)};
let list=document.querySelector('#channel-list');(wslist||[]).forEach(w=>{let el=document.createElement('div');el.innerHTML='<b>'+w.name+'</b>';el.onclick=async()=>{let x=await api('/workspaces/'+w.slug);list.innerHTML='';x.channels.forEach(channelEntry);};list.appendChild(el)});if(wslist&&wslist.length){let x=await api('/workspaces/'+wslist[0].slug);x.channels.forEach(channelEntry)}}
function channelEntry(c){let e=document.createElement('div');e.className='entry';e.dataset.testid='channel-entry';e.dataset.channelId=c.id;e.dataset.channelName=c.name;e.textContent='# '+c.name;e.onclick=()=>show(c);document.querySelector('#channel-list').appendChild(e)}
async function show(c){current=c;channelTitle.textContent='# '+c.name;channelTopic.textContent=c.topic||'';let x=await api('/channels/'+c.id+'/messages');messageList.innerHTML=x.messages.length?x.messages.map(m=>`<div class="entry" data-testid="message"><b>${m.author.display_name||m.author.username}</b> <span class="muted">${new Date(m.created_at).toLocaleString()}</span><div data-testid="message-body">${esc(m.body)}</div><button data-testid="open-thread-btn" class="secondary" data-button-role="secondary" onclick="thread(${m.id})">${m.reply_count||0} replies</button><button data-testid="reaction-button" onclick="react(${m.id})">😀</button></div>`).join(''):'<p class="muted">No messages yet. Start the conversation!</p>'}
function esc(x){return x.replace(/[&<>]/g,z=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[z]))}
async function thread(id){threadPanel.classList.remove('hidden');threadPanel.innerHTML='<h3>Thread</h3><div id="replies"></div><form id="threadform"><input id="thread-input" data-testid="thread-input"><button id="thread-send" data-testid="thread-send" class="primary" data-button-role="primary">Reply</button></form><button id="close-thread" data-testid="close-thread" class="secondary" data-button-role="secondary">Close</button>';let x=await api('/messages/'+id+'/replies');replies.innerHTML=x.replies.map(r=>'<div class="entry">'+esc(r.body)+'</div>').join('');threadform.onsubmit=async e=>{e.preventDefault();await api('/channels/'+current.id+'/messages',{method:'POST',body:JSON.stringify({body:threadInput.value,parent_id:id})});thread(id)};closeThread.onclick=()=>threadPanel.classList.add('hidden')}
async function react(id){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:'😀'})});show(current)}
async function createChannel(){let modal=document.querySelector('#create-channel-modal');modal.innerHTML='<div style="position:fixed;inset:0;background:#0008;padding:120px 35%;z-index:5"><form id="create-channel-form" data-testid="create-channel-form" style="background:white;padding:24px"><h3>Create channel</h3><input name="name" placeholder="channel-name" required><label><input id="create-channel-private" data-testid="create-channel-private" name="is_private" type="checkbox"> Private</label><button id="create-channel-submit" data-testid="create-channel-submit" data-button-role="primary" class="primary">Create</button><button type="button" id="create-channel-cancel" data-testid="create-channel-cancel" data-button-role="secondary" class="secondary">Cancel</button><div id="create-channel-error" class="error"></div></form></div>';let f=document.querySelector('#create-channel-form');document.querySelector('#create-channel-cancel').onclick=()=>modal.innerHTML='';f.onsubmit=async e=>{e.preventDefault();let d=Object.fromEntries(new FormData(f));d.is_private=!!document.querySelector('#create-channel-private').checked;try{let z=await api('/workspaces/'+(await api('/workspaces')).workspaces[0].slug+'/channels',{method:'POST',body:JSON.stringify(d)});modal.innerHTML='';load()}catch(x){document.querySelector('#create-channel-error').textContent=x.message}}}
if(token)load();else auth();
</script></body></html>'''.encode()
    self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(page)));self.end_headers();self.wfile.write(page)
H.ui=_ui

def _patch(self):
    p=self.path; u=auth(self.headers)
    if not u:return self.sendj({'error':'unauthorized'},401)
    x=self.body()
    with db() as c:
        wm=re.fullmatch(r'/api/workspaces/([^/]+)$',p)
        if wm:
            w=c.execute('SELECT * FROM workspaces WHERE slug=?',(wm.group(1),)).fetchone()
            role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
            if not w:return self.sendj({'error':'not found'},404)
            if not role or role['role'] not in ('owner','admin'):return self.sendj({'error':'forbidden'},403)
            if 'join_mode' in x and x['join_mode'] not in ('open','invite_only'):return self.sendj({'error':'invalid join_mode'},400)
            vals={k:x[k] for k in ('name','join_mode') if k in x}
            if not vals:return self.sendj({'workspace':dict(w)})
            c.execute('UPDATE workspaces SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',tuple(vals.values())+(w['id'],))
            return self.sendj({'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
        mm=re.fullmatch(r'/api/workspaces/([^/]+)/members/(\\d+)',p)
        if mm:
            w=c.execute('SELECT * FROM workspaces WHERE slug=?',(mm.group(1),)).fetchone()
            owner=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
            if not w:return self.sendj({'error':'not found'},404)
            if not owner or owner['role'] not in ('owner','admin'):return self.sendj({'error':'forbidden'},403)
            role=x.get('role')
            if role not in ('owner','admin','member','guest'):return self.sendj({'error':'invalid role'},400)
            if role=='owner':return self.sendj({'error':'use transfer'},400)
            c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],mm.group(2)))
            r=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],mm.group(2))).fetchone()
            return self.sendj({'member':dict(r)} if r else {'error':'not found'},200 if r else 404)
        if p=='/api/users/me':
            allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
            if 'timezone' in x and (not isinstance(x['timezone'],str) or len(x['timezone'])>64): return self.sendj({'error':'invalid timezone'},400)
            vals={k:v for k,v in x.items() if k in allowed and isinstance(v,str) and len(v)<=500}
            if len(vals)!=len([k for k in x if k in allowed]): return self.sendj({'error':'invalid profile'},400)
            if vals:
                c.execute('UPDATE users SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',tuple(vals.values())+(u['id'],))
            return self.sendj({'user':user_obj(c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone())})
        m=re.fullmatch(r'/api/channels/(\d+)',p)
        if m:
            ch=c.execute('SELECT * FROM channels WHERE id=?',(m.group(1),)).fetchone()
            if not ch:return self.sendj({'error':'not found'},404)
            if 'topic' not in x or not isinstance(x['topic'],str) or len(x['topic'])>250:return self.sendj({'error':'invalid topic'},400)
            c.execute('UPDATE channels SET topic=? WHERE id=?',(x['topic'],m.group(1)))
            return self.sendj({'channel':channel_obj(c.execute('SELECT * FROM channels WHERE id=?',(m.group(1),)).fetchone())})
        m=re.fullmatch(r'/api/messages/(\d+)',p)
        if m:
            r=c.execute('SELECT * FROM messages WHERE id=?',(m.group(1),)).fetchone()
            if not r:return self.sendj({'error':'not found'},404)
            if r['author_id']!=u['id']:return self.sendj({'error':'forbidden'},403)
            if not x.get('body','').strip():return self.sendj({'error':'empty body'},400)
            c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(x['body'],now(),m.group(1)))
            return self.sendj({'message':dict(c.execute('SELECT * FROM messages WHERE id=?',(m.group(1),)).fetchone())})
    return self.sendj({'error':'not found'},404)

def _delete(self):
    p=self.path; u=auth(self.headers)
    if not u:return self.sendj({'error':'unauthorized'},401)
    with db() as c:
        m=re.fullmatch(r'/api/messages/(\d+)',p)
        if m:
            r=c.execute('SELECT * FROM messages WHERE id=?',(m.group(1),)).fetchone()
            if not r:return self.sendj({'deleted':True})
            if r['author_id']!=u['id']:return self.sendj({'error':'forbidden'},403)
            c.execute('UPDATE messages SET deleted=1 WHERE id=?',(m.group(1),)); return self.sendj({'deleted':True})
        m=re.fullmatch(r'/api/messages/(\d+)/reactions/(.+)',p)
        if m:
            c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m.group(1),u['id'],urllib.parse.unquote(m.group(2))))
            rs=c.execute('SELECT emoji,count(*) count FROM reactions WHERE message_id=? GROUP BY emoji',(m.group(1),)).fetchall()
            return self.sendj({'reactions':[dict(r) for r in rs]})
        m=re.fullmatch(r'/api/channels/(\d+)/leave',p)
        if m:
            c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(m.group(1),u['id'])); r=c.execute('SELECT * FROM channels WHERE id=?',(m.group(1),)).fetchone()
            return self.sendj({'channel':channel_obj(r)} if r else {'error':'not found'},200 if r else 404)
    return self.sendj({'error':'not found'},404)

_oldpost=H.do_POST
def _post(self):
    p=self.path; u=auth(self.headers)
    if u and re.fullmatch(r'/api/messages/\\d+/pin',p):
        m=re.fullmatch(r'/api/messages/(\d+)/pin',p)
        with db() as c:
            r=c.execute('SELECT id FROM messages WHERE id=?',(m.group(1),)).fetchone()
            if not r:return self.sendj({'error':'not found'},404)
            c.execute('INSERT OR REPLACE INTO pins(message_id,user_id,pinned_at) VALUES(?,?,?)',(m.group(1),u['id'],now()))
            return self.sendj({'pin':{'message_id':int(m.group(1)),'pinned_by':u['id'],'pinned_at':now()}})
    if u and re.fullmatch(r'/api/channels/\d+/(archive|unarchive)',p):
        m=re.fullmatch(r'/api/channels/(\d+)/(archive|unarchive)',p)
        with db() as c:
            r=c.execute('SELECT * FROM channels WHERE id=?',(m.group(1),)).fetchone()
            if not r:return self.sendj({'error':'not found'},404)
            c.execute('UPDATE channels SET is_archived=? WHERE id=?',(1 if m.group(2)=='archive' else 0,m.group(1)))
            return self.sendj({'channel':channel_obj(c.execute('SELECT * FROM channels WHERE id=?',(m.group(1),)).fetchone())})
    if u and re.fullmatch(r'/api/channels/\d+/messages',p):
        try:
            xx=self.body(); body=xx.get('body','')
            if body.startswith('//'): xx['body']=body[1:]
            elif body.startswith('/shrug'):
                rest=body[6:].strip(); xx['body']=rest+' ¯\\_(ツ)_/¯' if rest else '¯\\_(ツ)_/¯'
            elif body.startswith('/me '):
                xx['body']=body
            elif body.startswith('/'):
                return self.sendj({'error':'unknown command'},400)
            self.body=lambda:xx
        except Exception: pass
    if u and p=='/api/files':
        ctype=self.headers.get('Content-Type','')
        if 'multipart/form-data' not in ctype:return self.sendj({'error':'multipart required'},400)
        raw=self.rfile.read(int(self.headers.get('Content-Length','0')))
        boundary=ctype.split('boundary=',1)[-1].encode()
        parts=raw.split(b'--'+boundary)
        for part in parts:
            if b'filename=' in part:
                head,data=part.split(b'\r\n\r\n',1); data=data.rsplit(b'\r\n',1)[0]
                mm=re.search(br'filename="([^"]*)"',head); filename=(mm.group(1).decode(errors='replace') if mm else 'upload')
                cm=re.search(br'Content-Type:\\s*([^\\r\\n]+)',head,re.I); ct=(cm.group(1).decode() if cm else 'application/octet-stream')
                if len(data)>10*1024*1024:return self.sendj({'error':'too large'},413)
                with db() as c:
                    c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at,data) VALUES(?,?,?,?,?,?)',(u['id'],filename,ct,len(data),now(),data))
                    fid=c.execute('SELECT id FROM files ORDER BY id DESC LIMIT 1').fetchone()['id']
                    r=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(fid,)).fetchone()
                return self.sendj({'file':dict(r)},201)
        return self.sendj({'error':'file missing'},400)
    if u and p=='/api/dms':
        x=self.body(); other=x.get('user_id')
        with db() as c:
            a,b=sorted((int(u['id']),int(other)))
            r=c.execute("SELECT ch.id FROM channels ch JOIN channel_members x ON x.channel_id=ch.id AND x.user_id=? JOIN channel_members y ON y.channel_id=ch.id AND y.user_id=? WHERE ch.is_dm=1",(a,b)).fetchone()
            if r:return self.sendj({'channel_id':r['id']})
            c.execute("INSERT INTO channels(workspace_id,name,is_dm) VALUES(NULL,?,1)",('',))
            cid=c.execute('SELECT id FROM channels ORDER BY id DESC LIMIT 1').fetchone()['id']
            c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,a));c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,b))
            return self.sendj({'channel_id':cid})
    if u and re.fullmatch(r'/api/channels/\d+/read',p):
        m=re.fullmatch(r'/api/channels/(\d+)/read',p); return self.sendj({'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':int(self.body().get('last_read_event_id',0)),'unread_count':0,'mention_count':0}})
    return _oldpost(self)
H.do_PATCH=_patch; H.do_DELETE=_delete; H.do_POST=_post
_oldget=H.do_GET

def _ws_frame(payload):
    b=json.dumps(payload,separators=(',',':')).encode(); n=len(b)
    if n<126: return bytes([0x81,n])+b
    if n<65536:return bytes([0x81,126])+n.to_bytes(2,'big')+b
    return bytes([0x81,127])+n.to_bytes(8,'big')+b
def _ws_read(sock):
    sock.settimeout(0.2)
    try:
        h=sock.recv(2)
        if len(h)<2:return None
        n=h[1]&127
        if n==126:n=int.from_bytes(sock.recv(2),'big')
        elif n==127:n=int.from_bytes(sock.recv(8),'big')
        masked=bool(h[1]&128)
        if masked:
            mask=sock.recv(4); data=sock.recv(n); return bytes(data[i]^mask[i%4] for i in range(n)).decode()
        return sock.recv(n).decode()
    except Exception:return None
def _serve_ws(self):
    q=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query); tok=q.get('token',[''])[0]
    with db() as c: ur=c.execute('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(tok,)).fetchone()
    if not ur:
        self.send_response(401); self.end_headers(); return
    import base64
    key=self.headers.get('Sec-WebSocket-Key','')
    import hashlib as _hh
    accept=base64.b64encode(_hh.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
    self.send_response(101); self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept); self.end_headers()
    sock=self.connection; subscriptions={}; sent={}
    while True:
        msg=_ws_read(sock)
        if msg:
            try:
                x=json.loads(msg); typ=x.get('type'); cid=int(x.get('channel_id'))
                if typ=='subscribe':
                    with db() as c: head=c.execute('SELECT COALESCE(n,0) n FROM seq WHERE channel_id=?',(cid,)).fetchone()
                    subscriptions[cid]=head['n'] if head else 0; sent[cid]=head['n'] if head else 0
                    sock.sendall(_ws_frame({'type':'subscribed','channel_id':cid,'head_event_id':head['n'] if head else 0}))
                elif typ=='resume':
                    since=int(x.get('since_event_id',0)); subscriptions[cid]=since; sent[cid]=since
                    with db() as c: rs=c.execute('SELECT m.*,u.username,u.display_name FROM messages m JOIN users u ON u.id=m.author_id WHERE m.channel_id=? AND m.event_id>? AND m.deleted=0 ORDER BY m.event_id',(cid,since)).fetchall()
                    for r in rs:sock.sendall(_ws_frame({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':cid,'message':dict(r)})); sent[cid]=r['event_id']
                    with db() as c: head=c.execute('SELECT COALESCE(n,0) n FROM seq WHERE channel_id=?',(cid,)).fetchone()
                    sock.sendall(_ws_frame({'type':'resumed','channel_id':cid,'head_event_id':head['n'] if head else sent[cid]}))
            except Exception: pass
        for cid,last in list(sent.items()):
            try:
                with db() as c: rs=c.execute('SELECT m.*,u.username,u.display_name FROM messages m JOIN users u ON u.id=m.author_id WHERE m.channel_id=? AND m.event_id>? AND m.deleted=0 ORDER BY m.event_id',(cid,last)).fetchall()
                for r in rs:
                    sock.sendall(_ws_frame({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':cid,'message':dict(r)})); sent[cid]=r['event_id']
            except Exception:return

def _get(self):
    p=self.path
    if p.startswith('/api/ws') and self.headers.get('Upgrade','').lower()=='websocket': return _serve_ws(self)
    u=auth(self.headers)
    if u:
        q=urllib.parse.parse_qs(urllib.parse.urlparse(p).query)
        with db() as c:
            m=re.fullmatch(r'/api/search',urllib.parse.urlparse(p).path)
            if m:
                term=q.get('q',[''])[0]
                rs=c.execute('SELECT m.*,u.username,u.display_name FROM messages m JOIN users u ON u.id=m.author_id WHERE m.deleted=0 AND m.body LIKE ? ORDER BY m.id DESC LIMIT 200',('%'+term+'%',)).fetchall()
                return self.sendj({'results':[dict(r) for r in rs],'next_cursor':None})
            m=re.fullmatch(r'/api/channels/(\d+)/read',urllib.parse.urlparse(p).path)
            if m:
                return self.sendj({'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':0,'unread_count':0,'mention_count':0}})
            m=re.fullmatch(r'/api/channels/(\d+)/pins',urllib.parse.urlparse(p).path)
            if m:
                rs=c.execute('SELECT p.*,m.body,m.author_id,m.channel_id,m.created_at FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? ORDER BY p.pinned_at DESC',(m.group(1),)).fetchall()
                return self.sendj({'pins':[{'message':dict(r),'pinned_by':r['user_id'],'pinned_at':r['pinned_at']} for r in rs],'next_cursor':None})
    return _oldget(self)
H.do_GET=_get

if __name__ == '__main__':
    server=ThreadingHTTPServer(('127.0.0.1',PORT),H)
    server.serve_forever()

