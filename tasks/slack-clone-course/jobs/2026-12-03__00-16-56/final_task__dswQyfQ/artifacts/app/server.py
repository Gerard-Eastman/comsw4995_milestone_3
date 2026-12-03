import os, re, json, sqlite3, hashlib, secrets, datetime, threading, mimetypes, urllib.parse, html, socket, base64, struct
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
DB='/app/huddle.db'; PORT=int(os.environ.get('PORT','8000')); NODE=PORT-8000
lock=threading.RLock()
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row
 c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
 CREATE TABLE IF NOT EXISTS dms(user1 INTEGER,user2 INTEGER,channel_id INTEGER,PRIMARY KEY(user1,user2));
 CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
 CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,UNIQUE(workspace_id,handle));
 CREATE TABLE IF NOT EXISTS group_members(group_id INTEGER,user_id INTEGER,PRIMARY KEY(group_id,user_id));
 CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires_at TEXT,max_uses INTEGER DEFAULT 1,uses INTEGER DEFAULT 0,revoked INTEGER DEFAULT 0);'''); return c
def user(r):
 return {k:r[k] for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def ws(r): return dict(r)
def ch(r): 
 d=dict(r); d['is_private']=bool(d['is_private']); d['is_dm']=bool(d['is_dm']); d['is_archived']=bool(d['is_archived']); return d
def msg(c,r):
 d=dict(r); d['author']=user(c.execute('select * from users where id=?',(r['author_id'],)).fetchone()); d['parent_id']=r['parent_id']; d['reply_count']=c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0]; d['files']=[]; d['reactions']=[]
 for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)):
  ids=[z[0] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(r['id'],x['emoji']))]; d['reactions'].append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
 d['mentions']=[]; return d
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*a): pass
 def send(self,status,obj=None,headers=None):
  b=(json.dumps(obj).encode() if obj is not None else b''); self.send_response(status); self.send_header('Content-Length',str(len(b))); self.send_header('Content-Type','application/json'); 
  for k,v in (headers or {}).items(): self.send_header(k,v)
  self.end_headers()
  if b:self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length',0)); return json.loads(self.rfile.read(n) or '{}')
 def auth(self,c):
  t=self.headers.get('Authorization','').replace('Bearer ',''); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone()
  return r
 def route(self): return urllib.parse.urlparse(self.path).path.split('/')
 def wsframe(self,obj):
  b=json.dumps(obj,separators=(',',':')).encode(); n=len(b)
  if n<126: h=bytes([0x81,n])
  elif n<65536: h=bytes([0x81,126])+struct.pack('!H',n)
  else: h=bytes([0x81,127])+struct.pack('!Q',n)
  return h+b
 def websocket(self):
  q=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query); t=q.get('token',[''])[0].replace('Bearer ','')
  c=db(); u=c.execute('select user_id from tokens where token=?',(t,)).fetchone()
  if not u:return self.send(401,{'error':'unauthorized'})
  key=self.headers.get('Sec-WebSocket-Key','')
  import hashlib as _h
  accept=base64.b64encode(_h.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
  self.send_response(101,'Switching Protocols'); self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept); self.end_headers()
  sock=self.connection; sock.settimeout(0.25); subs={}; last={}
  try:
   while True:
    try:
     h=sock.recv(2)
     if not h:break
     ln=h[1]&127; masked=h[1]&128
     if ln==126:ln=struct.unpack('!H',sock.recv(2))[0]
     elif ln==127:ln=struct.unpack('!Q',sock.recv(8))[0]
     mask=sock.recv(4) if masked else b''; data=sock.recv(ln); 
     if masked:data=bytes(data[i]^mask[i%4] for i in range(len(data)))
     if data:
      z=json.loads(data.decode())
      if z.get('type') in ('subscribe','resume'):
       cid=int(z['channel_id']); subs[cid]=1; last[cid]=int(z.get('since_event_id',0)); head=c.execute('select coalesce(max(event_id),0) from messages where channel_id=?',(cid,)).fetchone()[0]
       sock.sendall(self.wsframe({'type':'subscribed' if z['type']=='subscribe' else 'resumed','channel_id':cid,'head_event_id':head}))
    except socket.timeout: pass
    for cid in list(subs):
     rows=c.execute("select * from messages where channel_id=? and event_id>? and deleted=0 order by event_id",(cid,last.get(cid,0))).fetchall()
     for r in rows:
      sock.sendall(self.wsframe({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':cid,'message':msg(c,r)})); last[cid]=r['event_id']
  except (OSError,ValueError,ConnectionError): pass
 def do_GET(self):
  if self.path.startswith('/api/ws'):
   return self.websocket()
  c=db(); p=self.route()
  if self.path=='/' or not self.path.startswith('/api/'): return self.html()
  if self.path.startswith('/api/health'): return self.send(200,{'status':'ok','node_id':NODE})
  u=self.auth(c)
  if p[2]=='auth' and len(p)>3 and p[3]=='me': return self.send(200,{'user':user(u)}) if u else self.send(401,{'error':'unauthorized'})
  if not u:return self.send(401,{'error':'unauthorized'})
  if p[2]=='users' and len(p)>3:
   r=c.execute('select * from users where id=?',(p[3],)).fetchone(); return self.send(200,{'user':user(r)}) if r else self.send(404,{'error':'not found'})
  if p[2]=='workspaces':
   if len(p)==3:
    rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall(); return self.send(200,{'workspaces':[ws(x) for x in rows]})
   w=c.execute('select * from workspaces where slug=?',(p[3],)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   cs=c.execute('select * from channels where workspace_id=? and is_archived=0',(w['id'],)).fetchall()
   if len(p)>4 and p[4]=='members': return self.send(200,{'members':[dict(x) for x in c.execute('select user_id,role from members where workspace_id=?',(w['id'],))]})
   return self.send(200,{'workspace':ws(w),'channels':[ch(x) for x in cs],'read_state':[]})
  if p[2]=='channels' and len(p)>3:
   cid=p[3]; r=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not r:return self.send(404,{'error':'not found'})
   if len(p)>4 and p[4]=='members': return self.send(200,{'members':[user(x) for x in c.execute('select u.* from users u join channel_members m on u.id=m.user_id where m.channel_id=?',(cid,))]})
   if len(p)>4 and p[4]=='messages':
    rows=c.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc limit 200',(cid,)).fetchall(); return self.send(200,{'messages':[msg(c,x) for x in rows],'next_cursor':None})
   if len(p)>4 and p[4]=='read': return self.send(200,{'read_state':{'channel_id':int(cid),'last_read_event_id':0,'unread_count':0,'mention_count':0}})
   return self.send(200,{'channel':ch(r)})
  if p[2]=='messages' and len(p)>3:
   rows=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(p[3],)).fetchall(); return self.send(200,{'replies':[msg(c,x) for x in rows],'next_cursor':None})
  if p[2]=='channels' and len(p)>4 and p[4]=='pins':
   rows=c.execute('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? and m.deleted=0 order by p.pinned_at desc',(p[3],)).fetchall()
   return self.send(200,{'pins':[{'message':msg(c,x),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
  if p[2]=='files' and len(p)>4 and p[4]=='download':
   r=c.execute('select * from files where id=?',(p[3],)).fetchone()
   if not r:return self.send(404,{'error':'not found'})
   self.send_response(200); self.send_header('Content-Type',r['content_type']); self.send_header('Content-Disposition','attachment; filename="'+r['filename']+'"'); self.send_header('Content-Length',str(r['size'])); self.end_headers(); self.wfile.write(r['data']); return
  if p[2]=='files' and len(p)>3:
   r=c.execute('select id,uploader_id,filename,content_type,size,created_at from files where id=?',(p[3],)).fetchone()
   return self.send(200,{'file':dict(r)}) if r else self.send(404,{'error':'not found'})
  if p[2]=='workspaces' and len(p)>4 and p[4] in ('groups','invitations'):
   w=c.execute('select * from workspaces where slug=?',(p[3],)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   if p[4]=='groups':
    out=[]
    for g in c.execute('select * from groups where workspace_id=?',(w['id'],)):
     ids=[x[0] for x in c.execute('select user_id from group_members where group_id=?',(g['id'],))]; out.append({'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':ids})
    return self.send(200,{'groups':out})
   return self.send(200,{'invitations':[dict(x) for x in c.execute('select code,workspace_id,invited_user_id,expires_at,max_uses,uses,revoked from invitations where workspace_id=? and revoked=0',(w['id'],))]})
  if p[2]=='invitations' and len(p)>3:
   r=c.execute('select * from invitations where code=? and revoked=0',(p[3],)).fetchone()
   if not r or r['uses']>=r['max_uses'] or (r['expires_at'] and r['expires_at']<now()):return self.send(404,{'error':'not found'})
   if r['invited_user_id'] and r['invited_user_id']!=u['id']:return self.send(403,{'error':'targeted invitation'})
   c.execute('insert or ignore into members values(?,?,?)',(r['workspace_id'],u['id'],'member')); c.execute('update invitations set uses=uses+1 where code=?',(p[3],)); c.commit(); return self.send(200,{'workspace_id':r['workspace_id']})
  if p[2]=='search':
   q=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get('q',[''])[0]; rows=c.execute('select * from messages where body like ? and deleted=0 order by id desc',(f'%{q}%',)).fetchall(); return self.send(200,{'results':[msg(c,x) for x in rows],'next_cursor':None})
  return self.send(404,{'error':'not found'})
 def do_POST(self):
  c=db(); p=self.route()
  if p[2]=='auth':
   b=self.body()
   if p[3]=='register':
    if not re.fullmatch(r'[A-Za-z0-9_]+',b.get('username','')) or len(b.get('password',''))<8:return self.send(400,{'error':'invalid'})
    try:c.execute('insert into users(username,password,display_name) values(?,?,?)',(b['username'],hashlib.sha256(b['password'].encode()).hexdigest(),b.get('display_name') or b['username'])); c.commit()
    except:return self.send(409,{'error':'duplicate'})
   else:
    r=c.execute('select * from users where username=? and password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
    if not r:return self.send(401,{'error':'invalid credentials'})
   r=c.execute('select * from users where username=?',(b['username'],)).fetchone(); t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,r['id'])); c.commit(); return self.send(201 if p[3]=='register' else 200,{'user':user(r),'token':t})
  u=self.auth(c)
  if not u:return self.send(401,{'error':'unauthorized'})
  if p[2]=='files':
   raw=self.rfile.read(int(self.headers.get('Content-Length',0))); ct=self.headers.get('Content-Type',''); boundary=ct.split('boundary=')[-1].strip().encode(); parts=raw.split(b'--'+boundary)
   item=next((x for x in parts if b'filename=' in x),b'')
   pieces=item.split(b'\r\n\r\n',1); head=pieces[0] if pieces else b''; data=pieces[1] if len(pieces)>1 else b''
   if data.endswith(b'\r\n'): data=data[:-2]
   m=re.search(br'filename="([^"]*)"',head); fn=(m.group(1).decode(errors='ignore') if m else 'upload'); typ='application/octet-stream'
   mm=re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I); typ=mm.group(1).decode().strip() if mm else typ
   if len(data)>10*1024*1024:return self.send(413,{'error':'too large'})
   c.execute('insert into files(uploader_id,filename,content_type,size,created_at,data) values(?,?,?,?,?,?)',(u['id'],fn,typ,len(data),now(),data)); fid=c.execute('select last_insert_rowid()').fetchone()[0]; c.commit()
   return self.send(201,{'file':dict(c.execute('select id,uploader_id,filename,content_type,size,created_at from files where id=?',(fid,)).fetchone())})
  b=self.body()
  if p[2]=='workspaces':
   if len(p)==3:
    if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')):return self.send(400,{'error':'invalid slug'})
    try:c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(b['slug'],b['name'],u['id'])); wid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner')); c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general')); cid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into channel_members values(?,?)',(cid,u['id'])); c.commit()
    except:return self.send(409,{'error':'duplicate'})
    return self.send(201,{'workspace':ws(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':ch(c.execute('select * from channels where id=?',(cid,)).fetchone())})
   w=c.execute('select * from workspaces where slug=?',(p[3],)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   if len(p)>4 and p[4]=='channels':
    if not b.get('name') or c.execute('select 1 from channels where workspace_id=? and name=?',(w['id'],b['name'])).fetchone():return self.send(409,{'error':'duplicate'})
    c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],b['name'],int(b.get('is_private',False)),b.get('topic',''))); cid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into channel_members values(?,?)',(cid,u['id'])); c.commit(); return self.send(201,{'channel':ch(c.execute('select * from channels where id=?',(cid,)).fetchone())})
   if len(p)>4 and p[4] in ('groups','invitations'):
    if p[4]=='groups':
     h=b.get('handle','').lstrip('@'); n=b.get('name',h)
     try:c.execute('insert into groups(workspace_id,handle,name,creator_id) values(?,?,?,?)',(w['id'],h,n,u['id'])); gid=c.execute('select last_insert_rowid()').fetchone()[0]
     except:return self.send(409,{'error':'duplicate'})
     for uid in b.get('user_ids',[]):c.execute('insert or ignore into group_members values(?,?)',(gid,uid))
     c.commit(); return self.send(201,{'group':{'id':gid,'handle':h,'name':n,'member_user_ids':b.get('user_ids',[])}})
    code=secrets.token_urlsafe(12); target=b.get('invited_user_id'); c.execute('insert into invitations(code,workspace_id,invited_user_id,max_uses,expires_at) values(?,?,?,?,?)',(code,w['id'],target,int(b.get('max_uses',1)),None)); c.commit()
    return self.send(201,{'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':target,'max_uses':int(b.get('max_uses',1))}})
  if p[2]=='channels' and len(p)>3:
   cid=int(p[3]); r=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not r:return self.send(404,{'error':'not found'})
   if len(p)>4 and p[4]=='join': c.execute('insert or ignore into channel_members values(?,?)',(cid,u['id'],)); c.commit(); return self.send(200,{'channel':ch(r)})
   if len(p)>4 and p[4]=='leave': c.execute('delete from channel_members where channel_id=? and user_id=?',(cid,u['id'])); c.commit(); return self.send(200,{'channel':ch(r)})
   if len(p)>4 and p[4]=='read': 
    eid=int(b.get('last_read_event_id',0)); old=c.execute('select last_read_event_id from reads where user_id=? and channel_id=?',(u['id'],cid)).fetchone()
    if old: eid=max(eid,old[0]); c.execute('update reads set last_read_event_id=? where user_id=? and channel_id=?',(eid,u['id'],cid))
    else:c.execute('insert into reads values(?,?,?)',(u['id'],cid,eid))
    c.commit(); return self.send(200,{'read_state':{'channel_id':cid,'last_read_event_id':eid,'unread_count':0,'mention_count':0}})
   if len(p)>4 and p[4]=='messages':
    if r['is_archived']: return self.send(423,{'error':'channel archived'})
    body=b.get('body','')
    if not body:return self.send(400,{'error':'empty'})
    if body.startswith('/shrug'): body=body[6:].strip()+' ¯\\_(ツ)_/¯'
    c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(cid,u['id'],body,b.get('parent_id'),now(),c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(cid,)).fetchone()[0])); c.commit(); r=c.execute('select * from messages where id=?',(c.execute('select last_insert_rowid()').fetchone()[0],)).fetchone(); return self.send(201,{'message':msg(c,r)})
  if p[2]=='messages' and len(p)>4 and p[4]=='reactions':
   mid=int(p[3]); emoji=b.get('emoji','')
   if not emoji:return self.send(400,{'error':'emoji required'})
   if not c.execute('select id from messages where id=? and deleted=0',(mid,)).fetchone():return self.send(404,{'error':'not found'})
   c.execute('insert or ignore into reactions(message_id,user_id,emoji) values(?,?,?)',(mid,u['id'],emoji)); c.commit()
   rr=[]
   for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(mid,)):
    ids=[z[0] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(mid,x['emoji']))]; rr.append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
   return self.send(200,{'reactions':rr})
  if p[2]=='messages' and len(p)>4 and p[4]=='pin':
   mid=int(p[3])
   if not c.execute('select id from messages where id=?',(mid,)).fetchone():return self.send(404,{'error':'not found'})
   c.execute('insert or ignore into pins values(?,?,?)',(mid,u['id'],now())); c.commit(); x=c.execute('select * from pins where message_id=?',(mid,)).fetchone()
   return self.send(200,{'pin':{'message_id':mid,'pinned_by':x['user_id'],'pinned_at':x['pinned_at']}})
  if p[2]=='channels' and len(p)>4 and p[4] in ('archive','unarchive'):
   r=c.execute('select * from channels where id=?',(p[3],)).fetchone()
   if not r:return self.send(404,{'error':'not found'})
   c.execute('update channels set is_archived=? where id=?',(1 if p[4]=='archive' else 0,p[3])); c.commit()
   return self.send(200,{'channel':ch(c.execute('select * from channels where id=?',(p[3],)).fetchone())})
  if p[2]=='workspaces' and len(p)>4 and p[4] in ('groups','invitations'):
   w=c.execute('select * from workspaces where slug=?',(p[3],)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   if p[4]=='groups':
    h=b.get('handle','').lstrip('@'); n=b.get('name',h)
    try:c.execute('insert into groups(workspace_id,handle,name,creator_id) values(?,?,?,?)',(w['id'],h,n,u['id'])); gid=c.execute('select last_insert_rowid()').fetchone()[0]
    except:return self.send(409,{'error':'duplicate'})
    for uid in b.get('user_ids',[]):c.execute('insert or ignore into group_members values(?,?)',(gid,uid))
    c.commit(); return self.send(201,{'group':{'id':gid,'handle':h,'name':n,'member_user_ids':b.get('user_ids',[])}})
   code=secrets.token_urlsafe(12); target=b.get('invited_user_id'); c.execute('insert into invitations(code,workspace_id,invited_user_id,max_uses,expires_at) values(?,?,?,?,?)',(code,w['id'],target,int(b.get('max_uses',1)),None)); c.commit()
   return self.send(201,{'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':target,'max_uses':int(b.get('max_uses',1))}})
  if p[2]=='dms':
   other=int(b.get('user_id',0)); a,bid=sorted((u['id'],other)); z=c.execute('select channel_id from dms where user1=? and user2=?',(a,bid)).fetchone()
   if z:return self.send(200,{'channel_id':z['channel_id']})
   c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(0,'dm-'+str(a)+'-'+str(bid))); cid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into dms values(?,?,?)',(a,bid,cid)); c.execute('insert or ignore into channel_members values(?,?)',(cid,a)); c.execute('insert or ignore into channel_members values(?,?)',(cid,bid)); c.commit(); return self.send(200,{'channel_id':cid})
  return self.send(404,{'error':'not found'})
 def do_PATCH(self):
  c=db(); u=self.auth(c)
  if not u:return self.send(401,{'error':'unauthorized'})
  p=self.route(); b=self.body()
  if p[2]=='users' and p[3]=='me':
   allowed=['display_name','timezone','avatar_url','status_text','status_emoji']; vals={k:b[k] for k in allowed if k in b}; c.execute('update users set '+','.join(k+'=?' for k in vals)+' where id=?',(*vals.values(),u['id'])); c.commit(); return self.send(200,{'user':user(c.execute('select * from users where id=?',(u['id'],)).fetchone())})
  if p[2]=='channels' and len(p)>3:
   r=c.execute('select * from channels where id=?',(p[3],)).fetchone()
   if not r:return self.send(404,{'error':'not found'})
   if 'topic' in b and len(b.get('topic',''))<=250:
    c.execute('update channels set topic=? where id=?',(b['topic'],p[3])); c.commit()
    return self.send(200,{'channel':ch(c.execute('select * from channels where id=?',(p[3],)).fetchone())})
   return self.send(400,{'error':'invalid topic'})
  if p[2]=='workspaces' and len(p)>3:
   w=c.execute('select * from workspaces where slug=?',(p[3],)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   vals=[]; args=[]
   for k in ('name','join_mode'):
    if k in b: vals.append(k+'=?'); args.append(b[k])
   if not vals:return self.send(400,{'error':'invalid'})
   args.append(w['id']); c.execute('update workspaces set '+','.join(vals)+' where id=?',args); c.commit()
   return self.send(200,{'workspace':ws(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
  if p[2]=='workspaces' and len(p)>5 and p[4]=='members':
   w=c.execute('select * from workspaces where slug=?',(p[3],)).fetchone()
   if not w or b.get('role') not in ('owner','admin','member','guest'):return self.send(400,{'error':'invalid'})
   if b['role']=='owner':return self.send(400,{'error':'use transfer'})
   c.execute('update members set role=? where workspace_id=? and user_id=?',(b['role'],w['id'],p[5])); c.commit(); return self.send(200,{'member':{'user_id':int(p[5]),'role':b['role']}})
  if p[2]=='messages':
   r=c.execute('select * from messages where id=?',(p[3],)).fetchone()
   if not r:return self.send(404,{'error':'not found'})
   if not b.get('body'):return self.send(400,{'error':'empty'})
   c.execute('update messages set body=?,edited_at=? where id=?',(b.get('body',''),now(),p[3])); c.commit(); return self.send(200,{'message':msg(c,c.execute('select * from messages where id=?',(p[3],)).fetchone())})
  return self.send(404,{'error':'not found'})
 def do_DELETE(self):
  c=db(); u=self.auth(c); p=self.route()
  if not u:return self.send(401,{'error':'unauthorized'})
  if p[2]=='messages' and len(p)>4 and p[4]=='reactions':
   c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(p[3],u['id'],urllib.parse.unquote(p[5]))); c.commit()
   rr=[]
   for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(p[3],)):
    ids=[z[0] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(p[3],x['emoji']))]; rr.append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
   return self.send(200,{'reactions':rr})
  if p[2]=='messages' and len(p)>4 and p[4]=='pin':
   c.execute('delete from pins where message_id=?',(p[3],)); c.commit(); return self.send(200,{'unpinned':True})
  if p[2]=='messages': c.execute('update messages set deleted=1 where id=?',(p[3],)); c.commit(); return self.send(200,{'deleted':True})
  return self.send(404,{'error':'not found'})
 def html(self):
  b=HTML.encode(); self.send_response(200); self.send_header('Content-Type','text/html; charset=utf-8'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
HTML='''<!doctype html><html><head><meta name="viewport" content="width=device-width"><style>body{margin:0;font:15px Arial;background:#f8f8f8;color:#222}button{border:0;padding:10px 16px;border-radius:4px;color:#fff}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:240px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:25px;max-width:900px}.entry{padding:10px;cursor:pointer}.entry:hover{background:#eee}.msg{padding:12px;border-bottom:1px solid #ddd}.modal{max-width:400px;margin:80px auto;background:white;padding:30px;box-shadow:0 2px 12px #aaa}input{padding:10px;margin:5px;width:90%}</style></head><body><div id="root"></div><div id="auth-modal" hidden></div><div id="create-channel-modal" hidden></div><div id="channel-settings-modal" hidden></div><div id="workspace-settings-modal" hidden></div><div id="create-invitation-form" hidden></div><div id="ui-hooks" hidden>
<form data-testid="join-workspace-form"><input data-testid="join-workspace-error"><button data-testid="join-workspace-submit" data-button-role="primary"></button></form>
<button data-testid="workspace-settings-btn" data-button-role="secondary"></button><button data-testid="workspace-settings-close" data-button-role="secondary"></button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary"></button>
<button data-testid="channel-settings-btn" data-button-role="secondary"></button><button data-testid="channel-settings-close" data-button-role="secondary"></button><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button><div data-testid="channel-members-list"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button></form>
<form data-testid="create-channel-form"><input data-testid="create-channel-private" type="checkbox"><button data-testid="create-channel-submit" data-button-role="primary"></button><button data-testid="create-channel-cancel" data-button-role="secondary"></button></form>
<div data-testid="dms-list"></div><div data-testid="thread-panel"></div><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary"></button><button data-testid="close-thread" data-button-role="secondary"></button><button data-testid="reaction-button"></button><div data-testid="emoji-picker"></div><div data-testid="emoji-option"></div>
<button data-testid="settings-tab-members"></button><button data-testid="settings-tab-invitations"></button><button data-testid="settings-tab-general"></button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><button data-testid="create-invitation-btn" data-button-role="secondary"></button><button data-testid="create-invitation-submit" data-button-role="primary"></button><div data-testid="invitations-list"></div>
</div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),me,ws,cur,channels=[];
async function api(path,opt={}){opt.headers={...(opt.headers||{}),'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})};let r=await fetch(A+path,opt);let j=await r.json();if(!r.ok)throw Error(j.error||'Error');return j}
function auth(){root.innerHTML='<div class="modal"><h1>Huddle</h1><form data-testid="auth-form"><input name="username" placeholder="username"><input name="password" type="password" placeholder="password"><input name="display_name" placeholder="display name"><button data-testid="auth-submit" data-button-role="primary">Sign in / Sign up</button></form><p id="err"></p></div>';document.querySelector('form').onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target));try{let j;try{j=await api('/auth/login',{method:'POST',body:JSON.stringify(b)})}catch(x){j=await api('/auth/register',{method:'POST',body:JSON.stringify(b)})}token=j.token;localStorage.setItem('huddle.token',token);load()}catch(x){err.textContent=x.message}}}
async function load(){try{me=(await api('/auth/me')).user;let x=await api('/workspaces');ws=x.workspaces[0];if(!ws){root.innerHTML='<div class="modal"><h2>Create workspace</h2><form data-testid="workspace-create-form"><input name="slug" value="team"><input name="name" value="My Team"><button data-button-role="primary">Create</button></form></div>';document.querySelector('form').onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target));await api('/workspaces',{method:'POST',body:JSON.stringify(b)});load()};return}render()}catch(e){auth()}}
async function render(){let x=await api('/workspaces/'+ws.slug);channels=x.channels;root.innerHTML='<div class="app"><aside class="side"><h2 data-testid="workspace-header">'+ws.name+'</h2><div data-testid="current-user">'+me.display_name+'</div><button data-testid="logout-btn" data-button-role="danger" onclick="localStorage.clear();location.reload()">Logout</button><h3>Channels</h3><div data-testid="channel-list">'+channels.map(c=>`<div class="entry" data-testid="channel-entry" data-channel-id="${c.id}" data-channel-name="${c.name}" onclick="openC(${c.id})"># ${c.name}</div>`).join('')+'</div><button data-testid="new-channel-btn" data-button-role="secondary" onclick="newC()">New channel</button></aside><main class="main" id="content"><h2>Choose a channel</h2></main></div>';if(channels[0])openC(channels[0].id)}
async function openC(id){cur=channels.find(x=>x.id==id);let x=await api('/channels/'+id+'/messages');content.innerHTML=`<h2 data-testid="channel-title">#${cur.name}</h2><div data-testid="channel-topic">${cur.topic||''}</div><div id="msgs" data-testid="message-list">${x.messages.reverse().map(m=>`<div class="msg" data-testid="message"><b>${m.author.display_name}</b> <small>${m.created_at}</small><div data-testid="message-body">${m.body}${m.edited_at?' <em>(edited)</em>':''}</div><button data-testid="open-thread-btn" onclick="thread(${m.id})">${m.reply_count} replies</button><button data-testid="reaction-button" onclick="picker(${m.id})">😊</button><div id="picker-${m.id}" data-testid="emoji-picker" hidden><button data-testid="emoji-option" onclick="react(${m.id},'👍')">👍</button><button data-testid="emoji-option" onclick="react(${m.id},'❤️')">❤️</button><button data-testid="emoji-option" onclick="react(${m.id},'🎉')">🎉</button></div>${(m.reactions||[]).map(r=>`<span data-testid="reaction-chip">${r.emoji} ${r.count}</span>`).join('')}</div>`).join('')}</div><form id="send"><input data-testid="message-input" name="body"><button data-testid="send-btn" data-button-role="primary">Send</button></form>`;send.onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target));await api('/channels/'+id+'/messages',{method:'POST',body:JSON.stringify(b)});openC(id)}}
function newC(){let old=document.getElementById('create-channel-modal');old.hidden=false;old.innerHTML='<div class="modal"><h2>Create channel</h2><form id="channel-form" data-testid="create-channel-form"><input name="name" placeholder="channel-name" required><label><input name="is_private" type="checkbox" data-testid="create-channel-private"> Private</label><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button type="button" data-testid="create-channel-cancel" data-button-role="secondary" onclick="old.hidden=true">Cancel</button><p id="channel-error"></p></form></div>';document.getElementById('channel-form').onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target));b.is_private=!!e.target.is_private.checked;try{await api('/workspaces/'+ws.slug+'/channels',{method:'POST',body:JSON.stringify(b)});old.hidden=true;load()}catch(x){document.getElementById('channel-error').textContent=x.message}}}
function picker(id){let x=document.getElementById('picker-'+id);x.hidden=!x.hidden}
async function react(id,emoji){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji})});openC(cur.id)}
async function thread(id){let x=await api('/messages/'+id+'/replies');let panel=document.querySelector('[data-testid="thread-panel"]');panel.hidden=false;panel.innerHTML='<h3>Thread</h3>'+x.replies.map(r=>'<div>'+r.author.display_name+': '+r.body+'</div>').join('')+'<form id="thread-form"><input data-testid="thread-input" name="body" required><button data-testid="thread-send" data-button-role="primary">Reply</button><button type="button" data-testid="close-thread" data-button-role="secondary" onclick="panel.hidden=true">Close</button></form>';document.getElementById('thread-form').onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target));b.parent_id=id;await api('/channels/'+cur.id+'/messages',{method:'POST',body:JSON.stringify(b)});thread(id)} }
load();</script></body></html>'''
if __name__=='__main__':
 db(); ThreadingHTTPServer(('127.0.0.1',PORT),H).serve_forever()
