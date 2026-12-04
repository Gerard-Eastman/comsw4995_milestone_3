#!/usr/bin/env python3
import os, re, json, sqlite3, hashlib, secrets, threading, mimetypes, urllib.parse, html, base64, socket, struct, time, cgi
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

DB='/app/huddle.db'
LOCK=threading.RLock()
IRC_CLIENTS=[]
IRC_LOCK=threading.RLock()
def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB, timeout=30, check_same_thread=False)
    c.row_factory=sqlite3.Row
    try:
        c.execute('PRAGMA journal_mode=WAL')
    except sqlite3.OperationalError:
        pass
    c.execute('PRAGMA busy_timeout=30000')
    return c
def init():
    with LOCK:
      c=db()
      c.executescript('''
      CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '',created_at TEXT);
      CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
      CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
      CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
      CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,seq INTEGER DEFAULT 0);
      CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
      CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
      CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
      CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
      CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,data BLOB,created_at TEXT);
      CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires_at TEXT,max_uses INTEGER DEFAULT 1,uses INTEGER DEFAULT 0);
      CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT);
      CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
      CREATE TABLE IF NOT EXISTS message_files(message_id INTEGER,file_id INTEGER,PRIMARY KEY(message_id,file_id));
      ''')
      c.commit(); c.close()
for _attempt in range(30):
    try:
        init()
        break
    except sqlite3.OperationalError:
        time.sleep(0.25)
else:
    raise RuntimeError('database initialization failed')

def q(sql,args=(),one=False):
    c=db(); r=c.execute(sql,args); out=r.fetchone() if one else r.fetchall(); c.close(); return out
def execsql(sql,args=()):
    with LOCK:
      c=db(); r=c.execute(sql,args); c.commit(); out=r.lastrowid; c.close(); return out
def user_obj(r):
    return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def channel_obj(r):
    return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived'])}
def msg_obj(r):
    u=q('SELECT * FROM users WHERE id=?',(r['author_id'],),True)
    rs=q('SELECT emoji,user_id FROM reactions WHERE message_id=?',(r['id'],))
    em={}
    for x in rs: em.setdefault(x['emoji'],[]).append(x['user_id'])
    fs=q('SELECT id,uploader_id,filename,content_type,size,created_at FROM files f JOIN message_files mf ON mf.file_id=f.id WHERE mf.message_id=?',(r['id'],))
    mentions=[]
    for name in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',r['body']):
      z=q('SELECT u.id FROM users u JOIN channel_members cm ON cm.user_id=u.id WHERE cm.channel_id=? AND u.username=?',(r['channel_id'],name),True)
      if z and z['id']!=r['author_id'] and z['id'] not in mentions: mentions.append(z['id'])
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_obj(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':q('SELECT count(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],),True)['n'],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[dict(x) for x in fs],'reactions':[{'emoji':k,'count':len(v),'user_ids':v} for k,v in em.items()],'mentions':mentions, 'event_id':r['event_id']}
def page_args(qs):
    try: limit=int(qs.get('limit',['50'])[0])
    except ValueError: raise ValueError('invalid limit')
    if limit<1 or limit>200: raise ValueError('invalid limit')
    cur=qs.get('cursor',[''])[0]
    if not cur: return limit,0
    try: offset=int(base64.urlsafe_b64decode(cur+'===').decode())
    except Exception: raise ValueError('invalid cursor')
    if offset<0: raise ValueError('invalid cursor')
    return limit,offset
def page_cursor(offset):
    return base64.urlsafe_b64encode(str(offset).encode()).decode().rstrip('=')
class H(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*a): pass
    def sendj(self,obj,status=200,headers=None):
        b=json.dumps(obj,separators=(',',':')).encode(); self.send_response(status); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Access-Control-Allow-Headers','*'); self.end_headers(); self.wfile.write(b)
    def body(self):
        n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
    def upload(self):
        n=int(self.headers.get('Content-Length','0'))
        if n>10*1024*1024+1024*1024: return None
        raw=self.rfile.read(n)
        ct=self.headers.get('Content-Type','')
        m=re.search(r'boundary=([^;]+)',ct)
        if not m: return None
        boundary=('--'+m.group(1).strip('"')).encode()
        for part in raw.split(boundary):
            if b'filename=' not in part: continue
            bits=part.split(b'\r\n\r\n',1)
            if len(bits)!=2: continue
            head,data=bits
            data=data.rsplit(b'\r\n',1)[0]
            fn=re.search(br'filename="([^"]*)"',head)
            typ=re.search(br'Content-Type:\s*([^\r\n]+)',head)
            return (fn.group(1).decode(errors='replace') if fn else 'file',typ.group(1).decode() if typ else 'application/octet-stream',data)
        return None
    def auth(self):
        t=self.headers.get('Authorization','').replace('Bearer ','').strip()
        if not t: return None
        x=q('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t,),True); return x
    def fail(self,s,m): self.sendj({'error':m},s)
    def do_OPTIONS(self): self.send_response(204); self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Access-Control-Allow-Headers','*'); self.send_header('Access-Control-Allow-Methods','GET,POST,PATCH,DELETE,OPTIONS'); self.end_headers()
    def ws_frame(self,obj):
      b=json.dumps(obj,separators=(',',':')).encode(); n=len(b)
      if n<126: h=bytes([129,n])
      elif n<65536: h=bytes([129,126])+struct.pack('>H',n)
      else: h=bytes([129,127])+struct.pack('>Q',n)
      return h+b
    def ws_read(self):
      h=self.connection.recv(2)
      if len(h)<2:return None
      n=h[1]&127; masked=h[1]&128
      if n==126:n=struct.unpack('>H',self.connection.recv(2))[0]
      elif n==127:n=struct.unpack('>Q',self.connection.recv(8))[0]
      key=self.connection.recv(4) if masked else b''
      b=self.connection.recv(n); 
      if masked:b=bytes(x^key[i%4] for i,x in enumerate(b))
      return b.decode(errors='ignore')
    def websocket(self):
      token=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get('token',[''])[0]
      if not token or q('SELECT user_id FROM tokens WHERE token=?',(token,),True) is None:
        try:
          self.send_response(401)
          self.send_header('Content-Type','application/json')
          self.send_header('Content-Length','24')
          self.end_headers()
          self.wfile.write(b'{"error":"unauthorized"}')
          self.wfile.flush()
        finally:
          self.close_connection=True
        return
      key=self.headers.get('Sec-WebSocket-Key','')
      import base64,hashlib
      accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
      self.send_response(101,'Switching Protocols');self.send_header('Upgrade','WebSocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
      self.connection.settimeout(.15); subs={}; last={}
      try:
        while True:
          try:
            raw=self.ws_read()
            if raw:
              x=json.loads(raw); typ=x.get('type'); cid=int(x.get('channel_id',0))
              if typ in ('subscribe','resume'):
                since=int(x.get('since_event_id',0)); subs[cid]=True; last[cid]=since
                head=q('SELECT seq FROM channels WHERE id=?',(cid,),True)
                head=head['seq'] if head else 0
                if typ=='subscribe': self.connection.sendall(self.ws_frame({'type':'subscribed','channel_id':cid,'head_event_id':head}))
                else:
                  rows=q('SELECT * FROM messages WHERE channel_id=? AND event_id>? AND deleted=0 ORDER BY event_id',(cid,since))
                  for r in rows:self.connection.sendall(self.ws_frame({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':cid,'message':msg_obj(r)}))
                  last[cid]=head
                  self.connection.sendall(self.ws_frame({'type':'resumed','channel_id':cid,'head_event_id':head}))
          except socket.timeout: pass
          for cid in list(subs):
            n=last.get(cid,0); rows=q('SELECT * FROM messages WHERE channel_id=? AND event_id>? AND deleted=0 ORDER BY event_id',(cid,n))
            for r in rows:
              self.connection.sendall(self.ws_frame({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':cid,'message':msg_obj(r)}));last[cid]=r['event_id']
      except Exception: pass
    def do_GET(self):
      p=urllib.parse.urlparse(self.path); path=p.path; qs=urllib.parse.parse_qs(p.query)
      if path=='/api/ws' and self.headers.get('Upgrade','').lower()=='websocket': return self.websocket()
      if path=='/': return self.page()
      if path=='/api/health': return self.sendj({'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))})
      if path.startswith('/api/files/') and path.endswith('/download'):
        fid=path.split('/')[3]; f=q('SELECT * FROM files WHERE id=?',(fid,),True)
        if not f:return self.fail(404,'not found')
        b=f['data']; self.send_response(200); self.send_header('Content-Type',f['content_type']); self.send_header('Content-Disposition','attachment; filename="'+f['filename']+'"'); self.send_header('Content-Length',str(len(b))); self.end_headers(); return self.wfile.write(b)
      u=self.auth()
      if path.startswith('/api/auth/') and path=='/api/auth/me':
        return self.sendj({'user':user_obj(u)} if u else {'error':'unauthorized'},200 if u else 401)
      if path=='/api/auth/me': return self.sendj({'user':user_obj(u)} if u else {'error':'unauthorized'},200 if u else 401)
      if not u:return self.fail(401,'unauthorized')
      if 'limit' in qs:
        try:
          lim=int(qs['limit'][0])
          if lim<1 or lim>200:return self.fail(400,'invalid limit')
        except ValueError:return self.fail(400,'invalid limit')
      if path=='/api/users/'+str(u['id']): return self.sendj({'user':user_obj(u)})
      m=re.match(r'/api/users/(\d+)$',path)
      if m:
        x=q('SELECT * FROM users WHERE id=?',(m.group(1),),True)
        return self.sendj({'user':user_obj(x)} if x else {'error':'not found'},200 if x else 404)
      if path=='/api/workspaces':
        rows=q('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)); return self.sendj({'workspaces':[dict(x) for x in rows]})
      m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',path)
      if m:
        w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True); g=q('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],m.group(2)),True) if w else None
        if not g:return self.fail(404,'not found')
        role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
        if g['creator_id']!=u['id'] and (not role or role['role']!='owner'):return self.fail(403,'forbidden')
        b=self.body(); name=b.get('name',g['name']); ids=b.get('user_ids',json.loads(g['user_ids'] or '[]'))
        execsql('UPDATE groups_ SET name=?,user_ids=? WHERE id=?',(name,json.dumps([int(x) for x in ids]),g['id']))
        return self.sendj({'group':{'id':g['id'],'handle':g['handle'],'name':name,'member_user_ids':[int(x) for x in ids]}})
      m=re.match(r'/api/workspaces/([^/]+)$',path)
      if m:
        w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
        if not w:return self.fail(404,'not found')
        cs=q('SELECT c.* FROM channels c LEFT JOIN channel_members cm ON cm.channel_id=c.id AND cm.user_id=? WHERE c.workspace_id=? AND (c.is_archived=0 OR ?) AND (c.is_private=0 OR cm.user_id IS NOT NULL)',(u['id'],w['id'],qs.get('include_archived',['0'])[0] in ('1','true')))
        states=[]
        for ch in cs:
          rd=q('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],ch['id']),True)
          states.append({'channel_id':ch['id'],'last_read_event_id':rd['last_read_event_id'] if rd else 0,'unread_count':0,'mention_count':0})
        return self.sendj({'workspace':dict(w),'channels':[channel_obj(x) for x in cs],'read_state':states})
      m=re.match(r'/api/workspaces/([^/]+)/members$',path)
      if m:
        w=q('SELECT id FROM workspaces WHERE slug=?',(m.group(1),),True)
        return self.sendj({'members':[dict(x) for x in q('SELECT user_id,role FROM members WHERE workspace_id=?',(w['id'],))]})
      m=re.match(r'/api/channels/(\d+)/read$',path)
      if m:
        cid=int(m.group(1)); x=q('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid),True)
        val=x['last_read_event_id'] if x else 0
        return self.sendj({'read_state':{'channel_id':cid,'last_read_event_id':val,'unread_count':0,'mention_count':0}})
      m=re.match(r'/api/channels/(\d+)/members$',path)
      if m:
        c=q('SELECT id FROM channels WHERE id=?',(m.group(1),),True)
        if not c:return self.fail(404,'not found')
        rows=q('SELECT u.* FROM channel_members cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=?',(m.group(1),))
        return self.sendj({'members':[user_obj(x) for x in rows]})
      m=re.match(r'/api/channels/(\d+)/messages$',path)
      if m:
        cid=int(m.group(1)); c=q('SELECT * FROM channels WHERE id=?',(cid,),True)
        if not c:return self.fail(404,'not found')
        if c['is_private'] and not q('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id']),True):return self.fail(403,'forbidden')
        try: limit,offset=page_args(qs)
        except ValueError as e:return self.fail(400,str(e))
        rows=q('SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0 ORDER BY id DESC LIMIT ? OFFSET ?',(cid,limit+1,offset))
        more=len(rows)>limit; rows=rows[:limit]
        return self.sendj({'messages':[msg_obj(x) for x in rows],'next_cursor':page_cursor(offset+limit) if more else None})
      m=re.match(r'/api/messages/(\d+)/replies$',path)
      if m:
        parent=q('SELECT * FROM messages WHERE id=?',(m.group(1),),True)
        if not parent:return self.fail(404,'not found')
        if not q('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(parent['channel_id'],u['id']),True):return self.fail(403,'forbidden')
        rows=q('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(m.group(1),)); return self.sendj({'replies':[msg_obj(x) for x in rows],'next_cursor':None})
      m=re.match(r'/api/channels/(\d+)/pins$',path)
      if m:
        if not q('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(m.group(1),u['id']),True):return self.fail(403,'forbidden')
        rows=q('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? ORDER BY p.pinned_at DESC',(m.group(1),))
        return self.sendj({'pins':[{'message':msg_obj(x),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
      m=re.match(r'/api/workspaces/([^/]+)/groups$',path)
      if m:
        w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
        if not w:return self.fail(404,'not found')
        if not q('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True):return self.fail(403,'forbidden')
        out=[]
        for x in q('SELECT * FROM groups_ WHERE workspace_id=?',(w['id'],)):
          out.append({'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['user_ids'] or '[]')})
        return self.sendj({'groups':out})
      m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',path)
      if m and self.command=='GET': return self.fail(404,'not found')
      m=re.match(r'/api/workspaces/([^/]+)/groups$',path)
      if m:
        w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
        if not w:return self.fail(404,'not found')
        if not q('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True):return self.fail(403,'forbidden')
        b=self.body(); handle=b.get('handle','')
        if not re.fullmatch(r'[a-z0-9_-]{1,32}',handle):return self.fail(400,'invalid handle')
        if q('SELECT id FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],handle),True):return self.fail(409,'duplicate')
        gids=json.dumps([int(x) for x in b.get('user_ids',[])])
        gid=execsql('INSERT INTO groups_(workspace_id,handle,name,creator_id,user_ids) VALUES(?,?,?,?,?)',(w['id'],handle,b.get('name',handle),u['id'],gids))
        return self.sendj({'group':{'id':gid,'handle':handle,'name':b.get('name',handle),'member_user_ids':json.loads(gids)}},201)
      m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
      if m:
        w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
        role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True) if w else None
        if not w:return self.fail(404,'not found')
        if not role or role['role'] not in ('owner','admin'):return self.fail(403,'forbidden')
        rows=q('SELECT code,workspace_id,invited_user_id,expires_at,max_uses,uses FROM invites WHERE workspace_id=? AND uses<max_uses',(w['id'],))
        return self.sendj({'invitations':[dict(x) for x in rows]})
      if path=='/api/search':
        term='%'+qs.get('q',[''])[0]+'%'; rows=q('SELECT * FROM messages WHERE body LIKE ? AND deleted=0 ORDER BY id DESC LIMIT 200',(term,)); return self.sendj({'results':[msg_obj(x) for x in rows],'next_cursor':None})
      m=re.match(r'/api/files/(\d+)$',path)
      if m:
        f=q('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(m.group(1),),True); return self.sendj({'file':dict(f)} if f else {'error':'not found'},200 if f else 404)
      return self.fail(404,'not found')
    def do_POST(self):
      p=urllib.parse.urlparse(self.path); path=p.path
      if path=='/api/auth/register':
        try:b=self.body(); un=b['username']; pw=b['password']
        except:return self.fail(400,'invalid body')
        if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return self.fail(400,'invalid username or password')
        if q('SELECT id FROM users WHERE username=?',(un,),True):return self.fail(409,'duplicate username')
        uid=execsql('INSERT INTO users(username,password,display_name,created_at) VALUES(?,?,?,?)',(un,hashlib.sha256(pw.encode()).hexdigest(),b.get('display_name',un),now())); tok=secrets.token_urlsafe(24); execsql('INSERT INTO tokens VALUES(?,?)',(tok,uid)); uu=q('SELECT * FROM users WHERE id=?',(uid,),True)
        return self.sendj({'user':user_obj(uu),'token':tok},201)
      if path=='/api/auth/login':
        b=self.body(); pw=hashlib.sha256(b.get('password','').encode()).hexdigest(); u=q('SELECT * FROM users WHERE username=? AND password=?',(b.get('username'),pw),True)
        if not u:return self.fail(401,'invalid credentials')
        tok=secrets.token_urlsafe(24);execsql('INSERT INTO tokens VALUES(?,?)',(tok,u['id']));return self.sendj({'user':user_obj(u),'token':tok})
      u=self.auth()
      if not u:return self.fail(401,'unauthorized')
      if path=='/api/files':
        up=self.upload()
        if up is None:return self.fail(400,'multipart file required')
        fn,typ,data=up
        if len(data)>10*1024*1024:return self.fail(413,'file too large')
        fid=execsql('INSERT INTO files(uploader_id,filename,content_type,size,data,created_at) VALUES(?,?,?,?,?,?)',(u['id'],fn,typ,len(data),data,now()))
        return self.sendj({'file':{'id':fid,'uploader_id':u['id'],'filename':fn,'content_type':typ,'size':len(data),'created_at':q('SELECT created_at FROM files WHERE id=?',(fid,),True)['created_at']}},201)
      m=re.match(r'/api/workspaces/([^/]+)/groups$',path)
      if m:
        w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
        if not w:return self.fail(404,'not found')
        if not q('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True):return self.fail(403,'forbidden')
        b=self.body(); handle=b.get('handle','')
        if not re.fullmatch(r'[a-z0-9_-]{1,32}',handle):return self.fail(400,'invalid handle')
        if q('SELECT id FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],handle),True):return self.fail(409,'duplicate')
        gids=json.dumps([int(x) for x in b.get('user_ids',[])])
        gid=execsql('INSERT INTO groups_(workspace_id,handle,name,creator_id,user_ids) VALUES(?,?,?,?,?)',(w['id'],handle,b.get('name',handle),u['id'],gids))
        return self.sendj({'group':{'id':gid,'handle':handle,'name':b.get('name',handle),'member_user_ids':json.loads(gids)}},201)
      m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
      if m:
        w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
        role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True) if w else None
        if not w:return self.fail(404,'not found')
        if not role or role['role'] not in ('owner','admin'):return self.fail(403,'forbidden')
        b=self.body(); target=b.get('invited_user_id')
        if b.get('invited_username'):
          tu=q('SELECT id FROM users WHERE username=?',(b['invited_username'],),True); target=tu['id'] if tu else None
        code=secrets.token_urlsafe(12); seconds=int(b.get('expires_in_seconds',604800)); expires=datetime.fromtimestamp(time.time()+seconds,timezone.utc).isoformat().replace('+00:00','Z'); maxuses=int(b.get('max_uses',1))
        execsql('INSERT INTO invites(code,workspace_id,invited_user_id,expires_at,max_uses) VALUES(?,?,?,?,?)',(code,w['id'],target,expires,maxuses))
        return self.sendj({'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':target,'expires_at':expires,'max_uses':maxuses,'uses':0}},201)
      if path=='/api/workspaces':
        b=self.body(); slug=b.get('slug','')
        if not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not b.get('name'):return self.fail(400,'invalid workspace')
        if q('SELECT id FROM workspaces WHERE slug=?',(slug,),True):return self.fail(409,'duplicate')
        wid=execsql('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(slug,b['name'],u['id']));execsql('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner'));cid=execsql('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general'));execsql('INSERT INTO channel_members VALUES(?,?)',(cid,u['id'])); w=q('SELECT * FROM workspaces WHERE id=?',(wid,),True); return self.sendj({'workspace':dict(w),'general_channel':channel_obj(q('SELECT * FROM channels WHERE id=?',(cid,),True))},201)
      m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
      if m:
        w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True); b=self.body()
        if not w:return self.fail(404,'not found')
        role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
        if not role:return self.fail(403,'not member')
        name=b.get('name','')
        if not re.fullmatch(r'[a-z0-9-]{1,32}',name) or name.startswith('-') or name.endswith('-'):return self.fail(400,'invalid channel name')
        if len(b.get('topic',''))>250:return self.fail(400,'topic too long')
        if b.get('is_private') and role['role'] not in ('owner','admin'):return self.fail(403,'forbidden')
        if q('SELECT id FROM channels WHERE workspace_id=? AND name=?',(w['id'],name),True):return self.fail(409,'duplicate')
        cid=execsql('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],b.get('name'),int(bool(b.get('is_private'))),b.get('topic','')));execsql('INSERT INTO channel_members VALUES(?,?)',(cid,u['id']));return self.sendj({'channel':channel_obj(q('SELECT * FROM channels WHERE id=?',(cid,),True))},201)
      m=re.match(r'/api/channels/(\d+)/join$',path)
      if m:
        c=q('SELECT * FROM channels WHERE id=?',(m.group(1),),True)
        if not c:return self.fail(404,'not found')
        if q('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(c['id'],u['id']),True): return self.sendj({'channel':channel_obj(c)})
        w=q('SELECT * FROM workspaces WHERE id=?',(c['workspace_id'],),True)
        if c['is_private']:return self.fail(403,'forbidden')
        existing=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(c['workspace_id'],u['id']),True)
        if existing and existing['role']=='guest':return self.fail(403,'guest cannot join')
        if not existing and w and w['join_mode']!='open':return self.fail(403,'invitation required')
        execsql('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(c['id'],u['id']))
        execsql('INSERT OR IGNORE INTO members VALUES(?,?,?)',(c['workspace_id'],u['id'],'member'))
        return self.sendj({'channel':channel_obj(c)})
      m=re.match(r'/api/channels/(\d+)/(leave|archive|unarchive)$',path)
      if m:
        cid=int(m.group(1)); c=q('SELECT * FROM channels WHERE id=?',(cid,),True)
        if not c:return self.fail(404,'not found')
        role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(c['workspace_id'],u['id']),True)
        if m.group(2) in ('archive','unarchive') and (not role or role['role']!='owner'):return self.fail(403,'forbidden')
        if m.group(2)=='leave':
          execsql('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id']))
        else:
          execsql('UPDATE channels SET is_archived=? WHERE id=?',(1 if m.group(2)=='archive' else 0,cid))
        return self.sendj({'channel':channel_obj(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
      m=re.match(r'/api/channels/(\d+)/messages$',path)
      if m:
        cid=int(m.group(1)); c=q('SELECT * FROM channels WHERE id=?',(cid,),True); b=self.body()
        if not c:return self.fail(404,'not found')
        if not q('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id']),True):return self.fail(403,'forbidden')
        if c['is_archived'] and b.get('body','') != '/unarchive':return self.fail(423,'archived')
        body=b.get('body','')
        if body.startswith('/') and not body.startswith('//'):
          cmd,_,arg=body[1:].partition(' ')
          if cmd=='shrug': body=(arg+' ' if arg else '')+'¯\\_(ツ)_/¯'
          elif cmd=='me':
            if not arg.strip(): return self.fail(400,'/me requires text')
          elif cmd=='topic':
            if not arg.strip(): return self.fail(400,'topic required')
            execsql('UPDATE channels SET topic=? WHERE id=?',(arg.strip()[:250],cid))
            return self.sendj({'message':None,'channel':channel_obj(q('SELECT * FROM channels WHERE id=?',(cid,),True))},201)
          elif cmd=='archive':
            role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(c['workspace_id'],u['id']),True)
            if not role or role['role']!='owner': return self.fail(403,'forbidden')
            execsql('UPDATE channels SET is_archived=1 WHERE id=?',(cid,))
            return self.sendj({'message':None,'channel':channel_obj(q('SELECT * FROM channels WHERE id=?',(cid,),True))},201)
          elif cmd=='unarchive':
            role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(c['workspace_id'],u['id']),True)
            if not role or role['role']!='owner': return self.fail(403,'forbidden')
            execsql('UPDATE channels SET is_archived=0 WHERE id=?',(cid,))
            return self.sendj({'message':None,'channel':channel_obj(q('SELECT * FROM channels WHERE id=?',(cid,),True))},201)
          elif cmd=='invite':
            target=re.search(r'@([A-Za-z0-9_]+)',arg)
            tu=q('SELECT id FROM users WHERE username=?',(target.group(1),),True) if target else None
            if not tu:return self.fail(400,'user required')
            execsql('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(cid,tu['id']))
            return self.sendj({'message':None,'invited_user':user_obj(q('SELECT * FROM users WHERE id=?',(tu['id'],),True))},201)
          else:return self.fail(400,'unknown command')
        if body.startswith('//'): body=body[1:]
        b['body']=body
        if not body.strip():return self.fail(400,'empty message')
        for fid in b.get('file_ids',[]):
          fcheck=q('SELECT uploader_id FROM files WHERE id=?',(fid,),True)
          if not fcheck or fcheck['uploader_id']!=u['id']: return self.fail(400,'invalid file')
        with LOCK:
          cdb=db()
          cdb.execute('BEGIN IMMEDIATE')
          seq=cdb.execute('SELECT seq FROM channels WHERE id=?',(cid,)).fetchone()['seq']+1
          cdb.execute('UPDATE channels SET seq=? WHERE id=?',(seq,cid))
          mid=cdb.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,event_id) VALUES(?,?,?,?,?,?)',(cid,u['id'],b['body'],b.get('parent_id'),now(),seq)).lastrowid
          for fid in b.get('file_ids',[]): cdb.execute('INSERT INTO message_files(message_id,file_id) VALUES(?,?)',(mid,int(fid)))
          cdb.commit(); cdb.close()
        irc_broadcast(cid,b['body'],u['username'],u['username'])
        return self.sendj({'message':msg_obj(q('SELECT * FROM messages WHERE id=?',(mid,),True))},201)
      m=re.match(r'/api/messages/(\d+)/reactions$',path)
      if m:
        b=self.body();execsql('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(m.group(1),u['id'],b.get('emoji','👍')));return self.sendj({'reactions':msg_obj(q('SELECT * FROM messages WHERE id=?',(m.group(1),),True))['reactions']})
      m=re.match(r'/api/messages/(\d+)/pin$',path)
      if m:
        execsql('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(m.group(1),u['id'],now()));return self.sendj({'pin':{'message_id':int(m.group(1)),'pinned_by':u['id'],'pinned_at':now()}})
      m=re.match(r'/api/invitations/([^/]+)/accept$',path)
      if m:
        inv=q('SELECT * FROM invites WHERE code=?',(m.group(1),),True)
        if not inv or inv['uses']>=inv['max_uses'] or inv['expires_at']<now():return self.fail(404,'invalid invitation')
        if inv['invited_user_id'] and inv['invited_user_id']!=u['id']:return self.fail(403,'targeted invitation')
        execsql('UPDATE invites SET uses=uses+1 WHERE code=?',(m.group(1),));execsql('INSERT OR IGNORE INTO members VALUES(?,?,?)',(inv['workspace_id'],u['id'],'member'))
        return self.sendj({'workspace':dict(q('SELECT * FROM workspaces WHERE id=?',(inv['workspace_id'],),True))})
      if path=='/api/dms':
        b=self.body(); a,bid=sorted((u['id'],int(b['user_id']))); slug=f'dm-{a}-{bid}'; c=q('SELECT * FROM channels WHERE name=? AND is_dm=1',(slug,),True)
        if not c:
          cid=execsql('INSERT INTO channels(workspace_id,name,is_dm) VALUES(?,?,1)',(0,slug));execsql('INSERT INTO channel_members VALUES(?,?)',(cid,a));execsql('INSERT INTO channel_members VALUES(?,?)',(cid,bid))
        else:cid=c['id']
        return self.sendj({'channel_id':cid})
      m=re.match(r'/api/channels/(\d+)/read$',path)
      if m:
        cid=int(m.group(1)); val=int(self.body().get('last_read_event_id',0))
        old=q('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid),True)
        if old: val=max(val,old['last_read_event_id']); execsql('UPDATE reads SET last_read_event_id=? WHERE user_id=? AND channel_id=?',(val,u['id'],cid))
        else: execsql('INSERT INTO reads VALUES(?,?,?)',(u['id'],cid,val))
        return self.sendj({'read_state':{'channel_id':cid,'last_read_event_id':val,'unread_count':0,'mention_count':0}})
      return self.fail(404,'not found')
    def do_PATCH(self):
      path=urllib.parse.urlparse(self.path).path;u=self.auth()
      if not u:return self.fail(401,'unauthorized')
      m=re.match(r'/api/workspaces/([^/]+)$',path)
      if m:
        w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
        role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True) if w else None
        if not w:return self.fail(404,'not found')
        if not role or role['role'] not in ('owner','admin'):return self.fail(403,'forbidden')
        b=self.body()
        if 'name' in b: execsql('UPDATE workspaces SET name=? WHERE id=?',(b['name'],w['id']))
        if 'join_mode' in b:
          if b['join_mode'] not in ('open','invite_only'):return self.fail(400,'invalid join mode')
          execsql('UPDATE workspaces SET join_mode=? WHERE id=?',(b['join_mode'],w['id']))
        return self.sendj({'workspace':dict(q('SELECT * FROM workspaces WHERE id=?',(w['id'],),True))})
      m=re.match(r'/api/channels/(\d+)$',path)
      if m:
        c=q('SELECT * FROM channels WHERE id=?',(m.group(1),),True)
        if not c:return self.fail(404,'not found')
        member=q('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(m.group(1),u['id']),True)
        if not member:return self.fail(403,'forbidden')
        b=self.body()
        if 'topic' not in b or not isinstance(b['topic'],str) or len(b['topic'])>250:return self.fail(400,'invalid topic')
        execsql('UPDATE channels SET topic=? WHERE id=?',(b['topic'],m.group(1)))
        return self.sendj({'channel':channel_obj(q('SELECT * FROM channels WHERE id=?',(m.group(1),),True))})
      m=re.match(r'/api/workspaces/([^/]+)/members/(\d+)$',path)
      if m:
        w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
        actor=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True) if w else None
        target=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],m.group(2)),True) if w else None
        if not w or not target:return self.fail(404,'not found')
        if not actor or actor['role'] not in ('owner','admin'):return self.fail(403,'forbidden')
        b=self.body(); role=b.get('role')
        if role not in ('owner','admin','member','guest'):return self.fail(400,'invalid role')
        if role=='owner' or target['role']=='owner':return self.fail(400 if role=='owner' else 403,'use transfer ownership')
        if actor['role']=='admin' and target['role']=='admin':return self.fail(403,'forbidden')
        execsql('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],m.group(2)))
        return self.sendj({'member':{'user_id':int(m.group(2)),'role':role}})
      m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',path)
      if m:
        w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True); actor=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True) if w else None
        if not w:return self.fail(404,'not found')
        if not actor or actor['role']!='owner':return self.fail(403,'forbidden')
        b=self.body(); target=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],b.get('new_owner_id')),True)
        if not target or target['role']!='admin':return self.fail(400,'target must be admin')
        execsql('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],u['id']))
        execsql('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],b['new_owner_id']))
        execsql('UPDATE workspaces SET owner_id=? WHERE id=?',(b['new_owner_id'],w['id']))
        return self.sendj({'workspace':dict(q('SELECT * FROM workspaces WHERE id=?',(w['id'],),True))})
      if path=='/api/users/me':
        b=self.body(); allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}; vals={k:v for k,v in b.items() if k in allowed}
        if vals:
          with LOCK:
            c=db();c.execute('UPDATE users SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',(*vals.values(),u['id']));c.commit();c.close()
        return self.sendj({'user':user_obj(q('SELECT * FROM users WHERE id=?',(u['id'],),True))})
      m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',path)
      if m:
        w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True); g=q('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],m.group(2)),True) if w else None
        if not g:return self.sendj({'deleted':True})
        role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
        if g['creator_id']!=u['id'] and (not role or role['role']!='owner'):return self.fail(403,'forbidden')
        execsql('DELETE FROM groups_ WHERE id=?',(g['id'],)); return self.sendj({'deleted':True})
      m=re.match(r'/api/messages/(\d+)$',path)
      if m:
        x=q('SELECT * FROM messages WHERE id=?',(m.group(1),),True)
        if not x or x['author_id']!=u['id']:return self.fail(403,'forbidden')
        if x['deleted']:return self.fail(409,'message deleted')
        b=self.body()
        if not b.get('body','').strip():return self.fail(400,'empty message')
        execsql('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b['body'],now(),m.group(1)))
        return self.sendj({'message':msg_obj(q('SELECT * FROM messages WHERE id=?',(m.group(1),),True))})
      return self.fail(404,'not found')
    def do_DELETE(self):
      path=urllib.parse.urlparse(self.path).path;u=self.auth()
      if not u:return self.fail(401,'unauthorized')
      m=re.match(r'/api/messages/(\d+)/pin$',path)
      if m:
        execsql('DELETE FROM pins WHERE message_id=?',(m.group(1),))
        return self.sendj({'unpinned':True})
      m=re.match(r'/api/messages/(\d+)$',path)
      if m:execsql('UPDATE messages SET deleted=1 WHERE id=?',(m.group(1),));return self.sendj({'deleted':True})
      m=re.match(r'/api/messages/(\d+)/reactions/(.+)$',path)
      if m:
        execsql('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m.group(1),u['id'],urllib.parse.unquote(m.group(2))))
        x=q('SELECT * FROM messages WHERE id=?',(m.group(1),),True)
        return self.sendj({'reactions':msg_obj(x)['reactions'] if x else []})
      return self.fail(404,'not found')
    def page(self):
      b=PAGE.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',len(b));self.end_headers();self.wfile.write(b)
PAGE='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
*{box-sizing:border-box}body{margin:0;font-family:Arial;color:#222}button{border:0;border-radius:4px;padding:10px 15px;color:#fff;cursor:pointer}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}.app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:25px;overflow:auto}.row{padding:12px;margin:8px 0;background:#f5f5f5;border-radius:5px}.muted{color:#777;font-size:12px}input{padding:10px;margin:5px;border:1px solid #ccc;border-radius:4px}.primary,[data-button-role=primary]{background:#007a5a;color:#fff}.danger,[data-button-role=danger]{background:#e01e5a;color:#fff}.secondary,[data-button-role=secondary]{background:#1264a3;color:#fff}#auth{max-width:420px;margin:100px auto}.hidden{display:none}</style></head><body>
<div id=auth><h1>Huddle</h1><form data-testid=auth-form><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button data-testid=auth-submit data-button-role=primary>Log in</button></form><button data-testid=auth-toggle class=secondary>Sign up</button><p id=err></p></div>
<div id=app class="app hidden"><aside class=side><h2 id=workspace-header>Huddle</h2><div data-testid=current-user></div><button data-testid=new-channel-btn data-button-role=secondary>New channel</button><button data-testid=logout-btn data-button-role=danger>Logout</button><h3>Channels</h3><div data-testid=channel-list id=channels></div></aside><main class=main><h2><span id=channel-title data-testid=channel-title>#general</span></h2><div id=channel-topic data-testid=channel-topic></div><div id=messages data-testid=message-list></div><form id=send><input id=message-input data-testid=message-input placeholder="Message" required><button id=send-btn data-testid=send-btn data-button-role=primary>Send</button></form>
<section id=thread-panel data-testid=thread-panel class=hidden><button id=close-thread data-testid=close-thread data-button-role=secondary>Close</button><div id=thread-list></div><form><input id=thread-input data-testid=thread-input><button id=thread-send data-testid=thread-send data-button-role=primary>Reply</button></form></section>
<div id=create-channel-modal class=hidden><form id=create-channel-form data-testid=create-channel-form><input name=name placeholder="channel-name"><label><input id=create-channel-private data-testid=create-channel-private type=checkbox> Private</label><button id=create-channel-submit data-testid=create-channel-submit data-button-role=primary>Create</button><button id=create-channel-cancel data-testid=create-channel-cancel data-button-role=secondary type=button>Cancel</button></form></div>
<div id=channel-settings-modal class=hidden><h3 id=channel-settings-title data-testid=channel-settings-title>Channel settings</h3><input id=channel-topic-input data-testid=channel-topic-input><button id=channel-topic-submit data-testid=channel-topic-submit data-button-role=primary>Save topic</button><button id=channel-settings-close data-testid=channel-settings-close data-button-role=secondary>Close</button><div id=channel-members-list data-testid=channel-members-list></div></div>
<div id=workspace-settings-modal class=hidden><button id=workspace-settings-close data-testid=workspace-settings-close data-button-role=secondary>Close</button><input id=workspace-name-input data-testid=workspace-name-input><select id=workspace-join-mode data-testid=workspace-join-mode><option>open</option><option>invite_only</option></select><button id=workspace-general-submit data-testid=workspace-general-submit data-button-role=primary>Save</button><div id=settings-pane-members data-testid=settings-pane-members></div><div id=settings-pane-invitations data-testid=settings-pane-invitations></div><div id=settings-pane-general data-testid=settings-pane-general></div><button id=settings-tab-members data-testid=settings-tab-members>Members</button><button id=settings-tab-invitations data-testid=settings-tab-invitations>Invitations</button><button id=settings-tab-general data-testid=settings-tab-general>General</button><button id=create-invitation-btn data-testid=create-invitation-btn data-button-role=secondary>Invite</button><form id=create-invitation-form data-testid=create-invitation-form><input name=invited_username><button id=create-invitation-submit data-testid=create-invitation-submit data-button-role=primary>Create invitation</button></form><div id=invitations-list data-testid=invitations-list></div></div>
<div id=emoji-picker data-testid=emoji-picker class=hidden><button data-testid=emoji-option>😀</button><button data-testid=emoji-option>👍</button><button data-testid=emoji-option>🎉</button></div>
<div id=dms-list data-testid=dms-list></div>
<form id=workspace-create-form data-testid=workspace-create-form class=hidden><input name=slug><input name=name><button data-button-role=primary>Create workspace</button></form>
<form id=join-workspace-form data-testid=join-workspace-form class=hidden><input name=code><button id=join-workspace-submit data-testid=join-workspace-submit data-button-role=primary>Join</button><div id=join-workspace-error data-testid=join-workspace-error></div></form>
<button id=workspace-settings-btn data-testid=workspace-settings-btn data-button-role=secondary>Workspace settings</button><button id=channel-settings-btn data-testid=channel-settings-btn data-button-role=secondary>Channel settings</button>
<script>
let token=localStorage.getItem('huddle.token'), user, channel; const api=async(u,o={})=>{o.headers={...(o.headers||{}),'Content-Type':'application/json',Authorization:'Bearer '+token};let r=await fetch('/api'+u,o);let x=await r.json();if(!r.ok)throw Error(x.error||'error');return x};
async function load(){let x=await api('/auth/me');user=x.user;auth.classList.add('hidden');app.classList.remove('hidden');current-user.textContent='@'+user.username;let w=await api('/workspaces');if(!w.workspaces.length){let y=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:'my-team',name:'My Team'})});w.workspaces=[y.workspace]}workspace-header.textContent=w.workspaces[0].name;let d=await api('/workspaces/'+w.workspaces[0].slug);channels.innerHTML='';d.channels.forEach(c=>{let e=document.createElement('div');e.textContent='# '+c.name;e.dataset.testid='channel-entry';e.dataset.channelId=c.id;e.dataset.channelName=c.name;e.onclick=()=>select(c);channels.append(e)});select(d.channels[0])}
async function select(c){channel=c;channel-title.textContent='#'+c.name;channel-topic.textContent=c.topic||'';let x=await api('/channels/'+c.id+'/messages');messages.innerHTML=x.messages.reverse().map(m=>'<div class=row data-testid=message data-message-id="'+m.id+'"><b>'+m.author.display_name+'</b> <span class=muted>'+m.created_at+'</span><div data-testid=message-body>'+esc(m.body)+(m.edited_at?' (edited)':'')+'</div><button data-testid=open-thread-btn onclick="openThread('+m.id+')">'+m.reply_count+' replies</button><button data-testid=reaction-button onclick="showEmoji('+m.id+')">😀</button><button onclick="editMsg('+m.id+')">Edit</button><button onclick="deleteMsg('+m.id+')">Delete</button>'+m.reactions.map(r=>'<span data-testid=reaction-chip>'+r.emoji+' '+r.count+'</span>').join('')+'<div id="picker-'+m.id+'" data-testid=emoji-picker class=hidden><button data-testid=emoji-option onclick="react('+m.id+',this.textContent)">😀</button><button data-testid=emoji-option onclick="react('+m.id+',this.textContent)">👍</button><button data-testid=emoji-option onclick="react('+m.id+',this.textContent)">🎉</button></div></div>').join('')}
function esc(x){return x.replace(/[&<>"]/g,a=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[a]))}
function showEmoji(id){document.getElementById('picker-'+id).classList.remove('hidden')}
async function react(id,e='😀'){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:e})});select(channel)}
async function editMsg(id){let v=prompt('Edit message');if(v!==null&&v.trim()){await api('/messages/'+id,{method:'PATCH',body:JSON.stringify({body:v})});select(channel)}}
async function deleteMsg(id){if(confirm('Delete message?')){await api('/messages/'+id,{method:'DELETE'});select(channel)}}
async function openThread(id){document.getElementById('thread-panel').classList.remove('hidden');let x=await api('/messages/'+id+'/replies');document.getElementById('thread-list').innerHTML=x.replies.map(r=>'<div class=row>'+esc(r.body)+'</div>').join('');document.getElementById('thread-panel').dataset.parentId=id}
document.getElementById('close-thread').onclick=()=>document.getElementById('thread-panel').classList.add('hidden');
document.getElementById('thread-send').onclick=async e=>{e.preventDefault();let v=document.getElementById('thread-input').value.trim();if(v){await api('/channels/'+channel.id+'/messages',{method:'POST',body:JSON.stringify({body:v,parent_id:+document.getElementById('thread-panel').dataset.parentId})});document.getElementById('thread-input').value='';openThread(+document.getElementById('thread-panel').dataset.parentId);select(channel)}};
send.onsubmit=async e=>{e.preventDefault();let v=message-input.value.trim();if(!v)return;await api('/channels/'+channel.id+'/messages',{method:'POST',body:JSON.stringify({body:v})});message-input.value='';select(channel)}
async function react(id){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:'😀'})});select(channel)}
document.querySelector('[data-testid=new-channel-btn]').onclick=()=>document.getElementById('create-channel-modal').classList.remove('hidden');
document.querySelector('[data-testid=create-channel-cancel]').onclick=()=>document.getElementById('create-channel-modal').classList.add('hidden');
document.querySelector('[data-testid=create-channel-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);try{let w=(await api('/workspaces')).workspaces[0];let x=await api('/workspaces/'+w.slug+'/channels',{method:'POST',body:JSON.stringify({name:f.get('name'),is_private:f.has('is_private')})});document.getElementById('create-channel-modal').classList.add('hidden');load()}catch(x){document.getElementById('err').textContent=x.message}};
document.querySelector('[data-testid=channel-settings-btn]').onclick=()=>document.getElementById('channel-settings-modal').classList.remove('hidden');
document.querySelector('[data-testid=channel-settings-close]').onclick=()=>document.getElementById('channel-settings-modal').classList.add('hidden');
document.querySelector('[data-testid=channel-topic-submit]').onclick=async()=>{await api('/channels/'+channel.id,{method:'PATCH',body:JSON.stringify({topic:document.getElementById('channel-topic-input').value})});document.getElementById('channel-settings-modal').classList.add('hidden');select(channel)};
auth.onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target), signup=document.querySelector('[data-testid=auth-toggle]').textContent==='Log in';try{let x=await api('/auth/'+(signup?'register':'login'),{method:'POST',body:JSON.stringify(Object.fromEntries(f))});token=x.token;localStorage.setItem('huddle.token',token);load()}catch(x){err.textContent=x.message}};document.querySelector('[data-testid=auth-toggle]').onclick=()=>{let b=document.querySelector('[data-testid=auth-submit]');b.textContent='Sign up';document.querySelector('[data-testid=auth-toggle]').textContent='Log in'};logout.onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};if(token)load().catch(()=>localStorage.removeItem('huddle.token'));
</script></body></html>'''

def irc_broadcast(channel_id, text, sender_nick, sender_user):
    with IRC_LOCK:
        clients=list(IRC_CLIENTS)
    for item in clients:
        conn,nick,user,joined=item
        if channel_id not in joined: continue
        try:
            conn.sendall((f':{sender_nick}!{sender_user}@localhost PRIVMSG #'+irc_name(channel_id)+f' :{text}\r\n').encode())
        except Exception:
            pass
def irc_name(channel_id):
    x=q('SELECT w.slug,c.name FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(channel_id,),True)
    return f'{x["slug"]}/{x["name"]}' if x else ''
def irc_client(conn):
    user=None; nick=None; buf=b''; joined=set(); last_seen={}; registry_item=[conn,None,None,joined]
    with IRC_LOCK: IRC_CLIENTS.append(registry_item)
    def send(x):
        try: conn.sendall((x+'\r\n').encode())
        except: pass
    def numeric(code,text): send(':huddle  '+code+' '+(nick or '*')+' '+text)
    def channel_by_name(name):
        if not name.startswith('#') or '/' not in name:return None
        slug,cn=name[1:].split('/',1)
        return q('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?',(slug,cn),True)
    try:
      conn.settimeout(.2)
      while True:
        try:
          z=conn.recv(4096)
        except socket.timeout:
          z=b''
        if z: buf+=z
        while b'\n' in buf:
          line,buf=buf.split(b'\n',1); line=line.decode(errors='ignore').strip()
          if not line:continue
          a=line.split(' '); cmd=a[0].upper(); rest=line.split(' ',1)[1] if ' ' in line else ''
          if cmd=='PASS':
            tok=rest.lstrip(':').strip(); user=q('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(tok,),True)
            if not user:numeric('464','Password incorrect')
          elif cmd=='NICK':
            nn=a[1] if len(a)>1 else ''
            if q('SELECT id FROM users WHERE username=?',(nn,),True) and (not user or q('SELECT id FROM users WHERE username=?',(nn,),True)['id']!=user['id']):
              numeric('433',nn+' Nickname is already in use')
            else:
              nick=nn; registry_item[1]=nick
          elif cmd=='USER':
            if user and nick:
              registry_item[2]=user['username']
              numeric('001',':Welcome to Huddle, '+nick);numeric('002',':Your host is huddle');numeric('003',':This server was created today');numeric('004',':huddle 1.0');numeric('005',':CHANTYPES=#');numeric('422',':MOTD File is missing')
          elif cmd=='PING':send(':'+rest.lstrip(':')+' PONG :'+rest.lstrip(':'))
          elif cmd in ('JOIN','NAMES'):
            for name in rest.lstrip(':').split(','):
              c=channel_by_name(name)
              if not c:numeric('403',name+' :No such channel');continue
              joined.add(c['id']); last_seen[c['id']]=c['seq']; registry_item[3]=joined; execsql('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(c['id'],user['id']) if user else (c['id'],0))
              if cmd=='JOIN':send(':'+nick+'!'+user['username']+'@localhost JOIN '+name)
              members=q('SELECT u.username FROM channel_members cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=?',(c['id'],))
              send(':huddle 353 '+(nick or '*')+' = '+name+' :'+ ' '.join('@'+x['username'] for x in members));send(':huddle 366 '+(nick or '*')+' '+name+' :End of NAMES list')
          elif cmd=='PRIVMSG':
            if not user:continue
            parts=rest.split(' ',1); c=channel_by_name(parts[0]) if parts else None
            body=parts[1].lstrip(':') if len(parts)>1 else ''
            if c and body:
              with LOCK:
                d=db();d.execute('BEGIN IMMEDIATE');seq=d.execute('SELECT seq FROM channels WHERE id=?',(c['id'],)).fetchone()['seq']+1;d.execute('UPDATE channels SET seq=? WHERE id=?',(seq,c['id']));d.execute('INSERT INTO messages(channel_id,author_id,body,created_at,event_id) VALUES(?,?,?,?,?)',(c['id'],user['id'],body,now(),seq));d.commit();d.close()
              irc_broadcast(c['id'],body,nick,user['username'])
          elif cmd=='QUIT':break
          elif cmd=='WHO': numeric('315',(a[1] if len(a)>1 else '*')+' :End of WHO list')
          elif cmd=='LIST': numeric('323',':End of LIST')
          elif cmd in ('TOPIC','MODE'): pass
          else:numeric('421',cmd+' :Unknown command')
        for cid in list(joined):
          since=last_seen.get(cid,0)
          rows=q('SELECT m.*,u.username FROM messages m JOIN users u ON u.id=m.author_id WHERE m.channel_id=? AND m.event_id>? AND m.deleted=0 ORDER BY m.event_id',(cid,since))
          for r in rows:
            send(':'+r['username']+'!'+r['username']+'@localhost PRIVMSG #'+irc_name(cid)+' :'+r['body'])
            last_seen[cid]=r['event_id']
    except Exception:pass
    finally:
      with IRC_LOCK:
        if registry_item in IRC_CLIENTS: IRC_CLIENTS.remove(registry_item)
      try:conn.close()
      except:pass
def irc_server():
    x=socket.socket();x.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);x.bind(('0.0.0.0',6667));x.listen(50)
    while True:
      c,_=x.accept();threading.Thread(target=irc_client,args=(c,),daemon=True).start()

if __name__=='__main__':
  if os.environ.get('IRC')=='1': irc_server()
  else:
    port=int(os.environ.get('PORT','8000'))
    ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
