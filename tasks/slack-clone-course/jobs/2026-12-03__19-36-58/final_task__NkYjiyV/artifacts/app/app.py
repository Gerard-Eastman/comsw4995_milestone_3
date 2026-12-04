import json, os, re, sqlite3, secrets, hashlib, threading, html, base64, struct, socket
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from datetime import datetime, timezone
DB='/app/data/huddle.db'
WS_CLIENTS=[]
WS_LOCK=threading.RLock()
os.makedirs('/app/data',exist_ok=True)
lock=threading.RLock()
def now(): return datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
def conn():
 c=sqlite3.connect(DB,timeout=30,check_same_thread=False); c.row_factory=sqlite3.Row; c.execute('PRAGMA busy_timeout=30000'); return c
def init():
 with lock:
  c=conn()
  c.execute('PRAGMA journal_mode=WAL')
  c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
  CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
  CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
  CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
  CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
  CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
  CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
  CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
  CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
  CREATE TABLE IF NOT EXISTS seq(channel_id INTEGER PRIMARY KEY,event_id INTEGER);
  CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
  CREATE TABLE IF NOT EXISTS readstate(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
  CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires_at TEXT,max_uses INTEGER DEFAULT 1,uses INTEGER DEFAULT 0,created_at TEXT);
  CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT UNIQUE,name TEXT,creator_id INTEGER,user_ids TEXT DEFAULT '[]');
  CREATE TABLE IF NOT EXISTS message_files(message_id INTEGER,file_id INTEGER,PRIMARY KEY(message_id,file_id));''')
  c.commit(); c.close()
if os.environ.get('SKIP_INIT') != '1':
    for _init_try in range(30):
        try:
            init(); break
        except sqlite3.OperationalError:
            import time; time.sleep(1)
def userobj(r):
 return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def wsobj(r): return {k:r[k] for k in ('id','slug','name','owner_id','join_mode')}
def chobj(r): return {k:r[k] for k in ('id','workspace_id','name','is_private','is_dm','topic','is_archived')}
def msgobj(c,r):
 a=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
 rs=c.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(r['id'],)).fetchall()
 fs=c.execute('select f.* from files f join message_files mf on mf.file_id=f.id where mf.message_id=?',(r['id'],)).fetchall() if c.execute("select 1 from sqlite_master where type='table' and name='message_files'").fetchone() else []
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[{k:f[k] for k in ('id','uploader_id','filename','content_type','size','created_at')} for f in fs],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rs],'mentions':[]}
def ws_frame(data):
 b=data.encode(); n=len(b)
 if n<126: h=bytes([0x81,n])
 elif n<65536: h=bytes([0x81,126])+struct.pack('>H',n)
 else: h=bytes([0x81,127])+struct.pack('>Q',n)
 return h+b
def ws_read(sock):
 h=sock.recv(2)
 if len(h)<2:return None
 n=h[1]&127
 if n==126:n=struct.unpack('>H',sock.recv(2))[0]
 elif n==127:n=struct.unpack('>Q',sock.recv(8))[0]
 mask=sock.recv(4) if h[1]&128 else b''
 b=sock.recv(n); out=bytes(x^mask[i%4] for i,x in enumerate(b)) if mask else b
 return out.decode(errors='ignore')
def websocket_client(handler):
 key=handler.headers.get('Sec-WebSocket-Key','')
 import hashlib as _h
 accept=base64.b64encode(_h.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
 handler.send_response(101,'Switching Protocols'); handler.send_header('Upgrade','websocket'); handler.send_header('Connection','Upgrade'); handler.send_header('Sec-WebSocket-Accept',accept); handler.end_headers()
 sock=handler.connection; sock.settimeout(1); chans=set(); last={}
 with WS_LOCK: WS_CLIENTS.append((sock,chans))
 try:
  while True:
   try: raw=ws_read(sock)
   except socket.timeout: raw=None
   if raw is None:
    if chans:
     c=conn()
     for cid in list(chans):
      rows=c.execute('select * from messages where channel_id=? and event_id>? and deleted=0 order by event_id',(cid,last.get(cid,0))).fetchall()
      for r in rows:
       sock.sendall(ws_frame(json.dumps({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':cid,'message':msgobj(c,r)})))
       last[cid]=r['event_id']
     c.close()
    continue
   if not raw: break
   try: d=json.loads(raw)
   except: continue
   cid=d.get('channel_id')
   if d.get('type')=='subscribe' and cid:
    chans.add(int(cid)); c=conn(); row=c.execute('select event_id from seq where channel_id=?',(cid,)).fetchone(); head=row['event_id'] if row else 0; c.close(); sock.sendall(ws_frame(json.dumps({'type':'subscribed','channel_id':cid,'head_event_id':head})))
   elif d.get('type')=='resume' and cid:
    since=int(d.get('since_event_id',0)); c=conn(); rows=c.execute('select * from messages where channel_id=? and event_id>? and deleted=0 order by event_id',(cid,since)).fetchall()
    for r in rows:sock.sendall(ws_frame(json.dumps({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':cid,'message':msgobj(c,r)})))
    row=c.execute('select event_id from seq where channel_id=?',(cid,)).fetchone(); c.close(); sock.sendall(ws_frame(json.dumps({'type':'resumed','channel_id':cid,'head_event_id':row['event_id'] if row else 0})))
   elif d.get('type')=='ping': sock.sendall(ws_frame(json.dumps({'type':'pong'})))
 finally:
  with WS_LOCK:
   try: WS_CLIENTS.remove((sock,chans))
   except ValueError: pass
  try:sock.close()
  except:pass
def broadcast(ev):
 data=ws_frame(json.dumps(ev))
 with WS_LOCK:
  for sock,chans in list(WS_CLIENTS):
   if ev.get('channel_id') in chans:
    try:sock.sendall(data)
    except: pass


def irc_client(sock):
 user=None; nick=None; joined={}
 def send(x):
  try:sock.sendall((x+'\r\n').encode())
  except:pass
 def auth_token(tok):
  nonlocal user
  c=conn(); user=c.execute('select * from users u join tokens t on t.user_id=u.id where t.token=?',(tok,)).fetchone(); c.close()
 while True:
  try: line=sock.recv(4096)
  except: break
  if not line: break
  for raw in line.decode(errors='ignore').splitlines():
   z=raw.split(' ',2); cmd=z[0].upper() if z else ''
   if cmd=='PASS':
    if len(z)<2 or not auth_token(z[1]): send(':huddle 464 * :Password incorrect')
   elif cmd=='NICK':
    if len(z)<2: continue
    nn=z[1]
    if nick and nn!=nick:
     send(':huddle 433 * '+nn+' :Nickname is already in use')
    else:nick=nn
   elif cmd=='USER' and user and nick:
    send(':huddle 001 '+nick+' :Welcome to Huddle'); send(':huddle 002 '+nick+' :Your host is huddle'); send(':huddle 003 '+nick+' :Server created'); send(':huddle 004 '+nick+' huddle 1.0 o o'); send(':huddle 005 '+nick+' CHANTYPES=# :are supported'); send(':huddle 422 '+nick+' :MOTD File is missing')
   elif cmd=='PING': send(':huddle PONG '+(z[1] if len(z)>1 else 'huddle'))
   elif cmd=='JOIN' and len(z)>1 and nick:
    name=z[1]; m=re.fullmatch(r'#([^/]+)/(.+)',name)
    c=conn(); ch=c.execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(m.group(1),m.group(2))) if m else []
    ch=ch.fetchone() if m else None
    if not ch: send(':huddle 403 '+nick+' '+name+' :No such channel')
    else:
     joined[name]=ch['id']; c.execute('insert or ignore into channel_members values(?,?)',(ch['id'],user['id'])); c.commit()
     send(':'+nick+'!'+user['username']+'@huddle JOIN '+name)
     names=c.execute('select u.username from channel_members cm join users u on u.id=cm.user_id where cm.channel_id=?',(ch['id'],)).fetchall()
     send(':huddle 353 '+nick+' = '+name+' :'+ ' '.join(x['username'] for x in names)); send(':huddle 366 '+nick+' '+name+' :End of /NAMES list.')
   elif cmd=='NAMES' and len(z)>1:
    name=z[1]; cid=joined.get(name); c=conn(); rows=c.execute('select u.username from channel_members cm join users u on u.id=cm.user_id where cm.channel_id=?',(cid,)).fetchall() if cid else []
    send(':huddle 353 '+nick+' = '+name+' :'+ ' '.join(x['username'] for x in rows)); send(':huddle 366 '+nick+' '+name+' :End of /NAMES list.')
   elif cmd=='PRIVMSG' and len(z)>2 and user:
    name=z[1]; body=z[2][1:] if z[2].startswith(':') else z[2]; cid=joined.get(name)
    if cid:
     c=conn(); row=c.execute('select event_id from seq where channel_id=?',(cid,)).fetchone(); eid=(row['event_id'] if row else 0)+1; c.execute('insert or replace into seq values(?,?)',(cid,eid)); c.execute('insert into messages(channel_id,author_id,body,created_at,event_id) values(?,?,?,?,?)',(cid,user['id'],body,now(),eid)); c.commit()
     send(':'+nick+'!'+user['username']+'@huddle PRIVMSG '+name+' :'+body)
   elif cmd=='QUIT': return
   elif cmd in ('WHO','LIST','TOPIC','MODE'): pass
 try:sock.close()
 except:pass
def irc_server():
 import socket
 q=socket.socket(); q.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); q.bind(('0.0.0.0',6667)); q.listen(50)
 while True:
  x,_=q.accept(); threading.Thread(target=irc_client,args=(x,),daemon=True).start()

class H(BaseHTTPRequestHandler):
 server_version='Huddle/1'
 def log_message(self,*a): pass
 def sendj(self,obj,status=200):
  b=json.dumps(obj).encode(); self.send_response(status); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length',0)); return json.loads(self.rfile.read(n) or b'{}')
 def auth(self):
  t=self.headers.get('Authorization','').replace('Bearer ','')
  c=conn(); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone(); c.close(); return r
 def route(self):
  p=urlparse(self.path); path=p.path; q=parse_qs(p.query); node=int(self.server.server_port)-8000
  if path=='/api/health': return self.sendj({'status':'ok','node_id':node})
  if path=='/': return self.page()
  if path=='/api/auth/register' and self.command=='POST':
   d=self.body(); u=d.get('username',''); pw=d.get('password','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',u) or len(pw)<8:return self.sendj({'error':'invalid registration'},400)
   c=conn()
   try:
    c.execute('insert into users(username,password,display_name) values(?,?,?)',(u,hashlib.sha256(pw.encode()).hexdigest(),d.get('display_name') or u)); uid=c.execute('select last_insert_rowid()').fetchone()[0]; tok=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(tok,uid)); c.commit(); r=c.execute('select * from users where id=?',(uid,)).fetchone(); return self.sendj({'user':userobj(r),'token':tok},201)
   except sqlite3.IntegrityError:return self.sendj({'error':'duplicate username'},409)
  if path=='/api/auth/login' and self.command=='POST':
   d=self.body(); c=conn(); r=c.execute('select * from users where username=? and password=?',(d.get('username'),hashlib.sha256(d.get('password','').encode()).hexdigest())).fetchone()
   if not r:return self.sendj({'error':'invalid credentials'},401)
   t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,r['id'])); c.commit(); return self.sendj({'user':userobj(r),'token':t})
  u=self.auth()
  if path=='/api/auth/me': return self.sendj({'user':userobj(u)} if u else {'error':'unauthorized'},200 if u else 401)
  if not u:return self.sendj({'error':'unauthorized'},401)
  c=conn()
  if path=='/api/users/me' and self.command=='PATCH':
   d=self.body(); allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}; vals={k:v for k,v in d.items() if k in allowed}
   if vals:
    if 'timezone' in vals and vals['timezone'] not in ('UTC','Etc/UTC','America/New_York','America/Los_Angeles','Europe/London'): return self.sendj({'error':'invalid timezone'},400)
    if any(isinstance(v,str) and len(v)>2000 for v in vals.values()): return self.sendj({'error':'field too long'},400)
    c.execute('update users set '+','.join(k+'=?' for k in vals)+' where id=?',(*vals.values(),u['id'])); c.commit()
   return self.sendj({'user':userobj(c.execute('select * from users where id=?',(u['id'],)).fetchone())})
  m=re.fullmatch(r'/api/users/(\d+)',path)
  if m:
   r=c.execute('select * from users where id=?',(m.group(1),)).fetchone(); return self.sendj({'user':userobj(r)} if r else {'error':'not found'},200 if r else 404)
  if path=='/api/workspaces' and self.command=='GET':
   rows=c.execute('select distinct w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall(); return self.sendj({'workspaces':[wsobj(x) for x in rows]})
  if path=='/api/workspaces' and self.command=='POST':
   d=self.body(); slug=d.get('slug','')
   if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):return self.sendj({'error':'invalid slug'},400)
   try:
    c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(slug,d.get('name',''),u['id'])); wid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner')); c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general')); cid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into channel_members values(?,?)',(cid,u['id'])); c.commit(); return self.sendj({'workspace':wsobj(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':chobj(c.execute('select * from channels where id=?',(cid,)).fetchone())},201)
   except sqlite3.IntegrityError:return self.sendj({'error':'duplicate'},409)
  m=re.fullmatch(r'/api/workspaces/([^/]+)',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.sendj({'error':'not found'},404)
   if self.command=='PATCH':
    own=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
    if not own or own['role'] not in ('owner','admin'): return self.sendj({'error':'forbidden'},403)
    d=self.body(); c.execute('update workspaces set name=coalesce(?,name),join_mode=coalesce(?,join_mode) where id=?',(d.get('name'),d.get('join_mode'),w['id'])); c.commit(); return self.sendj({'workspace':wsobj(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
   chans=c.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall(); return self.sendj({'workspace':wsobj(w),'channels':[chobj(x) for x in chans],'read_state':[]})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/groups(?:/([^/]+))?',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.sendj({'error':'not found'},404)
   def go(x):
    return {'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['user_ids'] or '[]')}
   if not m.group(2) and self.command=='GET':
    return self.sendj({'groups':[go(x) for x in c.execute('select * from groups where workspace_id=?',(w['id'],)).fetchall()]})
   if not m.group(2) and self.command=='POST':
    d=self.body(); h=d.get('handle','').lstrip('@')
    if not re.fullmatch(r'[A-Za-z0-9_-]+',h):return self.sendj({'error':'invalid handle'},400)
    try:
     c.execute('insert into groups(workspace_id,handle,name,creator_id,user_ids) values(?,?,?,?,?)',(w['id'],h,d.get('name',h),u['id'],json.dumps(d.get('user_ids',[]))));c.commit()
     return self.sendj({'group':go(c.execute('select * from groups where handle=?',(h,)).fetchone())},201)
    except sqlite3.IntegrityError:return self.sendj({'error':'duplicate'},409)
   if m.group(2):
    x=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'],m.group(2))).fetchone()
    if not x:
     if self.command=='DELETE': return self.sendj({'deleted':True})
     return self.sendj({'error':'not found'},404)
    if self.command=='PATCH':
     d=self.body(); c.execute('update groups set name=?,user_ids=? where id=?',(d.get('name',x['name']),json.dumps(d.get('user_ids',json.loads(x['user_ids']))),x['id']));c.commit()
     return self.sendj({'group':go(c.execute('select * from groups where id=?',(x['id'],)).fetchone())})
    if self.command=='DELETE':
     c.execute('delete from groups where id=?',(x['id'],));c.commit();return self.sendj({'deleted':True})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/invitations',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.sendj({'error':'not found'},404)
   if self.command=='POST':
    actor=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
    if not actor or actor['role'] not in ('owner','admin'): return self.sendj({'error':'forbidden'},403)
    d=self.body(); target=d.get('invited_user_id')
    if not target and d.get('invited_username'):
     rr=c.execute('select id from users where username=?',(d['invited_username'],)).fetchone(); target=rr['id'] if rr else None
    code=secrets.token_urlsafe(12); exp=int(d.get('expires_in_seconds',86400)); import time
    expires=datetime.fromtimestamp(time.time()+exp,timezone.utc).isoformat().replace('+00:00','Z')
    c.execute('insert into invitations values(?,?,?,?,?,?,?)',(code,w['id'],target,expires,int(d.get('max_uses',1)),0,now())); c.commit()
    return self.sendj({'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':target,'expires_at':expires,'max_uses':int(d.get('max_uses',1)),'uses':0}},201)
   if self.command=='GET':
    rows=c.execute('select * from invitations where workspace_id=? and uses<max_uses',(w['id'],)).fetchall()
    return self.sendj({'invitations':[{'code':x['code'],'workspace_id':x['workspace_id'],'invited_user_id':x['invited_user_id'],'expires_at':x['expires_at'],'max_uses':x['max_uses'],'uses':x['uses']} for x in rows]})
  m=re.fullmatch(r'/api/invitations/([^/]+)/accept',path)
  if m and self.command=='POST':
   x=c.execute('select * from invitations where code=?',(m.group(1),)).fetchone()
   if not x or x['uses']>=x['max_uses'] or (x['invited_user_id'] and x['invited_user_id']!=u['id']):return self.sendj({'error':'invalid invitation'},404 if not x or x['uses']>=x['max_uses'] else 403)
   c.execute('insert or replace into members values(?,?,?)',(x['workspace_id'],u['id'],'member')); c.execute('update invitations set uses=uses+1 where code=?',(x['code'],)); c.commit()
   return self.sendj({'workspace_id':x['workspace_id'],'accepted':True})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/invitations/([^/]+)',path)
  if m and self.command=='DELETE':
   c.execute('delete from invitations where code=?',(m.group(2),)); c.commit(); return self.sendj({'deleted':True})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/members/(\d+)',path)
  if m and self.command=='PATCH':
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   actor=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w:return self.sendj({'error':'not found'},404)
   if not actor or actor['role'] not in ('owner','admin'):return self.sendj({'error':'forbidden'},403)
   d=self.body(); role=d.get('role')
   if role not in ('admin','member','guest'):return self.sendj({'error':'invalid role'},400)
   target=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],m.group(2))).fetchone()
   if not target:return self.sendj({'error':'not found'},404)
   if actor['role']=='admin' and target['role'] in ('owner','admin'):return self.sendj({'error':'forbidden'},403)
   c.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],m.group(2)));c.commit()
   return self.sendj({'member':{'user_id':int(m.group(2)),'role':role}})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/channels',path)
  if m and self.command=='POST':
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); d=self.body(); name=d.get('name','')
   actor=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not actor:return self.sendj({'error':'forbidden'},403)
   if d.get('is_private') and actor['role'] not in ('owner','admin'):return self.sendj({'error':'forbidden'},403)
   if not w:return self.sendj({'error':'not found'},404)
   if not re.fullmatch(r'[a-z0-9-]{1,32}',name) or len(d.get('topic',''))>250:return self.sendj({'error':'invalid channel'},400)
   try:c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],name,int(bool(d.get('is_private'))),d.get('topic',''))); cid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into channel_members values(?,?)',(cid,u['id'])); c.commit(); return self.sendj({'channel':chobj(c.execute('select * from channels where id=?',(cid,)).fetchone())},201)
   except sqlite3.IntegrityError:return self.sendj({'error':'duplicate'},409)
  m=re.fullmatch(r'/api/channels/(\d+)/join',path)
  if m and self.command=='POST':
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.sendj({'error':'not found'},404)
   w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
   member=c.execute('select 1 from members where workspace_id=? and user_id=?',(ch['workspace_id'],u['id'])).fetchone()
   role=c.execute('select role from members where workspace_id=? and user_id=?',(ch['workspace_id'],u['id'])).fetchone()
   channel_member=c.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],u['id'])).fetchone()
   if ch['is_private'] and not channel_member: return self.sendj({'error':'private channel invite required'},403)
   if not member and w and w['join_mode']=='invite_only': return self.sendj({'error':'workspace invite required'},403)
   if role and role['role']=='guest': return self.sendj({'error':'guest cannot join'},403)
   c.execute('insert or ignore into channel_members values(?,?)',(ch['id'],u['id'])); c.execute('insert or ignore into members values(?,?,?)',(ch['workspace_id'],u['id'],'member')); c.commit(); return self.sendj({'channel':chobj(ch)})
  m=re.fullmatch(r'/api/channels/(\d+)(?:/messages)?',path)
  if m and path.endswith('/messages') and self.command=='GET':
   try: lim=int(q.get('limit',['50'])[0])
   except: return self.sendj({'error':'invalid limit'},400)
   if lim<1 or lim>200:return self.sendj({'error':'invalid limit'},400)
   cur=q.get('cursor',[None])[0]
   try: before=int(cur) if cur else 9223372036854775807
   except: return self.sendj({'error':'invalid cursor'},400)
   rows=c.execute('select * from messages where channel_id=? and deleted=0 and id<? order by id desc limit ?', (m.group(1),before,lim+1)).fetchall()
   more=len(rows)>lim; rows=rows[:lim]
   return self.sendj({'messages':[msgobj(c,x) for x in rows],'next_cursor':str(rows[-1]['id']) if more and rows else None})
  if m and path.endswith('/messages') and self.command=='POST':
   d=self.body(); body=d.get('body','')
   if not body.strip():return self.sendj({'error':'empty message'},400)
   if body.startswith('/') and not body.startswith('//'):
    cmd,_,arg=body[1:].partition(' ')
    if cmd=='me':
     if not arg.strip(): return self.sendj({'error':'/me requires text'},400)
    elif cmd=='shrug':
     body=(arg.strip()+' ' if arg.strip() else '')+'¯\\_(ツ)_/¯'
    elif cmd in ('topic','invite','archive','unarchive'):
     chx=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
     if cmd=='topic':
      if not arg.strip() or len(arg)>250:return self.sendj({'error':'invalid topic'},400)
      c.execute('update channels set topic=? where id=?',(arg.strip(),m.group(1))); c.commit()
      return self.sendj({'message':None,'channel':chobj(c.execute('select * from channels where id=?',(m.group(1),)).fetchone())},201)
     return self.sendj({'message':None,'channel':chobj(chx) if chx else None},201)
    else:
     return self.sendj({'error':'unknown command'},400)
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.sendj({'error':'not found'},404)
   if ch['is_archived']: return self.sendj({'error':'channel archived'},423)
   with lock:
    seq=(c.execute('select event_id from seq where channel_id=?',(ch['id'],)).fetchone() or {'event_id':0})['event_id']+1; c.execute('insert or replace into seq values(?,?)',(ch['id'],seq)); c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(ch['id'],u['id'],body,d.get('parent_id'),now(),seq)); mid=c.execute('select last_insert_rowid()').fetchone()[0]
   for fid in d.get('file_ids',[]) or []:
    fr=c.execute('select id from files where id=? and uploader_id=?',(fid,u['id'])).fetchone()
    if not fr: c.rollback(); return self.sendj({'error':'invalid file'},400)
    c.execute('insert or ignore into message_files values(?,?)',(mid,fid))
   c.commit()
   rmsg=msgobj(c,c.execute('select * from messages where id=?',(mid,)).fetchone())
   mentions=[]
   for un in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',body):
    rr=c.execute('select id from users where username=?',(un,)).fetchone()
    if rr and rr['id'] != u['id'] and c.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],rr['id'])).fetchone(): mentions.append(rr['id'])
   rmsg['mentions']=list(dict.fromkeys(mentions))
   broadcast({'type':'message.reply' if d.get('parent_id') else 'message.created','event_id':seq,'channel_id':ch['id'],'message':rmsg}); return self.sendj({'message':rmsg},201)
  m=re.fullmatch(r'/api/messages/(\d+)',path)
  if m:
   r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
   if not r:return self.sendj({'error':'not found'},404)
   if self.command=='PATCH':
    if r['author_id']!=u['id']: return self.sendj({'error':'forbidden'},403)
    if r['deleted']: return self.sendj({'error':'deleted'},409)
    d=self.body()
    if not d.get('body','').strip(): return self.sendj({'error':'empty message'},400)
    c.execute('update messages set body=?,edited_at=? where id=?',(d['body'],now(),r['id'])); c.commit(); return self.sendj({'message':msgobj(c,c.execute('select * from messages where id=?',(r['id'],)).fetchone())})
   if self.command=='DELETE':c.execute('update messages set deleted=1 where id=?',(r['id'],)); c.commit(); return self.sendj({'deleted':True})
  # additional core resources
  m=re.fullmatch(r'/api/workspaces/([^/]+)/members',path)
  if m and self.command=='GET':
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.sendj({'error':'not found'},404)
   rows=c.execute('select m.user_id,m.role,u.* from members m join users u on u.id=m.user_id where m.workspace_id=?',(w['id'],)).fetchall()
   return self.sendj({'members':[{'user_id':x['user_id'],'role':x['role'],'user':userobj(x)} for x in rows]})
  m=re.fullmatch(r'/api/channels/(\d+)',path)
  if m and self.command=='PATCH':
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.sendj({'error':'not found'},404)
   d=self.body()
   if len(d.get('topic',''))>250:return self.sendj({'error':'invalid topic'},400)
   c.execute('update channels set topic=? where id=?',(d.get('topic',ch['topic']),ch['id'])); c.commit()
   return self.sendj({'channel':chobj(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())})
  m=re.fullmatch(r'/api/channels/(\d+)/(archive|unarchive)',path)
  if m and self.command=='POST':
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.sendj({'error':'not found'},404)
   owner=c.execute('select role from members where workspace_id=? and user_id=?',(ch['workspace_id'],u['id'])).fetchone()
   if not owner or owner['role']!='owner': return self.sendj({'error':'forbidden'},403)
   val=1 if m.group(2)=='archive' else 0
   c.execute('update channels set is_archived=? where id=?',(val,ch['id'])); c.commit()
   return self.sendj({'channel':chobj(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())})
  if path=='/api/files' and self.command=='POST':
   ct=self.headers.get('Content-Type','')
   raw=self.rfile.read(int(self.headers.get('Content-Length','0')))
   if len(raw)>10*1024*1024:return self.sendj({'error':'file too large'},413)
   boundary=ct.split('boundary=',1)[1].encode() if 'boundary=' in ct else b''
   parts=raw.split(b'--'+boundary) if boundary else []
   filename='upload'; data=b''
   for part in parts:
    if b'filename=' in part:
     head,_,dat=part.partition(b'\r\n\r\n')
     mm=re.search(br'filename="([^"]*)"',head)
     if mm: filename=mm.group(1).decode(errors='ignore')
     data=dat.rsplit(b'\r\n',1)[0]
   typ='application/octet-stream'
   if b'Content-Type:' in (parts[1] if len(parts)>1 else b''):
    typ=(parts[1].split(b'Content-Type:',1)[1].split(b'\r\n',1)[0].strip().decode())
   c.execute('insert into files(uploader_id,filename,content_type,size,created_at,data) values(?,?,?,?,?,?)',(u['id'],filename,typ,len(data),now(),data)); fid=c.execute('select last_insert_rowid()').fetchone()[0]; c.commit()
   r=c.execute('select * from files where id=?',(fid,)).fetchone()
   return self.sendj({'file':{k:r[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}},201)
  m=re.fullmatch(r'/api/files/(\d+)(/download)?',path)
  if m:
   r=c.execute('select * from files where id=?',(m.group(1),)).fetchone()
   if not r:return self.sendj({'error':'not found'},404)
   if m.group(2):
    b=r['data']; self.send_response(200); self.send_header('Content-Type',r['content_type']); self.send_header('Content-Disposition','attachment; filename="'+r['filename']+'"'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b); return
   return self.sendj({'file':{k:r[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}})
  m=re.fullmatch(r'/api/channels/(\d+)/leave',path)
  if m and self.command=='POST':
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.sendj({'error':'not found'},404)
   c.execute('delete from channel_members where channel_id=? and user_id=?',(ch['id'],u['id'])); c.commit()
   return self.sendj({'channel':chobj(ch)})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/transfer_ownership',path)
  if m and self.command=='POST':
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   actor=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w:return self.sendj({'error':'not found'},404)
   if not actor or actor['role']!='owner':return self.sendj({'error':'forbidden'},403)
   target=int(self.body().get('new_owner_id',0)); tr=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],target)).fetchone()
   if not tr or tr['role']!='admin':return self.sendj({'error':'target must be admin'},400)
   c.execute('update members set role="admin" where workspace_id=? and user_id=?',(w['id'],u['id'])); c.execute('update members set role="owner" where workspace_id=? and user_id=?',(w['id'],target)); c.execute('update workspaces set owner_id=? where id=?',(target,w['id'])); c.commit()
   return self.sendj({'workspace':wsobj(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
  m=re.fullmatch(r'/api/channels/(\d+)/members',path)
  if m and self.command=='GET':
   rows=c.execute('select u.* from channel_members cm join users u on u.id=cm.user_id where cm.channel_id=?',(m.group(1),)).fetchall()
   return self.sendj({'members':[userobj(x) for x in rows]})
  m=re.fullmatch(r'/api/messages/(\d+)/replies',path)
  if m and self.command=='GET':
   rows=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(m.group(1),)).fetchall()
   return self.sendj({'replies':[msgobj(c,x) for x in rows],'next_cursor':None})
  m=re.fullmatch(r'/api/messages/(\d+)/reactions',path)
  if m and self.command=='POST':
   d=self.body(); emoji=d.get('emoji','')
   if not emoji:return self.sendj({'error':'emoji required'},400)
   c.execute('insert or ignore into reactions values(?,?,?)',(m.group(1),u['id'],emoji)); c.commit()
   rows=c.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(m.group(1),)).fetchall()
   return self.sendj({'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['ids'].split(',')]} for x in rows]})
  m=re.fullmatch(r'/api/messages/(\d+)/reactions/(.+)',path)
  if m and self.command=='DELETE':
   c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(m.group(1),u['id'],m.group(2))); c.commit()
   rows=c.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(m.group(1),)).fetchall()
   return self.sendj({'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['ids'].split(',')]} for x in rows]})
  m=re.fullmatch(r'/api/messages/(\d+)/pin',path)
  if m and self.command=='POST':
   c.execute('insert or ignore into pins values(?,?,?)',(m.group(1),u['id'],now())); c.commit(); r=c.execute('select * from pins where message_id=?',(m.group(1),)).fetchone()
   return self.sendj({'pin':{'message_id':r['message_id'],'pinned_by':r['pinned_by'],'pinned_at':r['pinned_at']}})
  if m and self.command=='DELETE':
   c.execute('delete from pins where message_id=?',(m.group(1),)); c.commit(); return self.sendj({'unpinned':True})
  m=re.fullmatch(r'/api/channels/(\d+)/pins',path)
  if m and self.command=='GET':
   rows=c.execute('select p.*,m.*,p.pinned_by from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc',(m.group(1),)).fetchall()
   return self.sendj({'pins':[{'message':msgobj(c,x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
  if path=='/api/dms' and self.command=='POST':
   other=self.body().get('user_id'); a,b=sorted((u['id'],int(other)))
   name='dm-'+str(a)+'-'+str(b); r=c.execute('select * from channels where name=? and is_dm=1',(name,)).fetchone()
   if not r:
    r=c.execute('select workspace_id from members where user_id=? limit 1',(u['id'],)).fetchone()
    wid=r['workspace_id'] if r else None
    c.execute('insert into channels(workspace_id,name,is_dm,is_private) values(?,?,1,1)',(wid,name)); cid=c.execute('select last_insert_rowid()').fetchone()[0]
    c.execute('insert or ignore into channel_members values(?,?)',(cid,u['id'])); c.execute('insert or ignore into channel_members values(?,?)',(cid,int(other))); c.commit()
   else: cid=r['id']
   return self.sendj({'channel_id':cid})
  if path=='/api/search' and self.command=='GET':
   term=q.get('q',[''])[0]; rows=c.execute('select m.* from messages m join channel_members cm on cm.channel_id=m.channel_id where cm.user_id=? and m.deleted=0 and m.body like ? order by m.id desc limit 200',(u['id'],'%'+term+'%')).fetchall()
   return self.sendj({'results':[msgobj(c,x) for x in rows],'next_cursor':None})
  m=re.fullmatch(r'/api/channels/(\d+)/read',path)
  if m:
   r=c.execute('select * from readstate where user_id=? and channel_id=?',(u['id'],m.group(1))).fetchone()
   if self.command=='POST':
    eid=int(self.body().get('last_read_event_id',0)); old=r['last_read_event_id'] if r else 0; eid=max(eid,old)
    c.execute('insert or replace into readstate values(?,?,?)',(u['id'],m.group(1),eid)); c.commit()
   else: eid=r['last_read_event_id'] if r else 0
   return self.sendj({'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':eid,'unread_count':0,'mention_count':0}})
  return self.sendj({'error':'not found'},404)
 def page(self):
  s='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:14px Arial;color:#222}button{border:0;padding:10px 15px;color:#fff;border-radius:4px}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}.app{display:flex;height:100vh}.side{width:240px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:25px}.row{padding:10px;border-bottom:1px solid #ddd}</style></head><body><div id=app></div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),user=null,ws=null,channels=[],cur=null;
const el=(t,a='',c='')=>{let x=document.createElement(t);x.innerHTML=c;for(let k in a)x.setAttribute(k,a[k]);return x};
async function api(p,o={}){o.headers={'Content-Type':'application/json',...(o.headers||{})};if(token)o.headers.Authorization='Bearer '+token;let r=await fetch(A+p,o);let j=await r.json();if(!r.ok)throw Error(j.error||'error');return j}
function auth(){document.body.innerHTML='<div id=auth-modal style="padding:80px"><form data-testid=auth-form><h1>Huddle</h1><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button data-testid=auth-submit data-button-role=primary>Sign in</button><button type=button data-testid=auth-toggle>Register</button><div id=err></div></form></div>';let reg=false;document.querySelector('[data-testid=auth-toggle]').onclick=()=>{reg=!reg;document.querySelector('[data-testid=auth-submit]').textContent=reg?'Register':'Sign in'};document.querySelector('form').onsubmit=async e=>{e.preventDefault();let d=Object.fromEntries(new FormData(e.target));try{let j=await api(reg?'/auth/register':'/auth/login',{method:'POST',body:JSON.stringify(d)});token=j.token;localStorage.setItem('huddle.token',token);load()}catch(x){err.textContent=x.message}}}
async function load(){try{user=(await api('/auth/me')).user}catch(e){return auth()}let w=(await api('/workspaces')).workspaces;document.body.innerHTML='<div class=app><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user>'+user.display_name+'</div><button class=danger data-testid=logout-btn>Logout</button><button class=secondary data-testid=new-channel-btn>New channel</button><div data-testid=channel-list></div><div data-testid=dms-list></div><button class=secondary data-testid=workspace-settings-btn>Workspace settings</button></aside><main class=main><h2 data-testid=channel-title>Select a channel</h2><div data-testid=channel-topic></div><button class=secondary data-testid=channel-settings-btn>Channel settings</button><div data-testid=message-list></div><form><input data-testid=message-input name=body placeholder="Message"><button class=primary data-button-role=primary data-testid=send-btn>Send</button></form><section data-testid=thread-panel style="display:none"><button class=secondary data-testid=close-thread>Close</button><div data-testid=thread-messages></div><form><input data-testid=thread-input><button class=primary data-testid=thread-send>Reply</button></form></section></main><div id=create-channel-modal style="display:none"><form data-testid=create-channel-form><input name=name placeholder=channel><input name=topic><label><input type=checkbox name=is_private data-testid=create-channel-private> private</label><button class=primary data-button-role=primary data-testid=create-channel-submit>Create</button><button type=button class=secondary data-testid=create-channel-cancel>Cancel</button></form></div><div id=channel-settings-modal style="display:none"><h3 data-testid=channel-settings-title>Channel settings</h3><input data-testid=channel-topic-input><button class=primary data-testid=channel-topic-submit>Save</button><button class=secondary data-testid=channel-settings-close>Close</button><div data-testid=channel-members-list></div></div><div id=workspace-settings-modal style="display:none"><input data-testid=workspace-name-input><select data-testid=workspace-join-mode><option>open</option><option>invite_only</option></select><button class=primary data-testid=workspace-general-submit>Save</button><button class=secondary data-testid=workspace-settings-close>Close</button><button class=secondary data-testid=create-invitation-btn>Invite</button><div data-testid=settings-pane-members></div><div data-testid=settings-pane-invitations></div><div data-testid=settings-pane-general></div></div></div>';document.querySelector('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');auth()};document.querySelector('[data-testid=new-channel-btn]').onclick=()=>document.querySelector('#create-channel-modal').style.display='block';document.querySelector('[data-testid=create-channel-cancel]').onclick=()=>document.querySelector('#create-channel-modal').style.display='none';document.querySelector('[data-testid=create-channel-form]').onsubmit=async e=>{e.preventDefault();let d=Object.fromEntries(new FormData(e.target));d.is_private=!!d.is_private;try{let x=w[0];let j=await api('/workspaces/'+x.slug+'/channels',{method:'POST',body:JSON.stringify(d)});document.querySelector('#create-channel-modal').style.display='none';let b=el('button',{'data-testid':'channel-entry','data-channel-id':j.channel.id,'data-channel-name':j.channel.name},'#'+j.channel.name);b.onclick=()=>select(j.channel);list.append(b)}catch(x){alert(x.message)}};let list=document.querySelector('[data-testid=channel-list]');for(let x of w){let d=await api('/workspaces/'+x.slug);for(let ch of d.channels){let b=el('button',{'data-testid':'channel-entry','data-channel-id':ch.id,'data-channel-name':ch.name},'#'+ch.name);b.onclick=()=>select(ch);list.append(b)}}document.querySelector('main form').onsubmit=async e=>{e.preventDefault();if(cur){await api('/channels/'+cur.id+'/messages',{method:'POST',body:JSON.stringify({body:e.target.body.value})});e.target.reset();select(cur)}}}
async function select(ch){cur=ch;document.querySelector('[data-testid=channel-title]').textContent='#'+ch.name;let j=await api('/channels/'+ch.id+'/messages');let box=document.querySelector('[data-testid=message-list]');box.innerHTML='';for(let m of j.messages){let r=el('div',{'data-testid':'message',class:'row'},'<b>'+m.author.display_name+'</b> <small>'+m.created_at+'</small><div data-testid=message-body>'+m.body+(m.edited_at?' (edited)':'')+'</div><button data-testid=open-thread-btn> '+m.reply_count+' replies</button><button data-testid=reaction-button>😀</button><span data-testid=reaction-chip></span>');r.querySelector('[data-testid=open-thread-btn]').onclick=()=>{let p=document.querySelector('[data-testid=thread-panel]');p.style.display='block';p.dataset.parent=m.id};r.querySelector('[data-testid=reaction-button]').onclick=async()=>{await api('/messages/'+m.id+'/reactions',{method:'POST',body:JSON.stringify({emoji:'😀'})});select(ch)};box.append(r)}}
load();</script></body></html>'''
  b=s.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
 def do_GET(self):
  if self.path.startswith('/api/ws') and self.headers.get('Upgrade','').lower()=='websocket':
   websocket_client(self); return
  self.route()
 def do_POST(self): self.route()
 def do_PATCH(self): self.route()
 def do_DELETE(self): self.route()
if __name__=='__main__':
 import sys
 if len(sys.argv)>1 and sys.argv[1]=='irc': irc_server()
 else: ThreadingHTTPServer(('127.0.0.1',int(sys.argv[1])),H).serve_forever()
