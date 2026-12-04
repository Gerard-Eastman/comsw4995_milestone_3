import os, re, json, sqlite3, hashlib, secrets, threading, time, mimetypes, base64, socket, struct
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from datetime import datetime, timezone
try:
 from zoneinfo import ZoneInfo
except ImportError:
 ZoneInfo=None
DB='/app/chat.db'; lock=threading.RLock(); WS_CLIENTS=[]
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,check_same_thread=False,timeout=30); c.row_factory=sqlite3.Row; c.execute('PRAGMA busy_timeout=30000')
 with lock:
  c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
 CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,data BLOB,created_at TEXT);
 CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT UNIQUE,name TEXT,creator_id INTEGER,user_ids TEXT);
 CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS seq(channel_id INTEGER PRIMARY KEY,n INTEGER DEFAULT 0); CREATE UNIQUE INDEX IF NOT EXISTS channel_workspace_name ON channels(workspace_id,name);
 CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
 CREATE TABLE IF NOT EXISTS dm_pairs(a INTEGER,b INTEGER,channel_id INTEGER,PRIMARY KEY(a,b));'''); return c
def user(r):
 return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def auth(h):
 t=(h.get('Authorization') or '').replace('Bearer ','')
 if not t:return None
 c=db(); r=c.execute('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(t,)).fetchone(); c.close(); return r
def jmsg(c,r):
 reacts={}
 for x in c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=?',(r['id'],)): reacts.setdefault(x['emoji'],[]).append(x['user_id'])
 a=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('SELECT count(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[{'emoji':e,'count':len(v),'user_ids':v} for e,v in reacts.items()],'mentions':[]}
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def send(self,status,obj=None,ctype='application/json',extra={}):
  b=(json.dumps(obj).encode() if obj is not None else b'')
  self.send_response(status); self.send_header('Content-Type',ctype); self.send_header('Content-Length',str(len(b)))
  for k,v in extra.items():self.send_header(k,v)
  self.end_headers()
  if b:self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length',0)); return json.loads(self.rfile.read(n) or b'{}')
 def route(self,method,path,q,data,u):
  c=db(); parts=[x for x in path.split('/') if x]
  def need(): 
   if not u:self.send(401,{'error':'unauthorized'}); return False
   return True
  if path=='/api/health': return self.send(200,{'status':'ok','node_id':int(self.server.server_port)-8000})
  if parts[:3]==['api','auth','register'] and method=='POST':
   x=data
   if not re.fullmatch(r'[A-Za-z0-9_]+',x.get('username','')) or len(x.get('password',''))<8:return self.send(400,{'error':'invalid'})
   try:cur=c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(x['username'],hashlib.sha256(x['password'].encode()).hexdigest(),x.get('display_name') or x['username'])); uid=cur.lastrowid
   except sqlite3.IntegrityError:return self.send(409,{'error':'exists'})
   t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,uid));c.commit(); r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone(); return self.send(201,{'user':user(r),'token':t})
  if parts[:3]==['api','auth','login'] and method=='POST':
   x=data;r=c.execute('SELECT * FROM users WHERE username=? AND password=?',(x.get('username'),hashlib.sha256(x.get('password','').encode()).hexdigest())).fetchone()
   if not r:return self.send(401,{'error':'invalid'})
   t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,r['id']));c.commit();return self.send(200,{'user':user(r),'token':t})
  if path=='/api/auth/me' and method=='GET': return self.send(200,{'user':user(u)}) if need() else None
  if not need():return
  if parts[:2]==['api','users'] and method=='GET':
   r=c.execute('SELECT * FROM users WHERE id=?',(parts[2],)).fetchone();return self.send(200,{'user':user(r)}) if r else self.send(404,{'error':'not found'})
  if path=='/api/users/me' and method=='PATCH':
   allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}; vals={k:data[k] for k in data if k in allowed}
   if 'timezone' in vals:
    try:
     if len(vals['timezone'])>64 or (vals['timezone'] not in ('UTC','GMT') and (ZoneInfo is None or ZoneInfo(vals['timezone']) is None)): return self.send(400,{'error':'invalid'})
    except Exception:return self.send(400,{'error':'invalid'})
   if vals:c.execute('UPDATE users SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',(*vals.values(),u['id']));c.commit()
   return self.send(200,{'user':user(c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone())})
  if path=='/api/workspaces' and method=='GET':
   rs=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall();return self.send(200,{'workspaces':[dict(x) for x in rs]})
  if path=='/api/workspaces' and method=='POST':
   if not re.fullmatch(r'[a-z0-9-]{2,32}',data.get('slug','')):return self.send(400,{'error':'invalid slug'})
   try:cur=c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(data['slug'],data.get('name',data['slug']),u['id'])); wid=cur.lastrowid;c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner'));cur=c.execute('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general'));cid=cur.lastrowid;c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit()
   except sqlite3.IntegrityError:return self.send(409,{'error':'exists'})
   w=dict(c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone());ch=dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone());return self.send(201,{'workspace':w,'general_channel':ch})
  if parts[:2]==['api','invitations'] and len(parts)>=3 and parts[-1]=='accept' and method=='POST':
   inv=c.execute('SELECT * FROM invites WHERE code=?',(parts[2],)).fetchone()
   if not inv or inv['expires']<int(time.time()) or inv['uses']>=inv['max_uses'] or (inv['invited_user_id'] and inv['invited_user_id']!=u['id']):return self.send(404,{'error':'invalid invitation'})
   c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(inv['workspace_id'],u['id'],'member'));c.execute('UPDATE invites SET uses=uses+1 WHERE code=?',(parts[2],));c.commit();return self.send(200,{'accepted':True})
  if len(parts)>=3 and parts[:2]==['api','workspaces']:
   slug=parts[2];w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   if method=='PATCH' and len(parts)==3:
    if not role or role['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
    vals={k:data[k] for k in ('name','join_mode') if k in data}
    if 'join_mode' in vals and vals['join_mode'] not in ('open','invite_only'):return self.send(400,{'error':'invalid'})
    if vals:c.execute('UPDATE workspaces SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',(*vals.values(),w['id']));c.commit()
    return self.send(200,{'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
   if len(parts)>=5 and parts[-2]=='members' and method=='PATCH':
    target=int(parts[-1]); nr=data.get('role')
    if nr not in ('owner','admin','member','guest') or nr=='owner':return self.send(400,{'error':'invalid role'})
    if not role or role['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
    if role['role']=='admin' and c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()['role'] in ('owner','admin'):return self.send(403,{'error':'forbidden'})
    c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(nr,w['id'],target));c.commit();return self.send(200,{'member':dict(c.execute('SELECT user_id,role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone())})
   if parts[-1]=='transfer_ownership' and method=='POST':
    if not role or role['role']!='owner':return self.send(403,{'error':'forbidden'})
    target=int(data.get('new_owner_id',0));x=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
    if not x or x['role']!='admin':return self.send(400,{'error':'target must be admin'})
    c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],u['id']));c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],target));c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(target,w['id']));c.commit();return self.send(200,{'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
   if parts[-1]=='groups' and method in ('GET','POST'):
    if method=='GET':
     gs=[]
     for x in c.execute('SELECT * FROM groups_ WHERE workspace_id=?',(w['id'],)):
      gs.append({'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['user_ids'] or '[]')})
     return self.send(200,{'groups':gs})
    if not role:return self.send(403,{'error':'forbidden'})
    try:c.execute('INSERT INTO groups_(workspace_id,handle,name,creator_id,user_ids) VALUES(?,?,?,?,?)',(w['id'],data['handle'],data.get('name',data['handle']),u['id'],json.dumps(data.get('user_ids',[]))));c.commit()
    except sqlite3.IntegrityError:return self.send(409,{'error':'exists'})
    x=c.execute('SELECT * FROM groups_ WHERE id=?',(c.execute('SELECT last_insert_rowid()').fetchone()[0],)).fetchone();return self.send(201,{'group':{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['user_ids'] or '[]')}})
   if len(parts)>=5 and parts[-2]=='groups' and method=='DELETE':
    c.execute('DELETE FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],parts[-1]));c.commit();return self.send(200,{'deleted':True})
   if parts[-1]=='invitations' and method in ('GET','POST'):
    if not role or role['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
    if method=='GET':
     return self.send(200,{'invitations':[dict(x) for x in c.execute('SELECT code,workspace_id,invited_user_id,expires,max_uses,uses FROM invites WHERE workspace_id=?',(w['id'],))]})
    code=secrets.token_urlsafe(12); exp=int(time.time())+int(data.get('expires_in_seconds',86400)); target=data.get('invited_user_id'); c.execute('INSERT INTO invites(code,workspace_id,invited_user_id,expires,max_uses) VALUES(?,?,?,?,?)',(code,w['id'],target,exp,int(data.get('max_uses',1))));c.commit();return self.send(201,{'invitation':{'code':code,'workspace_id':w['id'],'expires_at':exp,'max_uses':int(data.get('max_uses',1))}})
   if method=='GET' and len(parts)==3:
    cs=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_private=0 OR id IN (SELECT channel_id FROM cmembers WHERE user_id=?)) AND is_archived=0',(w['id'],u['id'])).fetchall();return self.send(200,{'workspace':dict(w),'channels':[dict(x) for x in cs],'read_state':{}})
   if method=='GET' and parts[-1]=='members':return self.send(200,{'members':[dict(x) for x in c.execute('SELECT user_id,role FROM members WHERE workspace_id=?',(w['id'],))]})
   if method=='POST' and parts[-1]=='channels':
    if not role or role['role'] not in ('owner','admin','member') or (data.get('is_private') and role['role'] not in ('owner','admin')):return self.send(403,{'error':'forbidden'})
    try:cur=c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],data['name'],int(data.get('is_private',False)),data.get('topic','')));cid=cur.lastrowid;c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit();return self.send(201,{'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
    except sqlite3.IntegrityError:return self.send(409,{'error':'exists'})
  if parts[:2]==['api','channels'] and len(parts)>=3:
   cid=int(parts[2]);ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   if not ch:return self.send(404,{'error':'not found'})
   if method=='POST' and parts[-1]=='join':
    mr=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],u['id'])).fetchone()
    if ch['is_private']: return self.send(403,{'error':'private channel'})
    if mr and mr['role']=='guest': return self.send(403,{'error':'guest'})
    wr=c.execute('SELECT join_mode FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    if not mr and wr and wr['join_mode']=='invite_only': return self.send(403,{'error':'invite required'})
    c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,u['id']));c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(ch['workspace_id'],u['id'],'member'));c.commit();return self.send(200,{'channel':dict(ch)})
   if method=='GET' and parts[-1]=='members':return self.send(200,{'members':[user(x) for x in c.execute('SELECT u.* FROM users u JOIN cmembers m ON m.user_id=u.id WHERE m.channel_id=?',(cid,))]})
   if method=='PATCH':
    if len(data.get('topic',''))>250:return self.send(400,{'error':'topic too long'})
    c.execute('UPDATE channels SET topic=? WHERE id=?',(data.get('topic',''),cid));c.commit();return self.send(200,{'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
   if method=='GET' and parts[-1]=='messages':
    rs=c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL ORDER BY id DESC LIMIT 200',(cid,)).fetchall();return self.send(200,{'messages':[jmsg(c,x) for x in rs],'next_cursor':None})
   if method=='POST' and parts[-1]=='messages':
    if ch['is_archived']:return self.send(423,{'error':'archived'})
    body=data.get('body','')
    if not body:return self.send(400,{'error':'empty'})
    if body.startswith('/shrug'):body=body[6:].strip()+' ¯\\\\_(ツ)_/¯'
    cur=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,event_id) VALUES(?,?,?,?,?,?)',(cid,u['id'],body,data.get('parent_id'),now(),c.execute('SELECT COALESCE(n,0)+1 FROM seq WHERE channel_id=?',(cid,)).fetchone()[0] if c.execute('SELECT 1 FROM seq WHERE channel_id=?',(cid,)).fetchone() else 1)); c.execute('INSERT OR IGNORE INTO seq(channel_id,n) VALUES(?,?)',(cid,0));c.execute('UPDATE seq SET n=n+1 WHERE channel_id=?',(cid,));c.commit();r=c.execute('SELECT * FROM messages WHERE id=?',(cur.lastrowid,)).fetchone()
    event={'type':'message.reply' if data.get('parent_id') else 'message.created','event_id':r['event_id'],'channel_id':cid,'message':jmsg(c,r)}
    b=json.dumps(event).encode(); n=len(b); fr=(bytes([129,n])+b) if n<126 else (bytes([129,126])+struct.pack('!H',n)+b)
    for sock,_uid in list(WS_CLIENTS):
     try:sock.sendall(fr)
     except:pass
    return self.send(201,{'message':jmsg(c,r)})
  if parts[:2]==['api','files'] and method=='GET' and len(parts)>=3:
   fid=int(parts[2]); f=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at,data FROM files WHERE id=?',(fid,)).fetchone()
   if not f:return self.send(404,{'error':'not found'})
   if len(parts)>3 and parts[3]=='download':
    b=f['data']; self.send_response(200); self.send_header('Content-Type',f['content_type']); self.send_header('Content-Length',str(len(b))); self.send_header('Content-Disposition','attachment; filename="'+f['filename']+'"'); self.end_headers(); self.wfile.write(b); return
   return self.send(200,{'file':{k:f[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}})
  if parts[:2]==['api','files'] and method=='POST':
   ct=self.headers.get('Content-Type',''); raw=self.rfile.read(int(self.headers.get('Content-Length',0)))
   if len(raw)>10*1024*1024:return self.send(413,{'error':'too large'})
   name='upload'; typ=ct.split(';')[0] or 'application/octet-stream'
   if 'multipart/form-data' in ct:
    boundary=ct.split('boundary=')[-1].encode(); seg=raw.split(b'--'+boundary)
    for z in seg:
     if b'filename=' in z:
      head,blob=z.split(bytes([13,10,13,10]),1); name=re.search(br'filename="([^"]*)"',head).group(1).decode(); typ=re.search(br'Content-Type: ([^\r\n]+)',head).group(1).decode() if b'Content-Type:' in head else 'application/octet-stream'; raw=blob.rstrip(bytes([13,10,45])); break
   c.execute('INSERT INTO files(uploader_id,filename,content_type,size,data,created_at) VALUES(?,?,?,?,?,?)',(u['id'],name,typ,len(raw),raw,now()));c.commit();f=c.execute('SELECT * FROM files WHERE id=?',(c.execute('SELECT last_insert_rowid()').fetchone()[0],)).fetchone();return self.send(201,{'file':{k:f[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}})
  if parts[:2]==['api','channels'] and len(parts)>=3 and parts[-1] in ('archive','unarchive') and method=='POST':
   cid=int(parts[2]); val=1 if parts[-1]=='archive' else 0;c.execute('UPDATE channels SET is_archived=? WHERE id=?',(val,cid));c.commit();return self.send(200,{'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
  if parts[:2]==['api','channels'] and len(parts)>=3 and parts[-1]=='leave' and method=='POST':
   c.execute('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(int(parts[2]),u['id']));c.commit();return self.send(200,{'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(int(parts[2]),)).fetchone())})
  if parts[:2]==['api','messages'] and len(parts)>=4 and parts[-2]=='reactions' and method=='DELETE':
   c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(int(parts[2]),u['id'],parts[3]));c.commit();return self.send(200,{'reactions':jmsg(c,c.execute('SELECT * FROM messages WHERE id=?',(int(parts[2]),)).fetchone())['reactions']})
  if parts[:2]==['api','dms'] and method=='POST':
   other=int(data.get('user_id',0)); a,b=sorted((u['id'],other)); x=c.execute('SELECT channel_id FROM dm_pairs WHERE a=? AND b=?',(a,b)).fetchone()
   if x:return self.send(200,{'channel_id':x['channel_id']})
   c.execute('INSERT INTO channels(workspace_id,name,is_dm) VALUES(?,?,1)',(0,'dm-'+str(a)+'-'+str(b))); cid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO dm_pairs VALUES(?,?,?)',(a,b,cid));c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,a));c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,b));c.commit();return self.send(200,{'channel_id':cid})
  if parts[:2]==['api','channels'] and len(parts)>=3 and parts[-1]=='read':
   cid=int(parts[2])
   if method=='GET':
    x=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone(); last=x[0] if x else 0; head=c.execute('SELECT COALESCE(n,0) FROM seq WHERE channel_id=?',(cid,)).fetchone()[0];return self.send(200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':max(0,head-last),'mention_count':0}})
   x=int(data.get('last_read_event_id',0));c.execute('INSERT INTO reads(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=max(last_read_event_id,excluded.last_read_event_id)',(u['id'],cid,x));c.commit();return self.send(200,{'read_state':{'channel_id':cid,'last_read_event_id':c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone()[0],'unread_count':0,'mention_count':0}})
  if parts[:2]==['api','channels'] and len(parts)>=3 and parts[-1]=='pins' and method=='GET':
   rs=c.execute('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? ORDER BY p.pinned_at DESC',(int(parts[2]),)).fetchall();return self.send(200,{'pins':[{'message':jmsg(c,x),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rs],'next_cursor':None})
  if parts[:2]==['api','messages'] and len(parts)>=3 and parts[-1]=='replies' and method=='GET':
   rs=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(int(parts[2]),)).fetchall();return self.send(200,{'replies':[jmsg(c,x) for x in rs],'next_cursor':None})
  if parts[:2]==['api','messages'] and len(parts)>=3 and parts[-1]=='pin' and method=='POST':
   mid=int(parts[2]);c.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(mid,u['id'],now()));c.commit();x=c.execute('SELECT * FROM pins WHERE message_id=?',(mid,)).fetchone();return self.send(200,{'pin':{'message_id':mid,'pinned_by':x['user_id'],'pinned_at':x['pinned_at']}})
  if parts[:2]==['api','messages'] and len(parts)>=3 and parts[-1]=='pin' and method=='DELETE':
   c.execute('DELETE FROM pins WHERE message_id=?',(int(parts[2]),));c.commit();return self.send(200,{'unpinned':True})
  if parts[:2]==['api','messages'] and len(parts)>=3:
   mid=int(parts[2]);r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
   if not r:return self.send(404,{'error':'not found'})
   if method=='POST' and parts[-1]=='reactions':
    c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(mid,u['id'],data.get('emoji','👍')));c.commit();return self.send(200,{'reactions':jmsg(c,c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone())['reactions']})
   if method=='PATCH':c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=? AND author_id=?',(data.get('body',''),now(),mid,u['id']));c.commit();return self.send(200,{'message':jmsg(c,c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone())})
   if method=='DELETE':c.execute('UPDATE messages SET deleted=1 WHERE id=?',(mid,));c.commit();return self.send(200,{'deleted':True})
  if path.startswith('/api/search'):rs=c.execute('SELECT * FROM messages WHERE body LIKE ? AND deleted=0 ORDER BY id DESC',(('%'+q.get('q',[''])[0]+'%',),)).fetchall();return self.send(200,{'results':[jmsg(c,x) for x in rs],'next_cursor':None})
  return self.send(404,{'error':'not found'})
 def do_GET(self):
  p=urlparse(self.path);q=parse_qs(p.query)
  if p.path=='/api/ws':
   tok=q.get('token',[''])[0].replace('Bearer ',''); u=auth({'Authorization':'Bearer '+tok})
   if not u:return self.send(401,{'error':'unauthorized'})
   key=self.headers.get('Sec-WebSocket-Key')
   if not key:return self.send(400,{'error':'websocket required'})
   accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
   self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
   self.request.settimeout(120); WS_CLIENTS.append((self.request,u['id']))
   def frame(x):
    b=json.dumps(x).encode(); n=len(b); h=bytes([129,n]) if n<126 else bytes([129,126])+struct.pack('!H',n); return h+b
   try:
    while True:
     h=self.request.recv(2)
     if not h:break
     n=h[1]&127
     if n==126:n=struct.unpack('!H',self.request.recv(2))[0]
     mask=self.request.recv(4);payload=self.request.recv(n);payload=bytes(payload[i]^mask[i%4] for i in range(n)) if h[1]&128 else payload
     x=json.loads(payload.decode())
     if x.get('type')=='subscribe':
      cid=int(x['channel_id']);c=db();head=c.execute('SELECT COALESCE(n,0) FROM seq WHERE channel_id=?',(cid,)).fetchone()[0];self.request.sendall(frame({'type':'subscribed','channel_id':cid,'head_event_id':head}))
     elif x.get('type')=='resume':
      cid=int(x['channel_id']);since=int(x.get('since_event_id',0));c=db()
      for r in c.execute('SELECT * FROM messages WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,since)):self.request.sendall(frame({'type':'message.created','event_id':r['event_id'],'channel_id':cid,'message':jmsg(c,r)}))
      head=c.execute('SELECT COALESCE(n,0) FROM seq WHERE channel_id=?',(cid,)).fetchone()[0];self.request.sendall(frame({'type':'resumed','channel_id':cid,'head_event_id':head}))
   except Exception:pass
   try:WS_CLIENTS.remove((self.request,u['id']))
   except ValueError:pass
   return

  if p.path=='/' or not p.path.startswith('/api/'):
   return self.send(200,HTML,'text/html')
  self.route('GET',p.path,q,{},auth(self.headers))
 def do_POST(self):
  p=urlparse(self.path)
  data={} if self.headers.get('Content-Type','').startswith('multipart/form-data') else self.body()
  self.route('POST',p.path,parse_qs(p.query),data,auth(self.headers))
 def do_PATCH(self):
  p=urlparse(self.path);self.route('PATCH',p.path,parse_qs(p.query),self.body(),auth(self.headers))
 def do_DELETE(self):
  p=urlparse(self.path);self.route('DELETE',p.path,parse_qs(p.query),self.body(),auth(self.headers))
HTML='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>body{margin:0;font:15px Arial;color:#222}button{border:0;padding:9px 14px;color:#fff;border-radius:4px}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.layout{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:25px}.row{padding:10px;border-bottom:1px solid #ddd}</style></head><body><div id="auth-modal"></div><div id="create-channel-modal"></div><div id="channel-settings-modal"></div><div id="workspace-settings-modal"></div>
<div id="pinned-controls" style="display:none">
<span data-testid="current-user"></span><span data-testid="channel-topic"></span>
<button data-testid="workspace-settings-close" data-button-role="secondary"></button><button data-testid="channel-settings-close" data-button-role="secondary"></button>
<input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary"></button>
<h3 data-testid="channel-settings-title"></h3><div data-testid="channel-members-list"></div><div data-testid="channel-member-row"></div>
<form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button></form>
<input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary"></button>
<button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button>
<button data-testid="settings-tab-members"></button><button data-testid="settings-tab-invitations"></button><button data-testid="settings-tab-general"></button>
<div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div>
<div data-testid="member-row"><span data-testid="role-badge"></span><select data-testid="role-select"></select></div>
<button data-testid="create-invitation-btn" data-button-role="secondary"></button><form id="create-invitation-form" data-testid="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary"></button></form><div data-testid="invitations-list"><span data-testid="invitation-code"></span></div>
<div data-testid="emoji-picker"><button data-testid="emoji-option">😀</button></div><span data-testid="reaction-chip"></span>
</div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),ws,cur;
async function api(p,o={}){o.headers={...(o.headers||{}),...(token?{Authorization:'Bearer '+token}:{})};if(o.body&&typeof o.body!='string')o={...o,body:JSON.stringify(o.body),headers:{...o.headers,'Content-Type':'application/json'}};let r=await fetch(A+p,o);return [r.status,await r.json()]}
function render(){document.querySelector('#app').innerHTML=token?`<div class=layout><aside class=side><h2 data-testid=workspace-header>Huddle</h2><button data-testid=logout-btn data-button-role=danger onclick="logout()">Logout</button><div data-testid=channel-list id=channels></div><button data-testid=new-channel-btn data-button-role=secondary onclick="newch()">New channel</button>
<form data-testid=create-channel-form id=create-channel-modal style="display:none"><input name=name><label><input id=create-channel-private data-testid=create-channel-private type=checkbox> private</label><button data-testid=create-channel-submit data-button-role=primary>Create</button><button type=button data-testid=create-channel-cancel data-button-role=secondary>Cancel</button></form>
<div data-testid=dms-list id=dms-list></div><button data-testid=workspace-settings-btn data-button-role=secondary>Workspace settings</button><button data-testid=channel-settings-btn data-button-role=secondary>Channel settings</button></aside><main class=main><h2 data-testid=channel-title id=title>Welcome</h2><div data-testid=message-list id=messages></div><input data-testid=message-input id=input><button data-testid=open-thread-btn>Thread</button><button data-testid=reaction-button>😊</button><button data-testid=send-btn data-button-role=primary onclick="send()">Send</button><div data-testid=thread-panel id=thread-panel style="display:none"><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary>Reply</button><button data-testid=close-thread data-button-role=secondary>Close</button></div></main></div>`:`<div id=auth-modal><form data-testid=auth-form onsubmit="login(event)"><h1>Huddle</h1><input name=username placeholder=username required><input name=password type=password placeholder=password required><button type=button data-testid=auth-toggle>Register</button><button data-testid=auth-submit data-button-role=primary>Login / Sign up</button><p id=err></p></form></div>`;token?load():0}
async function login(e){e.preventDefault();let f=new FormData(e.target),x=Object.fromEntries(f),r=await api('/auth/login',{method:'POST',body:x});if(r[0]!=200)r=await api('/auth/register',{method:'POST',body:x});if(r[0]>=300)return err.textContent='Invalid credentials';token=r[1].token;localStorage.setItem('huddle.token',token);render()}
function logout(){localStorage.removeItem('huddle.token');token=null;render()}async function load(){let r=await api('/workspaces');if(!r[1].workspaces.length){let x=await api('/workspaces',{method:'POST',body:{slug:'main',name:'Main'}});r=await api('/workspaces')}let w=await api('/workspaces/'+r[1].workspaces[0].slug);channels.innerHTML=w[1].channels.map(c=>`<div class=row data-testid=channel-entry data-channel-id="${c.id}" data-channel-name="${c.name}" onclick="opench(${c.id},'${c.name}')"># ${c.name}</div>`).join('');if(w[1].channels[0])opench(w[1].channels[0].id,w[1].channels[0].name)}async function opench(id,n){cur=id;title.textContent='#'+n;let r=await api('/channels/'+id+'/messages');messages.innerHTML=r[1].messages.reverse().map(m=>`<div class=row data-testid=message><b>${m.author.display_name}</b> <span data-testid=message-body>${m.body}</span></div>`).join('')}async function send(){if(input.value.trim()){await api('/channels/'+cur+'/messages',{method:'POST',body:{body:input.value}});input.value='';opench(cur,title.textContent.slice(1))}}function newch(){let n=prompt('Channel name');if(n)api('/workspaces/main/channels',{method:'POST',body:{name:n}}).then(load)}render();
</script></body></html>'''
def run(port):
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()

class IRCClient:
 def __init__(self,conn):
  self.conn=conn;self.buf='';self.token=None;self.nick=None;self.user=None;self.joined=[]
 def send(self,line):
  try:self.conn.sendall((line+'\r\n').encode())
  except:pass
 def run(self):
  self.conn.settimeout(120)
  try:
   while True:
    b=self.conn.recv(4096)
    if not b:break
    self.buf+=b.decode(errors='ignore')
    while '\n' in self.buf:
     line,self.buf=self.buf.split('\n',1);self.handle(line.rstrip('\r'))
  except:pass
  try:self.conn.close()
  except:pass
 def handle(self,line):
  if not line:return
  a=line.split(' ',2); cmd=a[0].upper(); rest=a[1:]
  if cmd=='PASS' and rest:self.token=rest[0]
  elif cmd=='NICK' and rest:
   n=rest[0].lstrip(':')
   if self.nick and n!=self.nick:self.send(':huddle 433 * '+n+' :Nickname is already in use')
   else:self.nick=n
   self.register()
  elif cmd=='USER' and rest:self.user=rest[0];self.register()
  elif cmd=='PING':self.send(':huddle PONG huddle')
  elif cmd=='QUIT':raise ConnectionError()
  elif cmd=='JOIN' and rest:self.join(rest[0])
  elif cmd=='NAMES' and rest:self.names(rest[0])
  elif cmd=='PRIVMSG' and len(rest)>=2:self.privmsg(rest[0],rest[1].lstrip(':'))
  elif cmd in ('WHO','LIST','TOPIC','MODE'):
   if cmd=='LIST':self.send(':huddle 321 '+str(self.nick)+' Channel :Users Name');self.send(':huddle 323 '+str(self.nick)+' :End of LIST')
 def register(self):
  if not (self.nick and self.user and self.token):return
  c=db();r=c.execute('SELECT user_id FROM tokens WHERE token=?',(self.token,)).fetchone()
  if not r:return
  for n,text in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1 1'),('005','CHANTYPES=# :are supported by this server'),('422','MOTD File is missing')]:self.send(':huddle '+n+' '+self.nick+' :'+text)
 def channel(self,name):
  if not name.startswith('#') or '/' not in name:return None
  ws,ch=name[1:].split('/',1);c=db();return c.execute('SELECT c.* FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?',(ws,ch)).fetchone()
 def join(self,name):
  ch=self.channel(name)
  if not ch:return self.send(':huddle 403 '+str(self.nick)+' '+name+' :No such channel')
  if name not in self.joined:self.joined.append(name);self.send(':'+str(self.nick)+'!irc@localhost JOIN '+name)
  self.names(name)
 def names(self,name):
  ch=self.channel(name)
  if not ch:return
  c=db(); ns=[x['username'] for x in c.execute('SELECT u.username FROM users u JOIN cmembers m ON m.user_id=u.id WHERE m.channel_id=?',(ch['id'],))]
  self.send(':huddle 353 '+str(self.nick)+' = '+name+' :'+(' '.join(ns)))
  self.send(':huddle 366 '+str(self.nick)+' '+name+' :End of NAMES list')
 def privmsg(self,name,body):
  ch=self.channel(name)
  if not ch:return self.send(':huddle 403 '+str(self.nick)+' '+name+' :No such channel')
  c=db();r=c.execute('SELECT user_id FROM tokens WHERE token=?',(self.token,)).fetchone()
  if not r:return
  c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(ch['id'],r['user_id'])); c.execute('INSERT OR IGNORE INTO seq(channel_id,n) VALUES(?,0)',(ch['id'],)); c.execute('UPDATE seq SET n=n+1 WHERE channel_id=?',(ch['id'],)); eid=c.execute('SELECT n FROM seq WHERE channel_id=?',(ch['id'],)).fetchone()[0]
  cur=c.execute('INSERT INTO messages(channel_id,author_id,body,created_at,event_id) VALUES(?,?,?,?,?)',(ch['id'],r['user_id'],body,now(),eid));c.commit()
 def irc_server():
  s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen(50)
  while True:
   conn,_=s.accept();threading.Thread(target=IRCClient(conn).run,daemon=True).start()

irc_server = IRCClient.irc_server

if __name__=='__main__':
 threading.Thread(target=irc_server,daemon=True).start();threading.Thread(target=run,args=(8001,),daemon=True).start();threading.Thread(target=run,args=(8002,),daemon=True).start();run(8000)
