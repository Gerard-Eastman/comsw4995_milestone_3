import os, re, json, uuid, sqlite3, hashlib, secrets, base64, struct, socket, threading, mimetypes
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
DB='/app/huddle.db'
lock=threading.RLock(); clients=[]; irc_clients=[]
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row; return c
def init():
 with lock:
  c=db()
  c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT,avatar_url TEXT,status_text TEXT,status_emoji TEXT);
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT);
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
 CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
 CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,data BLOB,created_at TEXT);
 CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
 CREATE TABLE IF NOT EXISTS seq(channel_id INTEGER PRIMARY KEY,n INTEGER DEFAULT 0);'''); c.commit(); c.close()
def row_user(r):
 return {'id':r['id'],'username':r['username'],'display_name':r['display_name'] or r['username'],'timezone':r['timezone'] or 'UTC','avatar_url':r['avatar_url'] or '','status_text':r['status_text'] or '','status_emoji':r['status_emoji'] or ''}
def user_by_token(t):
 if not t:return None
 c=db(); r=c.execute('SELECT u.* FROM users u JOIN tokens t ON u.id=t.user_id WHERE t.token=?',(t,)).fetchone(); c.close(); return r
def emit(cid,kind,payload):
 with lock:
  c=db(); c.execute('INSERT OR IGNORE INTO seq(channel_id,n) VALUES(?,0)',(cid,)); c.execute('UPDATE seq SET n=n+1 WHERE channel_id=?',(cid,)); eid=c.execute('SELECT n FROM seq WHERE channel_id=?',(cid,)).fetchone()[0]; c.commit(); c.close()
 ev={'type':kind,'event_id':eid,'channel_id':cid}; ev.update(payload)
 dead=[]
 for x in clients:
  try:
   if cid in x[1]: ws_send(x[0],ev)
  except: dead.append(x)
 for x in dead:
  if x in clients: clients.remove(x)
 for x in irc_clients:
  try: x.send_event(ev)
  except: pass
 return eid
def msg_obj(r,c):
 u=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
 reactions=[]
 for q in c.execute('SELECT emoji,COUNT(*) n FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)):
  ids=[x[0] for x in c.execute('SELECT user_id FROM reactions WHERE message_id=? AND emoji=?',(r['id'],q['emoji']))]
  reactions.append({'emoji':q['emoji'],'count':q['n'],'user_ids':ids})
 replies=c.execute('SELECT COUNT(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0]
 mentions=[]
 for m in re.findall(r'(?<!\w)@([A-Za-z0-9_]+)',r['body']):
  z=c.execute('SELECT id FROM users WHERE username=?',(m,)).fetchone()
  if z and z[0]!=r['author_id'] and z[0] not in mentions: mentions.append(z[0])
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':row_user(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':replies,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':reactions,'mentions':mentions,'event_id':r['event_id']}
def json_body(h):
 n=int(h.headers.get('Content-Length','0')); return json.loads(h.rfile.read(n) or b'{}')
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*a): pass
 def sendj(self,code,o,headers=None):
  b=json.dumps(o).encode(); self.send_response(code); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Access-Control-Allow-Headers','*'); self.send_header('Access-Control-Allow-Methods','*')
  for k,v in (headers or {}).items(): self.send_header(k,v)
  self.end_headers(); self.wfile.write(b)
 def auth(self):
  x=self.headers.get('Authorization',''); return user_by_token(x[7:] if x.startswith('Bearer ') else None)
 def do_OPTIONS(self): self.sendj(200,{})
 def do_GET(self):
  p=urlparse(self.path); path=p.path; q=parse_qs(p.query)
  if path=='/api/health': return self.sendj(200,{'status':'ok','node_id':int(self.server.server_port)-8000})
  if path=='/': return self.html()
  if path.startswith('/api/ws'): return self.websocket()
  u=self.auth()
  if path=='/api/auth/me':
   return self.sendj(200,{'user':row_user(u)}) if u else self.sendj(401,{'error':'unauthorized'})
  if path.startswith('/api/users/'):
   try: uid=int(path.split('/')[3])
   except: uid=0
   c=db(); r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone(); c.close(); return self.sendj(200,{'user':row_user(r)}) if r else self.sendj(404,{'error':'not found'})
  if not u:return self.sendj(401,{'error':'unauthorized'})
  c=db()
  if path=='/api/workspaces':
   rs=c.execute('SELECT w.* FROM workspaces w JOIN members m ON w.id=m.workspace_id WHERE m.user_id=?',(u['id'],)).fetchall(); return self.sendj(200,{'workspaces':[dict(r) for r in rs]})
  m=re.match(r'/api/workspaces/([^/]+)$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.sendj(404,{'error':'not found'})
   cs=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall()
   rs=c.execute('SELECT channel_id,last_read FROM reads WHERE user_id=?',(u['id'],)).fetchall()
   return self.sendj(200,{'workspace':dict(w),'channels':[dict(x) for x in cs],'read_state':[dict(x) for x in rs]})
  m=re.match(r'/api/channels/(\d+)/messages$',path)
  if m:
   cid=int(m.group(1)); rs=c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL ORDER BY id DESC LIMIT 200',(cid,)).fetchall(); return self.sendj(200,{'messages':[msg_obj(x,c) for x in rs],'next_cursor':None})
  m=re.match(r'/api/messages/(\d+)/replies$',path)
  if m:
   rs=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(int(m.group(1)),)).fetchall(); return self.sendj(200,{'replies':[msg_obj(x,c) for x in rs],'next_cursor':None})
  m=re.match(r'/api/channels/(\d+)/pins',path)
  if m:
   rs=c.execute('SELECT p.*,m.*,p.user_id pinned_by FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? ORDER BY p.pinned_at DESC',(int(m.group(1)),)).fetchall(); return self.sendj(200,{'pins':[{'message':msg_obj(x,c),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rs],'next_cursor':None})
  if path=='/api/search':
   term=q.get('q',[''])[0]; rs=c.execute("SELECT * FROM messages WHERE deleted=0 AND body LIKE ? ORDER BY id DESC LIMIT 200",('%'+term+'%',)).fetchall(); return self.sendj(200,{'results':[msg_obj(x,c) for x in rs],'next_cursor':None})
  m=re.match(r'/api/files/(\d+)(/download)?',path)
  if m:
   r=c.execute('SELECT * FROM files WHERE id=?',(int(m.group(1)),)).fetchone()
   if not r:return self.sendj(404,{'error':'not found'})
   if m.group(2):
    self.send_response(200); self.send_header('Content-Type',r['content_type']); self.send_header('Content-Disposition','attachment; filename="'+r['filename']+'"'); self.send_header('Content-Length',str(r['size'])); self.end_headers(); self.wfile.write(r['data']); return
   return self.sendj(200,{'file':{k:r[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}})
  m=re.match(r'/api/channels/(\d+)/members$',path)
  if m:
   rs=c.execute('SELECT u.* FROM users u JOIN channel_members cm ON cm.user_id=u.id WHERE cm.channel_id=?',(int(m.group(1)),)).fetchall()
   return self.sendj(200,{'members':[row_user(x) for x in rs]})
  m=re.match(r'/api/workspaces/([^/]+)/members$',path)
  if m:
   rs=c.execute('SELECT m.user_id,m.role,u.username,u.display_name FROM members m JOIN workspaces w ON w.id=m.workspace_id JOIN users u ON u.id=m.user_id WHERE w.slug=?',(m.group(1),)).fetchall()
   return self.sendj(200,{'members':[dict(x) for x in rs]})
  m=re.match(r'/api/channels/(\d+)/read$',path)
  if m:
   cid=int(m.group(1)); z=c.execute('SELECT last_read FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone()
   last=z[0] if z else 0; unread=c.execute('SELECT COUNT(*) FROM messages WHERE channel_id=? AND id>? AND deleted=0',(cid,last)).fetchone()[0]
   return self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':unread,'mention_count':0}})
  return self.sendj(404,{'error':'not found'})
 def do_POST(self):
  path=urlparse(self.path).path; u=self.auth()
  if path=='/api/auth/register':
   b=json_body(self); un=b.get('username',''); pw=b.get('password','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return self.sendj(400,{'error':'invalid registration'})
   c=db()
   try:c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(un,hashlib.sha256(pw.encode()).hexdigest(),b.get('display_name') or un)); uid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; t=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?)',(t,uid)); c.commit(); r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone(); return self.sendj(201,{'user':row_user(r),'token':t})
   except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate'})
  if path=='/api/auth/login':
   b=json_body(self); c=db(); r=c.execute('SELECT * FROM users WHERE username=? AND password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
   if not r:return self.sendj(401,{'error':'invalid credentials'})
   t=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?)',(t,r['id'])); c.commit(); return self.sendj(200,{'user':row_user(r),'token':t})
  if not u:return self.sendj(401,{'error':'unauthorized'})
  b=json_body(self); c=db()
  if path=='/api/workspaces':
   if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')):return self.sendj(400,{'error':'invalid slug'})
   try:
    c.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode) VALUES(?,?,?,"open")',(b['slug'],b.get('name',b['slug']),u['id'])); wid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner')); c.execute('INSERT INTO channels(workspace_id,name) VALUES(?,"general")',(wid,)); cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,u['id'])); c.commit(); w=dict(c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()); return self.sendj(201,{'workspace':w,'general_channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
   except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate'})
  m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone(); role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w:return self.sendj(404,{'error':'not found'})
   if not role or role['role']=='guest' or (b.get('is_private') and role['role'] not in ('owner','admin')):return self.sendj(403,{'error':'forbidden'})
   if not re.fullmatch(r'[a-z0-9-]{1,32}',b.get('name','')):return self.sendj(400,{'error':'invalid name'})
   try:c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],b['name'],int(bool(b.get('is_private'))),b.get('topic',''))); cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,u['id'])); c.commit(); return self.sendj(201,{'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
   except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate'})
  m=re.match(r'/api/channels/(\d+)/join$',path)
  if m:
   cid=int(m.group(1)); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   if not ch:return self.sendj(404,{'error':'not found'})
   w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); mem=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   if not mem and w['join_mode']=='open' and not ch['is_private']:c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(w['id'],u['id'],'member'))
   elif not mem:return self.sendj(403,{'error':'forbidden'})
   c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(cid,u['id'])); c.commit(); return self.sendj(200,{'channel':dict(ch)})
  m=re.match(r'/api/channels/(\d+)/messages$',path)
  if m:
   cid=int(m.group(1)); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone(); mem=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone()
   if not ch:return self.sendj(404,{'error':'not found'})
   if ch['is_archived']:return self.sendj(423,{'error':'archived'})
   if not mem:return self.sendj(403,{'error':'not member'})
   body=b.get('body','')
   if not body.strip():return self.sendj(400,{'error':'empty body'})
   if body.startswith('/shrug'):body=(body[6:].strip()+' ¯\\\\_(ツ)_/¯').strip()
   c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,u['id'],body,b.get('parent_id'),now())); mid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.commit(); r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); eid=emit(cid,'message.reply' if r['parent_id'] else 'message.created',{'message':msg_obj(r,c)}); c.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,mid)); c.commit(); return self.sendj(201,{'message':msg_obj(c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(),c)})
  m=re.match(r'/api/messages/(\d+)/reactions$',path)
  if m:
   mid=int(m.group(1)); c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(mid,u['id'],b.get('emoji','😀'))); c.commit(); rs=c.execute('SELECT emoji,COUNT(*) n FROM reactions WHERE message_id=? GROUP BY emoji',(mid,)).fetchall(); return self.sendj(200,{'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[z[0] for z in c.execute('SELECT user_id FROM reactions WHERE message_id=? AND emoji=?',(mid,x['emoji']))]} for x in rs]})
  m=re.match(r'/api/messages/(\d+)/pin$',path)
  if m:
   c.execute('INSERT OR REPLACE INTO pins VALUES(?,?,?)',(int(m.group(1)),u['id'],now())); c.commit(); return self.sendj(200,{'pin':{'message_id':int(m.group(1)),'pinned_by':u['id'],'pinned_at':now()}})
  m=re.match(r'/api/dms$',path)
  if m:
   other=b.get('user_id'); a,bob=min(u['id'],other),max(u['id'],other); key=f'dm-{a}-{bob}'; w=c.execute('SELECT id FROM workspaces WHERE slug=?',(key,)).fetchone()
   if not w:
    c.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode) VALUES(?,?,?,"open")',(key,key,u['id'])); wid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'member')); c.execute('INSERT INTO members VALUES(?,?,?)',(wid,other,'member')); c.execute('INSERT INTO channels(workspace_id,name,is_dm) VALUES(?,"direct",1)',(wid,)); cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,u['id'])); c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,other)); c.commit()
   else: cid=c.execute('SELECT id FROM channels WHERE workspace_id=?',(w['id'],)).fetchone()[0]
   return self.sendj(200,{'channel_id':cid})
  m=re.match(r'/api/channels/(\d+)/(archive|unarchive)$',path)
  if m:
   cid=int(m.group(1)); val=1 if m.group(2)=='archive' else 0
   ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone() if ch else None
   if not ch:return self.sendj(404,{'error':'not found'})
   if w['owner_id']!=u['id']:return self.sendj(403,{'error':'forbidden'})
   c.execute('UPDATE channels SET is_archived=? WHERE id=?',(val,cid));c.commit()
   return self.sendj(200,{'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
  m=re.match(r'/api/channels/(\d+)/read$',path)
  if m:
   cid=int(m.group(1)); b=json_body(self); last=int(b.get('last_read_event_id',0))
   old=c.execute('SELECT last_read FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone()
   if old:last=max(last,old[0])
   c.execute('INSERT OR REPLACE INTO reads VALUES(?,?,?)',(u['id'],cid,last));c.commit()
   return self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':0,'mention_count':0}})
  return self.sendj(404,{'error':'not found'})
 def do_PATCH(self):
  u=self.auth()
  if not u:return self.sendj(401,{'error':'unauthorized'})
  p=urlparse(self.path).path;b=json_body(self);c=db()
  if p=='/api/users/me':
   allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}; vals={k:v for k,v in b.items() if k in allowed}; c.execute('UPDATE users SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',(*vals.values(),u['id'])) if vals else None;c.commit();return self.sendj(200,{'user':row_user(c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone())})
  m=re.match(r'/api/messages/(\d+)$',p)
  if m:
   r=c.execute('SELECT * FROM messages WHERE id=?',(int(m.group(1)),)).fetchone()
   if not r:return self.sendj(404,{'error':'not found'})
   if r['author_id']!=u['id']:return self.sendj(403,{'error':'forbidden'})
   c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b.get('body',''),now(),r['id']));c.commit();return self.sendj(200,{'message':msg_obj(c.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone(),c)})
  m=re.match(r'/api/channels/(\d+)$',p)
  if m:
   c.execute('UPDATE channels SET topic=? WHERE id=?',(b.get('topic',''),int(m.group(1))));c.commit();return self.sendj(200,{'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(int(m.group(1)),)).fetchone())})
  return self.sendj(404,{'error':'not found'})
 def do_DELETE(self):
  u=self.auth();p=urlparse(self.path).path
  if not u:return self.sendj(401,{'error':'unauthorized'})
  c=db();m=re.match(r'/api/messages/(\d+)$',p)
  if m:c.execute('UPDATE messages SET deleted=1 WHERE id=?',(int(m.group(1)),));c.commit();return self.sendj(200,{'deleted':True})
  m=re.match(r'/api/messages/(\d+)/reactions/(.+)$',p)
  if m:c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(int(m.group(1)),u['id'],m.group(2)));c.commit();return self.sendj(200,{'reactions':[]})
  return self.sendj(404,{'error':'not found'})
 def html(self):
  s='''<!doctype html><html><head><meta name="viewport" content="width=device-width"><title>Huddle</title><style>
body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff;cursor:pointer}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}.app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:25px;overflow:auto}.row{padding:12px;border-bottom:1px solid #eee}.muted{color:#777}.channel{padding:8px;cursor:pointer}.channel:hover{background:#572057}.modal{max-width:420px;margin:80px auto;padding:25px;box-shadow:0 2px 15px #999}input,textarea{padding:10px;margin:5px 0;width:90%}</style></head><body><div id="root"></div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),me,ws,cur,channels=[];
const $=x=>document.querySelector(x), api=async(p,o={})=>{o.headers=Object.assign({'Content-Type':'application/json'},o.headers||{},token?{Authorization:'Bearer '+token}:{});let r=await fetch(A+p,o);let j=await r.json();if(!r.ok)throw Error(j.error||'Error');return j};
function auth(){document.querySelector('#root').innerHTML=`<div class=modal><h1>Huddle</h1><form data-testid=auth-form><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="Display name"><button data-testid=auth-submit data-button-role=primary class=primary>Sign in</button></form><p id=err></p><button data-testid=auth-toggle class=secondary>Toggle register</button></div>`;let reg=false;$('#auth-toggle').onclick=()=>{reg=!reg;$('#auth-submit').textContent=reg?'Sign up':'Sign in'};$('.modal form').onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target));try{let j=await api(reg?'/auth/register':'/auth/login',{method:'POST',body:JSON.stringify(b)});token=j.token;localStorage.setItem('huddle.token',token);load()}catch(x){$('#err').textContent=x.message}}}
async function load(){try{me=(await api('/auth/me')).user}catch(e){return auth()}let w=(await api('/workspaces')).workspaces;if(!w.length){document.querySelector('#root').innerHTML='<div class=modal><h2>Create workspace</h2><form data-testid=workspace-create-form><input name=slug placeholder=workspace-slug><input name=name placeholder=Workspace name><button data-testid=workspace-general-submit data-button-role=primary class=primary>Create</button></form></div>';$('.modal form').onsubmit=async e=>{e.preventDefault();await api('/workspaces',{method:'POST',body:JSON.stringify(Object.fromEntries(new FormData(e.target)))});load()};return}cur=w[0];channels=(await api('/workspaces/'+cur.slug)).channels;render()}
async function render(){document.querySelector('#root').innerHTML=`<div class=app><aside class=side><h2 data-testid=workspace-header>${cur.name}</h2><div data-testid=current-user>${me.display_name}</div><button data-testid=logout-btn data-button-role=danger class=danger id=logout>Logout</button><h3>Channels</h3><div data-testid=channel-list>${channels.map(x=>`<div class=channel data-testid=channel-entry data-channel-id="${x.id}" data-channel-name="${x.name}" onclick="opench(${x.id})"># ${x.name}</div>`).join('')}</div><button data-testid=new-channel-btn data-button-role=secondary class=secondary onclick="newch()">New channel</button></aside><main class=main><h2 data-testid=channel-title>Select a channel</h2><div data-testid=channel-topic></div><div data-testid=message-list id=msgs></div><form id=send><input data-testid=message-input name=body autocomplete=off placeholder="Message"><button data-testid=send-btn data-button-role=primary class=primary>Send</button></form></main></div>`;$('#logout').onclick=()=>{localStorage.removeItem('huddle.token');auth()};if(channels[0])opench(channels[0].id)}
async function opench(id){let ch=channels.find(x=>x.id==id);curch=ch;$('#channel-title').textContent='# '+ch.name;$('#channel-topic').textContent=ch.topic||' ';let j=await api('/channels/'+id+'/messages');$('#msgs').innerHTML=j.messages.reverse().map(msg).join('')||'<p class=muted>Nothing here yet — start the conversation.</p>';$('#send').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);try{await api('/channels/'+id+'/messages',{method:'POST',body:JSON.stringify(Object.fromEntries(f))});e.target.reset();opench(id)}catch(x){alert(x.message)}}}
function msg(x){return `<div class=row data-testid=message><b>${x.author.display_name}</b> <span class=muted>${new Date(x.created_at).toLocaleString()}</span><div data-testid=message-body>${x.body}${x.edited_at?' (edited)':''}</div><button data-testid=reaction-button onclick="react(${x.id})">😀</button>${x.reactions.map(r=>`<span data-testid=reaction-chip>${r.emoji} ${r.count}</span>`).join('')}<button data-testid=open-thread-btn onclick="thread(${x.id})">${x.reply_count} replies</button></div>`}
async function react(id){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:'😀'})});opench(curch.id)}
async function thread(id){let x=prompt('Reply');if(x)await api('/channels/'+curch.id+'/messages',{method:'POST',body:JSON.stringify({body:x,parent_id:id})});opench(curch.id)}
function newch(){let n=prompt('Channel name');if(n)api('/workspaces/'+cur.slug+'/channels',{method:'POST',body:JSON.stringify({name:n})}).then(load).catch(e=>alert(e.message))}
load();</script></body></html>'''
  b=s.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
 def websocket(self):
  key=self.headers.get('Sec-WebSocket-Key')
  if not key:return self.sendj(400,{'error':'websocket'})
  t=parse_qs(urlparse(self.path).query).get('token',[''])[0];u=user_by_token(t)
  if not u:return self.sendj(401,{'error':'unauthorized'})
  self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',base64.b64encode(__import__('hashlib').sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode());self.end_headers()
  self.connection.settimeout(60); subs=set(); clients.append((self.connection,subs))
  try:
   while True:
    h=self.connection.recv(2)
    if not h:break
    n=h[1]&127
    if n==126:n=struct.unpack('>H',self.connection.recv(2))[0]
    mask=self.connection.recv(4); data=self.connection.recv(n); data=bytes(data[i]^mask[i%4] for i in range(n)); z=json.loads(data)
    if z.get('type')=='subscribe': subs.add(int(z['channel_id']));ws_send(self.connection,{'type':'subscribed','channel_id':int(z['channel_id']),'head_event_id':db().execute('SELECT COALESCE(n,0) FROM seq WHERE channel_id=?',(int(z['channel_id']),)).fetchone()[0]})
  except: pass
  finally:
   try:clients.remove((self.connection,subs))
   except:pass
def ws_send(s,o):
 b=json.dumps(o).encode(); n=len(b); h=bytes([0x81,n]) if n<126 else bytes([0x81,126])+struct.pack('>H',n);s.sendall(h+b)

class IRCClient:
 def __init__(self,conn):
  self.conn=conn; self.buf=''; self.user=None; self.nick=None; self.channels=set()
 def send(self,line):
  self.conn.sendall((line+'\r\n').encode())
 def send_event(self,ev):
  if ev.get('type') not in ('message.created','message.reply'): return
  c=db(); r=c.execute('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(ev['channel_id'],)).fetchone()
  if not r:return
  target='#'+r['slug']+'/'+r['name']; body=ev.get('message',{}).get('body',''); nick=self.nick or 'huddle'
  if target in self.channels:self.send(':'+nick+'!user@localhost PRIVMSG '+target+' :'+body)
 def handle(self,line):
  a=line.split(' ',2); cmd=a[0].upper()
  if cmd=='PASS':
   self.user=user_by_token(a[1] if len(a)>1 else '')
   if not self.user:self.send(':huddle 464 * :Password incorrect')
  elif cmd=='NICK':
   n=a[1] if len(a)>1 else ''
   if any(x.nick==n for x in irc_clients if x is not self):self.send(':huddle 433 * '+n+' :Nickname in use')
   else:self.nick=n
  elif cmd=='USER' and self.nick and self.user:
   self.send(':huddle 001 '+self.nick+' :Welcome to Huddle'); self.send(':huddle 002 '+self.nick+' :Your host is huddle'); self.send(':huddle 003 '+self.nick+' :This server was created now'); self.send(':huddle 004 '+self.nick+' huddle 1 1'); self.send(':huddle 005 '+self.nick+' CHANTYPES=# :are supported'); self.send(':huddle 422 '+self.nick+' :MOTD File is missing')
  elif cmd=='PING':self.send('PONG '+(a[1] if len(a)>1 else ':huddle'))
  elif cmd=='QUIT':raise EOFError
  elif cmd=='JOIN' and len(a)>1:
   target=a[1]; c=db(); r=c.execute('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE "#"+w.slug+"/"+c.name=?',(target,)).fetchone()
   if not r:self.send(':huddle 403 '+self.nick+' '+target+' :No such channel');return
   self.channels.add(target); self.send(':'+self.nick+'!user@localhost JOIN '+target)
   names=' '.join(x[0] for x in c.execute('SELECT u.username FROM users u JOIN channel_members cm ON cm.user_id=u.id WHERE cm.channel_id=?',(r['id'],)))
   self.send(':huddle 353 '+self.nick+' = '+target+' :'+names);self.send(':huddle 366 '+self.nick+' '+target+' :End of NAMES list')
  elif cmd=='NAMES' and len(a)>1:
   self.handle('JOIN '+a[1])
  elif cmd=='PRIVMSG' and len(a)>2 and self.user:
   target=a[1]; body=a[2][1:] if a[2].startswith(':') else a[2]; c=db(); r=c.execute('SELECT c.* FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE "#"+w.slug+"/"+c.name=?',(target,)).fetchone()
   if r:
    c.execute('INSERT INTO messages(channel_id,author_id,body,created_at) VALUES(?,?,?,?)',(r['id'],self.user['id'],body,now())); mid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.commit(); mr=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); eid=emit(r['id'],'message.created',{'message':msg_obj(mr,c)});c.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,mid));c.commit()
  else:
   self.send(':huddle 421 '+(self.nick or '*')+' '+cmd+' :Unknown command')
def irc_server():
 s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
 while True:
  conn,_=s.accept(); x=IRCClient(conn);irc_clients.append(x)
  def run(x=x):
   try:
    while True:
     z=x.conn.recv(4096)
     if not z:break
     for line in z.decode(errors='ignore').splitlines():x.handle(line.strip())
   except:pass
   finally:
    if x in irc_clients:irc_clients.remove(x)
    try:x.conn.close()
    except:pass
  threading.Thread(target=run,daemon=True).start()

if __name__=='__main__':
 init(); port=int(os.environ.get('PORT','8000'))
 if port==8000: threading.Thread(target=irc_server,daemon=True).start()
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
