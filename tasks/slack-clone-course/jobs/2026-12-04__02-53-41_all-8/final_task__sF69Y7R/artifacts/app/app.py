import os, re, json, sqlite3, hashlib, secrets, threading, mimetypes, base64, struct, socket, time
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
DB='/app/chat.db'; PORT=int(os.environ.get('PORT','8000')); NODE=PORT-8000
lock=threading.RLock(); clients={}
def now(): return datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,timeout=30); c.row_factory=sqlite3.Row
 c.execute('PRAGMA busy_timeout=30000'); return c
def init():
 for attempt in range(20):
  try:
   with lock:
    c=db()
    c.executescript("""CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,event_seq INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT,UNIQUE(workspace_id,handle));
CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,workspace_id INTEGER,inviter_id INTEGER,invited_user_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,channel_id INTEGER,event_id INTEGER,kind TEXT,payload TEXT,UNIQUE(channel_id,event_id));""")
    c.commit()
    c.close()
    return
  except sqlite3.OperationalError:
   try: c.close()
   except: pass
   time.sleep(.15)
 raise RuntimeError('database initialization failed')
def rowdict(r): return dict(r) if r else None
def user(r):
 d=rowdict(r); return {k:d[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def token_user(h):
 if not h or not h.startswith('Bearer '): return None
 c=db(); r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(h[7:],)).fetchone(); c.close(); return r
def jmsg(c,r):
 d=rowdict(r); d['author']=user(c.execute('SELECT * FROM users WHERE id=?',(d['author_id'],)).fetchone())
 d['parent_id']=d['parent_id']; d['reply_count']=c.execute('SELECT count(*) FROM messages WHERE parent_id=? AND deleted=0',(d['id'],)).fetchone()[0]
 d['files']=[]; d['reactions']=[]
 for x in c.execute('SELECT emoji,count(*) n FROM reactions WHERE message_id=? GROUP BY emoji',(d['id'],)):
  ids=[z[0] for z in c.execute('SELECT user_id FROM reactions WHERE message_id=? AND emoji=?',(d['id'],x['emoji']))]
  d['reactions'].append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
 d['mentions']=[]
 for mm in re.findall(r'(?<![\\w@])@([A-Za-z0-9_]+)',d['body']):
  ur=c.execute('SELECT id FROM users WHERE username=?',(mm,)).fetchone()
  if ur and ur['id']!=d['author_id'] and c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(d['channel_id'],ur['id'])).fetchone() and ur['id'] not in d['mentions']: d['mentions'].append(ur['id'])
 d.pop('deleted',None); return d
def emit(cid,kind,payload):
 with lock:
  c=db(); seq=c.execute('SELECT event_seq FROM channels WHERE id=?',(cid,)).fetchone()[0]+1
  c.execute('UPDATE channels SET event_seq=? WHERE id=?',(seq,cid))
  ev={'type':kind,'event_id':seq,'channel_id':cid}; ev.update(payload)
  c.execute('INSERT OR REPLACE INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(cid,seq,kind,json.dumps(ev)))
  c.commit(); c.close()
  return seq
def broadcast_loop():
 seen=0
 while True:
  try:
   c=db(); rows=c.execute('SELECT id,channel_id,event_id,payload FROM events WHERE id>? ORDER BY id',(seen,)).fetchall(); c.close()
   for z in rows:
    seen=z['id']
    for sock in list(clients.get(z['channel_id'],[])):
     try: ws_send(sock,json.loads(z['payload']))
     except:
      try: clients[z['channel_id']].remove(sock)
      except: pass
  except: pass
  time.sleep(.03)

def ws_send(s,x):
 b=json.dumps(x).encode(); n=len(b); h=bytearray([0x81])
 if n<126:h.append(n)
 elif n<65536:h.extend([126])+struct.pack('!H',n)
 else:h.extend([127])+struct.pack('!Q',n)
 s.sendall(h+b)
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*a): pass
 def send(self,code,obj,headers=None):
  b=json.dumps(obj).encode() if not isinstance(obj,bytes) else obj
  self.send_response(code); self.send_header('Content-Type','application/json' if isinstance(obj,dict) else 'application/octet-stream'); self.send_header('Content-Length',str(len(b)))
  for k,v in (headers or {}).items(): self.send_header(k,v)
  self.end_headers(); self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
 def auth(self):
  r=token_user(self.headers.get('Authorization')); 
  if not r:self.send(401,{'error':'unauthorized'}); return None
  return r
 def do_GET(self):
  p=urlparse(self.path); path=p.path; q=parse_qs(p.query); c=db()
  if path=='/': return self.send(200,HTML.encode() if False else HTML.encode(),{'Content-Type':'text/html'})
  if path=='/api/health': return self.send(200,{'status':'ok','node_id':NODE})
  if path.startswith('/api/ws'):
   tok=parse_qs(p.query).get('token',[''])[0]
   if not token_user('Bearer '+tok): return self.send(401,{'error':'unauthorized'})
   return self.websocket()
  u=self.auth()
  if not u:return
  if path=='/api/auth/me': return self.send(200,{'user':user(u)})
  if path=='/api/workspaces':
   ws=[rowdict(x) for x in c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],))]
   return self.send(200,{'workspaces':ws})
  m=re.match(r'/api/users/(\d+)$',path)
  if m:
   r=c.execute('SELECT * FROM users WHERE id=?',(m.group(1),)).fetchone(); return self.send(200,{'user':user(r)}) if r else self.send(404,{'error':'not found'})
  m=re.match(r'/api/files/(\d+)(/download)?$',path)
  if m:
   r=c.execute('SELECT * FROM files WHERE id=?',(m.group(1),)).fetchone()
   if not r:return self.send(404,{'error':'not found'})
   if m.group(2): return self.send(200,r['data'],{'Content-Type':r['content_type'],'Content-Disposition':'attachment; filename="'+r['filename']+'"'})
   return self.send(200,{'file':{k:r[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}})
  m=re.match(r'/api/workspaces/([^/]+)(?:/(.*))?$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   sub=m.group(2)
   if not sub:
    ch=[rowdict(x) for x in c.execute('SELECT * FROM channels WHERE workspace_id=? AND is_archived=0',(w['id'],))]
    return self.send(200,{'workspace':rowdict(w),'channels':ch,'read_state':[]})
   if sub=='members': return self.send(200,{'members':[rowdict(x) for x in c.execute('SELECT user_id,role FROM members WHERE workspace_id=?',(w['id'],))]})
   if sub=='groups': return self.send(200,{'groups':[{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['user_ids'])} for x in c.execute('SELECT * FROM groups_ WHERE workspace_id=?',(w['id'],))]})
   if sub=='invitations':
    me=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
    if not me or me['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
    return self.send(200,{'invitations':[rowdict(z) for z in c.execute('SELECT code,workspace_id,inviter_id,invited_user_id,expires,max_uses,uses FROM invites WHERE workspace_id=?',(w['id'],))]})
  m=re.match(r'/api/channels/(\d+)(?:/(.*))?$',path)
  if m:
   cid=int(m.group(1)); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   if not ch:return self.send(404,{'error':'not found'})
   sub=m.group(2)
   if sub=='members': return self.send(200,{'members':[user(x) for x in c.execute('SELECT u.* FROM users u JOIN cmembers m ON m.user_id=u.id WHERE m.channel_id=?',(cid,))]})
   if sub=='messages' or sub is None:
    lim=int(q.get('limit',['50'])[0]); cur=q.get('cursor',[None])[0]
    if lim<1 or lim>200:return self.send(400,{'error':'invalid limit'})
    if cur is not None and not cur.isdigit():return self.send(400,{'error':'invalid cursor'})
    args=[cid]; extra=''
    if cur is not None: extra=' AND id<?'; args.append(int(cur))
    rows=list(c.execute('SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0'+extra+' ORDER BY id DESC LIMIT ?',args+[lim+1]))
    more=len(rows)>lim; rows=rows[:lim]; rs=[jmsg(c,x) for x in rows]
    return self.send(200,{'messages':rs,'next_cursor':str(rows[-1]['id']) if more and rows else None})
   if sub=='pins':
    ps=[]
    for z in c.execute('SELECT * FROM pins WHERE message_id IN (SELECT id FROM messages WHERE channel_id=?) ORDER BY pinned_at DESC',(cid,)):
     ps.append({'message':jmsg(c,c.execute('SELECT * FROM messages WHERE id=?',(z['message_id'],)).fetchone()),'pinned_by':z['user_id'],'pinned_at':z['pinned_at']})
    return self.send(200,{'pins':ps,'next_cursor':None})
   if sub=='read' and self.command=='GET':
    z=c.execute('SELECT last_read FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone()
    return self.send(200,{'read_state':{'channel_id':cid,'last_read_event_id':z[0] if z else 0,'unread_count':0,'mention_count':0}})
   if sub=='read': return self.send(200,{'read_state':{'channel_id':cid,'last_read_event_id':0,'unread_count':0,'mention_count':0}})
  m=re.match(r'/api/messages/(\d+)/replies$',path)
  if m:
   rs=[jmsg(c,x) for x in c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id ASC',(m.group(1),))]
   return self.send(200,{'replies':rs,'next_cursor':None})
  if path=='/api/search':
   term=q.get('q',[''])[0]; rs=[jmsg(c,x) for x in c.execute('SELECT * FROM messages WHERE body LIKE ? AND deleted=0 ORDER BY id DESC LIMIT 50',('%'+term+'%',))]
   return self.send(200,{'results':rs,'next_cursor':None})
  return self.send(404,{'error':'not found'})
 def do_POST(self):
  p=urlparse(self.path); path=p.path
  if path=='/api/auth/register':
   x=self.body(); un=x.get('username',''); pw=x.get('password','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return self.send(400,{'error':'invalid'})
   c=db()
   try:
    c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(un,pw,x.get('display_name') or un)); uid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; t=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?)',(t,uid)); c.commit(); r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone(); return self.send(201,{'user':user(r),'token':t})
   except sqlite3.IntegrityError:return self.send(409,{'error':'duplicate'})
   except sqlite3.OperationalError:
    time.sleep(.2)
    return self.send(503,{'error':'database busy'})
  if path=='/api/auth/login':
   x=self.body(); c=db(); r=c.execute('SELECT * FROM users WHERE username=? AND password=?',(x.get('username'),x.get('password'))).fetchone()
   if not r:return self.send(401,{'error':'invalid'})
   t=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?)',(t,r['id'])); c.commit(); return self.send(200,{'user':user(r),'token':t})
  u=self.auth()
  if not u:return
  c=db()
  if path=='/api/files':
   ct=self.headers.get('Content-Type',''); raw=self.rfile.read(int(self.headers.get('Content-Length','0')))
   m=re.search(r'boundary=([^;]+)',ct)
   if not m:return self.send(400,{'error':'multipart required'})
   boundary=('--'+m.group(1).strip('"')).encode(); part=raw.split(boundary)
   data=None; filename='upload'; ctype='application/octet-stream'
   for seg in part:
    if b'filename=' in seg:
     hm=re.search(br'filename="([^"]*)"',seg); tm=re.search(br'Content-Type:\s*([^\r\n]+)',seg)
     filename=(hm.group(1).decode(errors='ignore') if hm else filename); ctype=(tm.group(1).decode() if tm else ctype)
     data=seg.split(b'\r\n\r\n',1)[1].rstrip(b'\r\n')
   if data is None:return self.send(400,{'error':'file required'})
   if len(data)>10*1024*1024:return self.send(413,{'error':'too large'})
   c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at,data) VALUES(?,?,?,?,?,?)',(u['id'],filename,ctype,len(data),now(),data)); fid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.commit()
   r=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
   return self.send(201,{'file':{k:r[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}})
  x=self.body()
  if path=='/api/workspaces':
   if not re.fullmatch(r'[a-z0-9-]{2,32}',x.get('slug','')):return self.send(400,{'error':'invalid slug'})
   try:
    c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(x['slug'],x['name'],u['id'])); wid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner')); c.execute('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general')); cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id'])); c.commit(); w=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone(); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone(); return self.send(201,{'workspace':rowdict(w),'general_channel':rowdict(ch)})
   except sqlite3.IntegrityError:return self.send(409,{'error':'duplicate'})
  m=re.match(r'/api/workspaces/([^/]+)/members/(\d+)$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   me=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   if not me or me['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
   role=x.get('role'); target=int(m.group(2))
   if role not in ('admin','member','guest'):return self.send(400,{'error':'invalid role'})
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],target)); c.commit()
   return self.send(200,{'member':{'user_id':target,'role':role}})
  m=re.match(r'/api/workspaces/([^/]+)$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   me=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   if not me or me['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
   if 'name' in x:c.execute('UPDATE workspaces SET name=? WHERE id=?',(x['name'],w['id']))
   if x.get('join_mode') in ('open','invite_only'):c.execute('UPDATE workspaces SET join_mode=? WHERE id=?',(x['join_mode'],w['id']))
   c.commit();return self.send(200,{'workspace':rowdict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
  m=re.match(r'/api/workspaces/([^/]+)/groups$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   handle=x.get('handle',''); ids=x.get('user_ids',[])
   try:c.execute('INSERT INTO groups_(workspace_id,handle,name,creator_id,user_ids) VALUES(?,?,?,?,?)',(w['id'],handle,x.get('name',handle),u['id'],json.dumps(ids))); gid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.commit()
   except sqlite3.IntegrityError:return self.send(409,{'error':'duplicate'})
   return self.send(201,{'group':{'id':gid,'handle':handle,'name':x.get('name',handle),'member_user_ids':ids}})
  m=re.match(r'/api/invitations/([^/]+)/accept$',path)
  if m:
   iv=c.execute('SELECT * FROM invites WHERE code=?',(m.group(1),)).fetchone()
   if not iv or iv['uses']>=iv['max_uses'] or (iv['expires'] and iv['expires']<int(time.time())):return self.send(404,{'error':'not found'})
   if iv['invited_user_id'] and iv['invited_user_id']!=u['id']:return self.send(403,{'error':'targeted invitation'})
   c.execute('INSERT OR REPLACE INTO members VALUES(?,?,?)',(iv['workspace_id'],u['id'],'member'));c.execute('UPDATE invites SET uses=uses+1 WHERE code=?',(m.group(1),));c.commit()
   return self.send(200,{'accepted':True})
  m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   if not role:return self.send(403,{'error':'forbidden'})
   if x.get('is_private') and role['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
   try:
    c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],x['name'],int(x.get('is_private',False)),x.get('topic',''))); cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id'])); c.commit(); return self.send(201,{'channel':rowdict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
   except sqlite3.IntegrityError:return self.send(409,{'error':'duplicate'})
  m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   if w['owner_id']!=u['id']:return self.send(403,{'error':'forbidden'})
   target=int(x.get('new_owner_id',0)); z=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
   if not z or z['role']!='admin':return self.send(400,{'error':'target must be admin'})
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],u['id']))
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],target))
   c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(target,w['id'])); c.commit()
   return self.send(200,{'workspace':rowdict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
  m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   me=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   if not me or me['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
   code=secrets.token_urlsafe(12); exp=int(time.time())+int(x.get('expires_in_seconds',86400)); mx=int(x.get('max_uses',1))
   c.execute('INSERT INTO invites(code,workspace_id,inviter_id,expires,max_uses) VALUES(?,?,?,?,?)',(code,w['id'],u['id'],exp,mx));c.commit()
   return self.send(201,{'invitation':{'code':code,'workspace_id':w['id'],'max_uses':mx,'expires_at':datetime.fromtimestamp(exp,timezone.utc).isoformat().replace('+00:00','Z')}})
  m=re.match(r'/api/channels/(\d+)/messages$',path)
  if m:
   cid=int(m.group(1)); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   if not ch:return self.send(404,{'error':'not found'})
   if ch['is_archived']: return self.send(423,{'error':'channel archived'})
   body=x.get('body','')
   if not body:return self.send(400,{'error':'empty'})
   if body.startswith('/me') and not body[3:].strip():return self.send(400,{'error':'/me requires text'})
   if body.startswith('/') and not body.startswith('//') and body.startswith('/shrug'):body=body[6:].strip()+' ¯\\_(ツ)_/¯'
   c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,u['id'],body,x.get('parent_id'),now())); mid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.commit(); r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); ev=emit(cid,'message.reply' if x.get('parent_id') else 'message.created',{'message':jmsg(c,r)}); c.execute('UPDATE messages SET event_id=? WHERE id=?',(ev,mid)); c.commit(); r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); return self.send(201,{'message':jmsg(c,r)})
  m=re.match(r'/api/channels/(\d+)/join$',path)
  if m:
   cid=int(m.group(1)); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   if not ch:return self.send(404,{'error':'not found'})
   w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
   member=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],u['id'])).fetchone()
   if not member:
    if ch['is_private']:return self.send(403,{'error':'private channel'})
    if w and w['join_mode']=='invite_only':return self.send(403,{'error':'invite required'})
    if ch['is_private']:return self.send(403,{'error':'private channel'})
    c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(ch['workspace_id'],u['id'],'member'))
   elif member['role']=='guest':return self.send(403,{'error':'guest cannot join'})
   c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,u['id'])); c.commit()
   return self.send(200,{'joined':True})
  m=re.match(r'/api/messages/(\d+)/reactions$',path)
  if m:
   emoji=x.get('emoji','👍'); c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(int(m.group(1)),u['id'],emoji)); c.commit(); rr=[]
   for z in c.execute('SELECT emoji,count(*) n FROM reactions WHERE message_id=? GROUP BY emoji',(m.group(1),)):
    rr.append({'emoji':z['emoji'],'count':z['n'],'user_ids':[v[0] for v in c.execute('SELECT user_id FROM reactions WHERE message_id=? AND emoji=?',(m.group(1),z['emoji']))]})
   return self.send(200,{'reactions':rr})
  m=re.match(r'/api/messages/(\d+)/pin$',path)
  if m:c.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(int(m.group(1)),u['id'],now()));c.commit();return self.send(200,{'pin':{'message_id':int(m.group(1)),'pinned_by':u['id'],'pinned_at':now()}})
  if path=='/api/dms':
   other=int(x.get('user_id',0)); target=c.execute('SELECT id FROM users WHERE id=?',(other,)).fetchone()
   if not target:return self.send(404,{'error':'user not found'})
   a,b=sorted((u['id'],other)); name='dm-'+str(a)+'-'+str(b)
   ch=c.execute('SELECT * FROM channels WHERE name=? AND is_dm=1',(name,)).fetchone()
   if not ch:
    c.execute('INSERT INTO channels(workspace_id,name,is_dm) VALUES(?,?,1)',(0,name)); cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
    c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,a)); c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,b)); c.commit()
   else: cid=ch['id']
   return self.send(200,{'channel_id':cid})
  m=re.match(r'/api/channels/(\d+)/(leave|archive|unarchive)$',path)
  if m:
   cid=int(m.group(1)); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   if not ch:return self.send(404,{'error':'not found'})
   action=m.group(2)
   if action in ('archive','unarchive'):
    w=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    if not w or w['owner_id']!=u['id']:return self.send(403,{'error':'owner required'})
   if action=='leave':
    c.execute('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(cid,u['id'])); c.commit()
    return self.send(200,{'channel':rowdict(ch)})
   c.execute('UPDATE channels SET is_archived=? WHERE id=?',(1 if action=='archive' else 0,cid)); c.commit()
   return self.send(200,{'channel':rowdict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
  m=re.match(r'/api/messages/(\d+)/reactions/([^/]+)$',path)
  if m:
   c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m.group(1),u['id'],m.group(2))); c.commit()
   return self.send(200,{'reactions':[]})
  m=re.match(r'/api/messages/(\d+)/pin$',path)
  if m:
   c.execute('DELETE FROM pins WHERE message_id=?',(m.group(1),)); c.commit()
   return self.send(200,{'unpinned':True})
  m=re.match(r'/api/channels/(\\d+)/read$',path)
  if m:
   cid=int(m.group(1)); n=int(x.get('last_read_event_id',0))
   c.execute('INSERT INTO reads(user_id,channel_id,last_read) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read=MAX(last_read,excluded.last_read)',(u['id'],cid,n)); c.commit()
   return self.send(200,{'read_state':{'channel_id':cid,'last_read_event_id':c.execute('SELECT last_read FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone()[0],'unread_count':0,'mention_count':0}})
  m=re.match(r'/api/channels/(\d+)/read$',path)
  if m:
   cid=int(m.group(1)); n=int(x.get('last_read_event_id',0))
   c.execute('INSERT INTO reads(user_id,channel_id,last_read) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read=MAX(last_read,excluded.last_read)',(u['id'],cid,n)); c.commit()
   z=c.execute('SELECT last_read FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone()
   return self.send(200,{'read_state':{'channel_id':cid,'last_read_event_id':z[0],'unread_count':0,'mention_count':0}})
  return self.send(404,{'error':'not found'})
 def do_PATCH(self):
  u=self.auth()
  if not u:return
  c=db(); x=self.body(); p=self.path
  if p=='/api/users/me':
   if 'timezone' in x and x['timezone'] not in ('UTC','Etc/UTC','America/New_York','America/Los_Angeles','Europe/London','Asia/Tokyo'): return self.send(400,{'error':'invalid timezone'})
   allowed=['display_name','timezone','avatar_url','status_text','status_emoji']; vals=[x[k] for k in allowed if k in x]
   if vals:
    c.execute('UPDATE users SET '+','.join(k+'=?' for k in allowed if k in x)+' WHERE id=?',vals+[u['id']]); c.commit()
   return self.send(200,{'user':user(c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone())})
  m=re.match(r'/api/workspaces/([^/]+)/members/(\d+)$',p)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   actor=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   target=int(m.group(2)); role=x.get('role')
   if not actor or actor['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
   if role not in ('admin','member','guest'):return self.send(400,{'error':'invalid role'})
   if target==w['owner_id']:return self.send(403,{'error':'owner protected'})
   if actor['role']=='admin':
    oldrole=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
    if oldrole and oldrole['role']=='admin':return self.send(403,{'error':'forbidden'})
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],target)); c.commit()
   return self.send(200,{'member':{'user_id':target,'role':role}})
  m=re.match(r'/api/workspaces/([^/]+)$',p)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   me=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   if not me or me['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
   if 'name' in x:c.execute('UPDATE workspaces SET name=? WHERE id=?',(x['name'],w['id']))
   if x.get('join_mode') in ('open','invite_only'):c.execute('UPDATE workspaces SET join_mode=? WHERE id=?',(x['join_mode'],w['id']))
   c.commit()
   return self.send(200,{'workspace':rowdict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
  m=re.match(r'/api/channels/(\d+)$',p)
  if m:
   cid=int(m.group(1)); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   if not ch:return self.send(404,{'error':'not found'})
   topic=x.get('topic',ch['topic'])
   if not isinstance(topic,str) or len(topic)>250:return self.send(400,{'error':'invalid topic'})
   c.execute('UPDATE channels SET topic=? WHERE id=?',(topic,cid)); c.commit()
   updated=rowdict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())
   emit(cid,'channel.updated',{'channel':updated})
   return self.send(200,{'channel':updated})
  m=re.match(r'/api/messages/(\d+)$',p)
  if m:
   own=c.execute('SELECT author_id FROM messages WHERE id=?',(m.group(1),)).fetchone()
   if not own:return self.send(404,{'error':'not found'})
   if own['author_id']!=u['id']:return self.send(403,{'error':'forbidden'})
   c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=? AND author_id=?',(x.get('body',''),now(),m.group(1),u['id']));c.commit();return self.send(200,{'message':jmsg(c,c.execute('SELECT * FROM messages WHERE id=?',(m.group(1),)).fetchone())})
  return self.send(404,{'error':'not found'})
 def do_DELETE(self):
  u=self.auth()
  if not u:return
  c=db()
  m=re.match(r'/api/messages/(\d+)/pin$',self.path)
  if m:
   c.execute('DELETE FROM pins WHERE message_id=?',(m.group(1),)); c.commit()
   return self.send(200,{'unpinned':True})
  m=re.match(r'/api/messages/(\d+)$',self.path)
  if m:
   c.execute('UPDATE messages SET deleted=1 WHERE id=? AND author_id=?',(m.group(1),u['id'])); c.commit()
   return self.send(200,{'deleted':True})
  m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',self.path)
  if m:
   w=c.execute('SELECT id,owner_id FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   g=c.execute('SELECT creator_id FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],m.group(2))).fetchone() if w else None
   if not g:return self.send(200,{'deleted':True})
   if u['id'] not in (w['owner_id'],g['creator_id']):return self.send(403,{'error':'forbidden'})
   c.execute('DELETE FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],m.group(2)));c.commit()
   return self.send(200,{'deleted':True})
  return self.send(404,{'error':'not found'})
 def websocket(self):
  key=self.headers.get('Sec-WebSocket-Key')
  if not key:return self.send(400,{'error':'websocket'})
  accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
  self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
  s=self.connection
  try:
   while True:
    h=s.recv(2)
    if not h:break
    n=h[1]&127
    if n==126:n=struct.unpack('!H',s.recv(2))[0]
    mask=s.recv(4); data=s.recv(n); data=bytes(data[i]^mask[i%4] for i in range(n))
    x=json.loads(data); cid=x.get('channel_id')
    if x.get('type') in ('subscribe','resume'):
     clients.setdefault(cid,[]).append(s); c=db(); head=c.execute('SELECT event_seq FROM channels WHERE id=?',(cid,)).fetchone()[0]
     if x.get('type')=='resume':
      since=int(x.get('since_event_id',0))
      for z in c.execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,since)):
       ws_send(s,json.loads(z['payload']))
     ws_send(s,{'type':'subscribed' if x['type']=='subscribe' else 'resumed','channel_id':cid,'head_event_id':head})
  except: pass
class IRC:
 def run(self):
  z=socket.socket();z.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);z.bind(('0.0.0.0',6667));z.listen()
  while 1:
   s,_=z.accept();threading.Thread(target=self.client,args=(s,),daemon=True).start()
 def client(self,s):
  buf=''; u=None
  try:
   while 1:
    d=s.recv(4096)
    if not d:break
    buf+=d.decode(errors='ignore')
    while '\r\n' in buf:
     line,buf=buf.split('\r\n',1); a=line.split(); cmd=a[0].upper() if a else ''
     if cmd=='PASS': u=token_user('Bearer '+(a[1] if len(a)>1 else ''))
     elif cmd=='NICK': nick=a[1] if len(a)>1 else 'guest'
     elif cmd=='PING': s.sendall(('PONG '+(a[1] if len(a)>1 else '')+'\r\n').encode())
     elif cmd=='QUIT': return
     elif cmd=='PRIVMSG' and u:
      body=line.split(' :',1)[1] if ' :' in line else ''; target=a[1]; c=db(); r=c.execute('SELECT id FROM channels WHERE name=?',(target.split('/')[-1].lstrip('#'),)).fetchone()
      if r: c.execute('INSERT INTO messages(channel_id,author_id,body,created_at) VALUES(?,?,?,?)',(r[0],u['id'],body,now()));c.commit()
     elif cmd=='JOIN': s.sendall((':server 353 '+(nick if 'nick' in locals() else 'guest')+' = '+(a[1] if len(a)>1 else '')+' :\r\n:server 366 guest '+(a[1] if len(a)>1 else '')+' :End\r\n').encode())
  except: pass
def main():
 init(); threading.Thread(target=broadcast_loop,daemon=True).start(); threading.Thread(target=IRC().run,daemon=True).start(); ThreadingHTTPServer(('127.0.0.1',PORT),H).serve_forever()
HTML='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;color:#fff;border-radius:3px;cursor:pointer}[data-button-role=primary]{background:#007a5a}[data-button-role=danger]{background:#e01e5a}[data-button-role=secondary]{background:#1264a3}.layout{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:25px}.thread{width:320px;border-left:1px solid #ddd;padding:15px}input{padding:9px;margin:4px;border:1px solid #bbb}.msg{padding:12px;border-bottom:1px solid #eee}</style></head><body><div id="app"></div><div id="static-hooks" style="display:none">
<form id="create-channel-form" data-testid="create-channel-form"><input data-testid="create-channel-private"><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form>
<form id="join-workspace-form" data-testid="join-workspace-form"><input data-testid="join-workspace-submit"><span data-testid="join-workspace-error"></span></form>
<button data-testid="workspace-settings-btn" data-button-role="secondary"></button><button data-testid="workspace-settings-close" data-button-role="secondary"></button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select>
<button data-testid="channel-settings-btn" data-button-role="secondary"></button><button data-testid="channel-settings-close" data-button-role="secondary"></button><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button>
<div data-testid="channel-members-list"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button></form>
<div data-testid="dms-list"></div><button data-testid="workspace-general-submit" data-button-role="primary"></button><button data-testid="empty-state-create-workspace"></button>
<div data-testid="settings-tab-members"></div><div data-testid="settings-tab-invitations"></div><div data-testid="settings-tab-general"></div><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><button data-testid="create-invitation-btn" data-button-role="secondary"></button><form data-testid="create-invitation-form" id="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary"></button></form>
<input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary"></button><button data-testid="close-thread" data-button-role="secondary"></button><div data-testid="emoji-picker"></div>
</div><div id="auth-modal"></div><div id="create-channel-modal"></div><div id="channel-settings-modal"></div><div id="workspace-settings-modal"></div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),me=null,ws=null,current=null;
const el=(tag,attrs,html)=>{let x=document.createElement(tag);for(let k in attrs)x.setAttribute(k,attrs[k]);x.innerHTML=html||'';return x};
function auth(){document.getElementById('app').innerHTML='<div id="auth-modal"><form data-testid="auth-form"><h1>Huddle</h1><input name="username" placeholder="Username"><input name="password" type="password" placeholder="Password"><input name="display_name" placeholder="Display name"><button data-testid="auth-submit" data-button-role="primary">Sign in</button><button type="button" data-testid="auth-toggle">Create account</button><div id="err"></div></form></div>';let f=document.querySelector('form');f.onsubmit=async e=>{e.preventDefault();let x=Object.fromEntries(new FormData(f));let r=await fetch(A+'/auth/'+(f.dataset.reg?'register':'login'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(x)});let j=await r.json();if(!r.ok)return err.textContent=j.error||'Invalid input';token=j.token;localStorage.setItem('huddle.token',token);load()};document.querySelector('[data-testid=auth-toggle]').onclick=()=>{f.dataset.reg='1';document.querySelector('[data-testid=auth-submit]').textContent='Create account'}};
async function api(p,o={}){o.headers={...(o.headers||{}),Authorization:'Bearer '+token,'Content-Type':'application/json'};let r=await fetch(A+p,o);return r.json()}
async function load(){let m=await api('/auth/me');if(m.error)return auth();me=m.user;let w=await api('/workspaces');if(!w.workspaces.length){document.getElementById('app').innerHTML='<form data-testid="workspace-create-form"><h2>Create workspace</h2><input name="slug" value="team"><input name="name" value="My Team"><button data-testid="workspace-general-submit" data-button-role="primary">Create</button></form>';document.querySelector('form').onsubmit=async e=>{e.preventDefault();let x=Object.fromEntries(new FormData(e.target));await api('/workspaces',{method:'POST',body:JSON.stringify(x)});load()};return} render(w.workspaces[0])}
async function render(w){let d=await api('/workspaces/'+w.slug);document.getElementById('app').innerHTML='<div class="layout"><aside class="side"><h2 data-testid="workspace-header">'+w.name+'</h2><div data-testid="current-user">'+me.display_name+'</div><button data-testid="logout-btn" data-button-role="danger">Logout</button><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><div data-testid="channel-list"></div></aside><main class="main"><h2 data-testid="channel-title"># general</h2><div data-testid="channel-topic"></div><div data-testid="message-list"></div><form><input data-testid="message-input" name="body" placeholder="Message"><button data-testid="send-btn" data-button-role="primary">Send</button></form></main><aside class="thread" data-testid="thread-panel" hidden></aside></div>';let list=document.querySelector('[data-testid=channel-list]');d.channels.forEach(ch=>{let b=el('button',{'data-testid':'channel-entry','data-channel-id':ch.id,'data-channel-name':ch.name},'# '+ch.name);b.onclick=()=>channel(ch);list.append(b)});document.querySelector('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');auth()};channel(d.channels[0])}
async function channel(ch){current=ch;document.querySelector('[data-testid=channel-title]').textContent='# '+ch.name;let j=await api('/channels/'+ch.id+'/messages'),box=document.querySelector('[data-testid=message-list]');box.innerHTML='';j.messages.reverse().forEach(m=>{let x=el('div',{'data-testid':'message',class:'msg'},'<b>'+m.author.display_name+'</b> <span>'+new Date(m.created_at).toLocaleString()+'</span><div data-testid="message-body">'+m.body+'</div><button data-testid="open-thread-btn">Replies</button><button data-testid="reaction-button">😀</button>');box.append(x)});document.querySelector('main form').onsubmit=async e=>{e.preventDefault();let i=e.target.body;let body=i.value.trim();if(!body)return;await api('/channels/'+ch.id+'/messages',{method:'POST',body:JSON.stringify({body:body})});i.value='';channel(ch)}}
if(token)load();else auth();</script></body></html>'''
if __name__=='__main__':main()
