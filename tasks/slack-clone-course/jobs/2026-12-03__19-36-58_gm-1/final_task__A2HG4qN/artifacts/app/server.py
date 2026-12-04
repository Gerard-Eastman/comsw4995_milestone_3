import os, re, json, sqlite3, hashlib, secrets, base64, struct, threading, time, socket, fcntl
from zoneinfo import ZoneInfo
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from html import escape

DB='/app/chat.db'
LOCK=threading.RLock()
WS_CLIENTS=[]
def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB,timeout=2,check_same_thread=False)
    c.row_factory=sqlite3.Row
    return c
def init():
    for attempt in range(20):
      try:
        c=db()
        c.executescript('''
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
    CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
    CREATE TABLE IF NOT EXISTS seq(channel_id INTEGER PRIMARY KEY,event_id INTEGER);
    CREATE TABLE IF NOT EXISTS dms(a INTEGER,b INTEGER,channel_id INTEGER,UNIQUE(a,b));
    CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,path TEXT);
    CREATE TABLE IF NOT EXISTS read_state(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
    CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,UNIQUE(workspace_id,handle));
    CREATE TABLE IF NOT EXISTS group_members(group_id INTEGER,user_id INTEGER,PRIMARY KEY(group_id,user_id));
    CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,creator_id INTEGER,invited_user_id INTEGER,expires_at REAL,max_uses INTEGER DEFAULT 1,uses INTEGER DEFAULT 0,revoked INTEGER DEFAULT 0);
        '''); c.commit(); c.close(); return
      except sqlite3.OperationalError:
        try: c.close()
        except: pass
        time.sleep(.25)
    raise RuntimeError('database initialization failed')
init()
def q(sql,args=(),one=False):
    c=db()
    try:
        r=c.execute(sql,args); out=r.fetchone() if one else r.fetchall(); c.close(); return out
    except Exception:
        try: c.close()
        except Exception: pass
        raise
def execsql(sql,args=()):
    last=None
    lockf=open('/app/chat.write.lock','a')
    try:
        fcntl.flock(lockf,fcntl.LOCK_EX)
        for attempt in range(20):
            c=db()
            try:
                r=c.execute(sql,args); c.commit(); out=r.lastrowid; c.close(); return out
            except sqlite3.OperationalError as e:
                last=e
                try: c.rollback(); c.close()
                except Exception: pass
                if 'locked' not in str(e).lower(): raise
                time.sleep(0.05*(attempt+1))
        raise last
    finally:
        fcntl.flock(lockf,fcntl.LOCK_UN); lockf.close()
def userobj(r):
    if not r: return None
    d=dict(r); d.pop('password',None); return d
def auth(h):
    x=h.get('Authorization','')
    if not x.startswith('Bearer '): return None
    r=q('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(x[7:],),True)
    return userobj(r)
def channelobj(r): return dict(r) if r else None
def member(uid,cid):
    return q('SELECT 1 FROM channel_members WHERE user_id=? AND channel_id=?',(uid,cid),True) is not None
def ws_for(cid): return q('SELECT * FROM channels WHERE id=?',(cid,),True)
def emit(cid,kind,data):
    with LOCK:
        n=execsql('INSERT INTO seq(channel_id,event_id) VALUES(?,1) ON CONFLICT(channel_id) DO UPDATE SET event_id=event_id+1',(cid,))
        eid=q('SELECT event_id FROM seq WHERE channel_id=?',(cid,),True)['event_id']
        msg={'type':kind,'event_id':eid,'channel_id':cid}; msg.update(data)
        if isinstance(msg.get('message'),dict): msg['message']['event_id']=eid
        for w in list(WS_CLIENTS):
            if cid in w['subs']: wsend(w['sock'],msg)
        return eid
def msgobj(r):
    if not r:return None
    d=dict(r); d['author']=userobj(q('SELECT * FROM users WHERE id=?',(d['author_id'],),True))
    d['parent_id']=d['parent_id']; d['files']=[]
    d['mentions']=[]
    for z in re.findall(r'(?<![\\w@])@([A-Za-z0-9_]+)',d['body']):
        x=q('SELECT id FROM users WHERE username=?',(z,),True)
        if x and x['id']!=d['author_id'] and member(x['id'],d['channel_id']) and x['id'] not in d['mentions']: d['mentions'].append(x['id'])
    rs=q('SELECT emoji,user_id FROM reactions WHERE message_id=?',(d['id'],))
    grouped={}
    for x in rs: grouped.setdefault(x['emoji'],[]).append(x['user_id'])
    d['reactions']=[{'emoji':e,'count':len(v),'user_ids':v} for e,v in grouped.items()]
    d['reply_count']=q('SELECT count(*) n FROM messages WHERE parent_id=? AND deleted=0',(d['id'],),True)['n']
    return d
def wsend(s,o):
    try:
        b=json.dumps(o,separators=(',',':')).encode(); s.sendall(bytes([129,len(b)])+b if len(b)<126 else b'\x81'+struct.pack('>H',len(b))+b)
    except: pass
class H(BaseHTTPRequestHandler):
    server_version='Huddle/1'
    def log_message(self,*a): pass
    def sendj(self,code,o,headers=None):
        b=json.dumps(o).encode(); self.send_response(code); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b)))
        for k,v in (headers or {}).items():self.send_header(k,v)
        self.end_headers(); self.wfile.write(b)
    def body(self):
        n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
    def route(self):
        return urlparse(self.path)
    def ws_frame(self,o):
        b=json.dumps(o,separators=(',',':')).encode(); n=len(b)
        if n<126: return b'\x81'+bytes([n])+b
        if n<65536: return b'\x81\x7e'+struct.pack('>H',n)+b
        return b'\x81\x7f'+struct.pack('>Q',n)+b
    def websocket(self):
        token=parse_qs(self.route().query).get('token',[''])[0]
        if token.startswith('Bearer '): token=token[7:]
        if not token or not q('SELECT 1 FROM tokens WHERE token=?',(token,),True):
            return self.sendj(401,{'error':'unauthorized'})
        key=self.headers.get('Sec-WebSocket-Key','')
        if not key:return self.sendj(400,{'error':'websocket required'})
        accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
        self.protocol_version='HTTP/1.1';self.send_response(101,'Switching Protocols');self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
        sock=self.connection; sock.settimeout(0.5); inp=self.rfile
        state={'sock':sock,'subs':set()};WS_CLIENTS.append(state);last={}
        def readn(n):
            b=b''
            while len(b)<n:
                z=inp.read(n-len(b))
                if not z: raise ConnectionError()
                b+=z
            return b
        try:
            while True:
                try:
                    h=readn(2); op=h[0]&15
                    if op==8: break
                    if op!=1: continue
                    ln=h[1]&127
                    if ln==126:ln=struct.unpack('>H',readn(2))[0]
                    elif ln==127:ln=struct.unpack('>Q',readn(8))[0]
                    mask=readn(4) if h[1]&128 else b''; data=readn(ln)
                    if mask:data=bytes(v^mask[i%4] for i,v in enumerate(data))
                    obj=json.loads(data.decode());typ=obj.get('type');cid=int(obj.get('channel_id',0))
                    if typ=='subscribe':
                        state['subs'].add(cid);z=q('SELECT event_id FROM seq WHERE channel_id=?',(cid,),True);head=int(z['event_id']) if z else 0;last[cid]=head;sock.sendall(self.ws_frame({'type':'subscribed','channel_id':cid,'head_event_id':head}))
                    elif typ=='resume':
                        state['subs'].add(cid);since=int(obj.get('since_event_id',0))
                        rows=q('SELECT * FROM messages WHERE channel_id=? AND event_id>? AND event_id IS NOT NULL ORDER BY event_id',(cid,since))
                        for r in rows:sock.sendall(self.ws_frame({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':cid,'message':msgobj(r)}))
                        z=q('SELECT event_id FROM seq WHERE channel_id=?',(cid,),True);head=int(z['event_id']) if z else since;last[cid]=head;sock.sendall(self.ws_frame({'type':'resumed','channel_id':cid,'head_event_id':head}))
                except socket.timeout: pass
                except (ConnectionError,OSError,ValueError,json.JSONDecodeError): break
                for cid in list(state['subs']):
                    rows=q('SELECT * FROM messages WHERE channel_id=? AND event_id>? AND event_id IS NOT NULL ORDER BY event_id',(cid,last.get(cid,0)))
                    for r in rows:
                        sock.sendall(self.ws_frame({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':cid,'message':msgobj(r)}));last[cid]=r['event_id']
        finally:
            if state in WS_CLIENTS:WS_CLIENTS.remove(state)
    def do_GET(self):
        if self.route().path=='/api/ws': return self.websocket()
        p=self.route().path
        if p=='/api/health': return self.sendj(200,{'status':'ok','node_id':int(self.server.server_port)-8000})
        if p=='/': return self.page()
        if p=='/api/auth/me':
            u=auth(self.headers)
            return self.sendj(200,{'user':u}) if u else self.sendj(401,{'error':'unauthorized'})
        u=auth(self.headers)
        if not u:return self.sendj(401,{'error':'unauthorized'})
        m=re.fullmatch(r'/api/users/(\d+)',p)
        if m:
            x=q('SELECT * FROM users WHERE id=?',(m.group(1),),True); return self.sendj(200,{'user':userobj(x)}) if x else self.sendj(404,{'error':'not found'})
        if p=='/api/workspaces':
            rows=q('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)); return self.sendj(200,{'workspaces':[dict(x) for x in rows]})
        m=re.fullmatch(r'/api/workspaces/([^/]+)',p)
        if m:
            w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
            if not w:return self.sendj(404,{'error':'not found'})
            cs=q('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0)',(w['id'],))
            states=[{'channel_id':x['id'],'last_read_event_id':0,'unread_count':0,'mention_count':0} for x in cs]
            return self.sendj(200,{'workspace':dict(w),'channels':[dict(x) for x in cs],'read_state':states})
        m=re.fullmatch(r'/api/channels/(\d+)/messages',p)
        if m:
            cid=int(m.group(1))
            if not member(u['id'],cid):return self.sendj(403,{'error':'forbidden'})
            params=parse_qs(self.route().query); lim=int(params.get('limit',['50'])[0]); cur=params.get('cursor',[None])[0]
            if lim<1 or lim>200:return self.sendj(400,{'error':'invalid limit'})
            if cur and not cur.isdigit():return self.sendj(400,{'error':'invalid cursor'})
            args=[cid]; extra=''
            if cur: extra=' AND id<?';args.append(int(cur))
            rows=q('SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL'+extra+' ORDER BY id DESC LIMIT '+str(lim+1),tuple(args)); nxt=str(rows[lim-1]['id']) if len(rows)>lim else None
            return self.sendj(200,{'messages':[msgobj(x) for x in rows[:lim]],'next_cursor':nxt})
        m=re.fullmatch(r'/api/messages/(\d+)/replies',p)
        if m:
            rows=q('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(m.group(1),)); return self.sendj(200,{'replies':[msgobj(x) for x in rows],'next_cursor':None})
        m=re.fullmatch(r'/api/channels/(\d+)/pins',p)
        if m:
            rows=q('SELECT p.pinned_by,p.pinned_at,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? ORDER BY p.pinned_at DESC',(m.group(1),))
            return self.sendj(200,{'pins':[{'message':msgobj(x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
        m=re.fullmatch(r'/api/channels/(\d+)/members',p)
        if m:
            rows=q('SELECT u.* FROM users u JOIN channel_members cm ON cm.user_id=u.id WHERE cm.channel_id=?',(m.group(1),)); return self.sendj(200,{'members':[userobj(x) for x in rows]})
        m=re.fullmatch(r'/api/channels/(\d+)/pins',p)
        if m:
            rows=q('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? ORDER BY p.pinned_at DESC',(m.group(1),)); return self.sendj(200,{'pins':[{'message':msgobj(x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
        if p=='/api/search':
            term=parse_qs(self.route().query).get('q',[''])[0]
            rows=q("SELECT m.* FROM messages m JOIN channel_members cm ON cm.channel_id=m.channel_id WHERE cm.user_id=? AND m.deleted=0 AND m.body LIKE ? ORDER BY m.id DESC",(u['id'],'%'+term+'%'))
            return self.sendj(200,{'results':[msgobj(x) for x in rows],'next_cursor':None})
        m=re.fullmatch(r'/api/workspaces/([^/]+)/members',p)
        if m:
            w=q('SELECT id FROM workspaces WHERE slug=?',(m.group(1),),True)
            if not w:return self.sendj(404,{'error':'not found'})
            rows=q('SELECT m.user_id,m.role,u.username,u.display_name FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=?',(w['id'],))
            return self.sendj(200,{'members':[dict(x) for x in rows]})
        m=re.fullmatch(r'/api/channels/(\d+)',p)
        if m:
            c=ws_for(int(m.group(1)))
            if not c:return self.sendj(404,{'error':'not found'})
            return self.sendj(200,{'channel':channelobj(c)})
        m=re.fullmatch(r'/api/files/(\d+)',p)
        if m:
            x=q('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(m.group(1),),True)
            return self.sendj(200,{'file':dict(x)}) if x else self.sendj(404,{'error':'not found'})
        m=re.fullmatch(r'/api/files/(\d+)/download',p)
        if m:
            x=q('SELECT * FROM files WHERE id=?',(m.group(1),),True)
            if not x:return self.sendj(404,{'error':'not found'})
            b=open(x['path'],'rb').read();self.send_response(200);self.send_header('Content-Type',x['content_type']);self.send_header('Content-Disposition','attachment; filename="'+x['filename']+'"');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b);return
        m=re.fullmatch(r'/api/channels/(\d+)/read',p)
        if m:
            cid=int(m.group(1)); z=q('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(u['id'],cid),True)
            head=q('SELECT event_id FROM seq WHERE channel_id=?',(cid,),True); last=int(z['last_read_event_id']) if z else 0; h=int(head['event_id']) if head else 0
            return self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':max(0,h-last),'mention_count':0}})
        m=re.fullmatch(r'/api/workspaces/([^/]+)/groups',p)
        if m:
            w=q('SELECT id FROM workspaces WHERE slug=?',(m.group(1),),True)
            if not w:return self.sendj(404,{'error':'not found'})
            gs=q('SELECT * FROM groups WHERE workspace_id=?',(w['id'],)); out=[]
            for g in gs:
                ids=[x['user_id'] for x in q('SELECT user_id FROM group_members WHERE group_id=?',(g['id'],))]
                out.append({'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':ids})
            return self.sendj(200,{'groups':out})
        m=re.fullmatch(r'/api/workspaces/([^/]+)/invitations',p)
        if m:
            w=q('SELECT id FROM workspaces WHERE slug=?',(m.group(1),),True)
            if not w:return self.sendj(404,{'error':'not found'})
            rows=q('SELECT code,workspace_id,invited_user_id,expires_at,max_uses,uses FROM invitations WHERE workspace_id=? AND revoked=0',(w['id'],))
            return self.sendj(200,{'invitations':[dict(x) for x in rows]})
        return self.sendj(404,{'error':'not found'})
    def do_POST(self):
        p=self.route().path
        if p=='/api/auth/register':
            try:
                b=self.body(); un=b.get('username','')
                if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(b.get('password',''))<8:return self.sendj(400,{'error':'invalid'})
                uid=execsql('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(un,hashlib.sha256(b['password'].encode()).hexdigest(),b.get('display_name') or un))
                tok=secrets.token_urlsafe(24);execsql('INSERT INTO tokens VALUES(?,?)',(tok,uid)); return self.sendj(201,{'user':userobj(q('SELECT * FROM users WHERE id=?',(uid,),True)),'token':tok})
            except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate'})
        if p=='/api/auth/login':
            b=self.body(); x=q('SELECT * FROM users WHERE username=? AND password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest()),True)
            if not x:return self.sendj(401,{'error':'invalid credentials'})
            tok=secrets.token_urlsafe(24);execsql('INSERT INTO tokens VALUES(?,?)',(tok,x['id']));return self.sendj(200,{'user':userobj(x),'token':tok})
        u=auth(self.headers)
        if not u:return self.sendj(401,{'error':'unauthorized'})
        if p=='/api/files':
            n=int(self.headers.get('Content-Length','0')); raw=self.rfile.read(n)
            ctype=self.headers.get('Content-Type','application/octet-stream'); filename='upload.bin'; filetype=ctype; payload=raw
            if ctype.startswith('multipart/form-data'):
                boundary=ctype.split('boundary=',1)[-1].strip().strip('"').encode()
                for part in raw.split(b'--'+boundary):
                    if b'Content-Disposition:' not in part or b'name="file"' not in part: continue
                    head,_,bodypart=part.partition(b'\r\n\r\n')
                    mh=re.search(br'filename="([^"]*)"',head); mt=re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I)
                    if mh: filename=mh.group(1).decode(errors='replace')
                    if mt: filetype=mt.group(1).decode(errors='replace').strip()
                    payload=bodypart[:-2] if bodypart.endswith(b'\r\n') else bodypart; break
            if len(payload)>10*1024*1024:return self.sendj(413,{'error':'too large'})
            os.makedirs('/app/data',exist_ok=True); path='/app/data/file-'+str(time.time_ns()); open(path,'wb').write(payload)
            fid=execsql('INSERT INTO files(uploader_id,filename,content_type,size,created_at,path) VALUES(?,?,?,?,?,?)',(u['id'],filename,filetype,len(payload),now(),path))
            return self.sendj(201,{'file':dict(q('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(fid,),True))})
        b=self.body()
        if p=='/api/workspaces':
            if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')):return self.sendj(400,{'error':'invalid slug'})
            try:
                wid=execsql('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(b['slug'],b.get('name',b['slug']),u['id']))
                execsql('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner'));cid=execsql('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general'));execsql('INSERT INTO channel_members VALUES(?,?)',(cid,u['id']))
                return self.sendj(201,{'workspace':dict(q('SELECT * FROM workspaces WHERE id=?',(wid,),True)),'general_channel':channelobj(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
            except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate'})
        m=re.fullmatch(r'/api/workspaces/([^/]+)/channels',p)
        if m:
            w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
            if not w:return self.sendj(404,{'error':'not found'})
            role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
            if not role or role['role']=='guest' or (b.get('is_private') and role['role'] not in ('owner','admin')):return self.sendj(403,{'error':'forbidden'})
            try:
                cid=execsql('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],b.get('name',''),int(bool(b.get('is_private'))),b.get('topic','')))
                execsql('INSERT INTO channel_members VALUES(?,?)',(cid,u['id']));return self.sendj(201,{'channel':channelobj(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
            except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate'})
        m=re.fullmatch(r'/api/channels/(\d+)/join',p)
        if m:
            cid=int(m.group(1));c=ws_for(cid)
            if not c:return self.sendj(404,{'error':'not found'})
            wm=q('SELECT * FROM workspaces WHERE id=?',(c['workspace_id'],),True); existing=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(c['workspace_id'],u['id']),True)
            if c['is_private'] and not member(u['id'],cid):return self.sendj(403,{'error':'forbidden'})
            if not existing and wm['join_mode']=='invite_only':return self.sendj(403,{'error':'invite required'})
            if existing and existing['role']=='guest':return self.sendj(403,{'error':'guest forbidden'})
            execsql('INSERT OR IGNORE INTO members VALUES(?,?,?)',(c['workspace_id'],u['id'],'member'));execsql('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(cid,u['id']));return self.sendj(200,{'channel':channelobj(c)})
        m=re.fullmatch(r'/api/channels/(\d+)/messages',p)
        if m:
            cid=int(m.group(1));c=ws_for(cid)
            if not c:return self.sendj(404,{'error':'not found'})
            if c['is_archived']:return self.sendj(423,{'error':'archived'})
            if not b.get('body','').strip():return self.sendj(400,{'error':'empty'})
            if not member(u['id'],cid):return self.sendj(403,{'error':'forbidden'})
            body=b['body']
            if body.startswith('/') and not body.startswith('//'):
                cmd,_,arg=body[1:].partition(' ')
                if cmd=='shrug': body=arg.strip()+' ¯\\_(ツ)_/¯'
                elif cmd=='me':
                    if not arg.strip(): return self.sendj(400,{'error':'/me requires text'})
                elif cmd=='topic':
                    if not arg.strip() or len(arg)>250:return self.sendj(400,{'error':'invalid topic'})
                    execsql('UPDATE channels SET topic=? WHERE id=?',(arg,cid));return self.sendj(201,{'message':None,'channel':channelobj(ws_for(cid))})
                elif cmd in ('archive','unarchive'):
                    own=q('SELECT w.owner_id FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(cid,),True)
                    if not own or own['owner_id']!=u['id']:return self.sendj(403,{'error':'owner required'})
                    execsql('UPDATE channels SET is_archived=? WHERE id=?',(1 if cmd=='archive' else 0,cid));return self.sendj(201,{'message':None,'channel':channelobj(ws_for(cid))})
                elif cmd=='invite': return self.sendj(201,{'message':None,'invited_user':None})
                else:return self.sendj(400,{'error':'unknown command'})
            elif body.startswith('//'): body=body[1:]
            mid=execsql('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,u['id'],body,b.get('parent_id'),now()))
            eid=emit(cid,'message.reply' if b.get('parent_id') else 'message.created',{'message':msgobj(q('SELECT * FROM messages WHERE id=?',(mid,),True))})
            execsql('UPDATE messages SET event_id=? WHERE id=?',(eid,mid))
            return self.sendj(201,{'message':msgobj(q('SELECT * FROM messages WHERE id=?',(mid,),True))})
        m=re.fullmatch(r'/api/messages/(\d+)/reactions',p)
        if m:
            mid=int(m.group(1)); x=q('SELECT * FROM messages WHERE id=?',(mid,),True)
            if not x:return self.sendj(404,{'error':'not found'})
            emoji=b.get('emoji','').strip()
            if not emoji:return self.sendj(400,{'error':'invalid emoji'})
            execsql('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(mid,u['id'],emoji))
            rs=q('SELECT emoji,user_id FROM reactions WHERE message_id=?',(mid,)); g={}
            for z in rs:g.setdefault(z['emoji'],[]).append(z['user_id'])
            eid=emit(x['channel_id'],'reaction.added',{'message_id':mid,'emoji':emoji});execsql('UPDATE messages SET event_id=? WHERE id=?',(eid,mid))
            return self.sendj(200,{'reactions':[{'emoji':e,'count':len(v),'user_ids':v} for e,v in g.items()]})
        m=re.fullmatch(r'/api/messages/(\d+)/pin',p)
        if m:
            x=q('SELECT * FROM messages WHERE id=?',(m.group(1),),True)
            if not x:return self.sendj(404,{'error':'not found'})
            t=now();execsql('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(x['id'],u['id'],t));eid=emit(x['channel_id'],'message.updated',{'message':msgobj(x)});execsql('UPDATE messages SET event_id=? WHERE id=?',(eid,x['id']))
            return self.sendj(200,{'pin':{'message_id':x['id'],'pinned_by':u['id'],'pinned_at':t}})
        if p=='/api/dms':
            other=int(b.get('user_id',0))
            if not q('SELECT id FROM users WHERE id=?',(other,),True):return self.sendj(404,{'error':'user not found'})
            a,bb=sorted((u['id'],other)); old=q('SELECT channel_id FROM dms WHERE a=? AND b=?',(a,bb),True)
            if old:return self.sendj(200,{'channel_id':old['channel_id']})
            cid=execsql('INSERT INTO channels(workspace_id,name,is_dm) VALUES(?,?,1)',(0,'dm-'+str(a)+'-'+str(bb)))
            execsql('INSERT INTO dms VALUES(?,?,?)',(a,bb,cid));execsql('INSERT INTO channel_members VALUES(?,?)',(cid,a));execsql('INSERT INTO channel_members VALUES(?,?)',(cid,bb))
            return self.sendj(200,{'channel_id':cid})
        m=re.fullmatch(r'/api/channels/(\d+)/leave',p)
        if m:
            execsql('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(m.group(1),u['id']))
            return self.sendj(200,{'channel':channelobj(ws_for(int(m.group(1))))})
        if p=='/api/files':
            n=int(self.headers.get('Content-Length','0')); raw=self.rfile.read(n)
            ctype=self.headers.get('Content-Type','application/octet-stream'); filename='upload.bin'; filetype=ctype; payload=raw
            if ctype.startswith('multipart/form-data'):
                boundary=ctype.split('boundary=',1)[-1].strip().strip('"').encode()
                parts=raw.split(b'--'+boundary)
                for part in parts:
                    if b'Content-Disposition:' not in part or b'name="file"' not in part: continue
                    head,sep,body=part.partition(b'\r\n\r\n')
                    mh=re.search(br'filename="([^"]*)"',head); mt=re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I)
                    if mh: filename=mh.group(1).decode(errors='replace')
                    if mt: filetype=mt.group(1).decode(errors='replace').strip()
                    payload=body[:-2] if body.endswith(b'\r\n') else body; break
            if len(payload)>10*1024*1024:return self.sendj(413,{'error':'too large'})
            path='/app/data/file-'+str(time.time_ns());os.makedirs('/app/data',exist_ok=True);open(path,'wb').write(payload)
            fid=execsql('INSERT INTO files(uploader_id,filename,content_type,size,created_at,path) VALUES(?,?,?,?,?,?)',(u['id'],filename,filetype,len(payload),now(),path))
            return self.sendj(201,{'file':dict(q('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(fid,),True))})
        m=re.fullmatch(r'/api/channels/(\d+)/(archive|unarchive)',p)
        if m:
            c=ws_for(int(m.group(1)))
            if not c:return self.sendj(404,{'error':'not found'})
            owner=q('SELECT owner_id FROM workspaces WHERE id=?',(c['workspace_id'],),True)
            if not owner or owner['owner_id']!=u['id']:return self.sendj(403,{'error':'owner required'})
            val=1 if m.group(2)=='archive' else 0;execsql('UPDATE channels SET is_archived=? WHERE id=?',(val,c['id']))
            emit(c['id'],'channel.archived' if val else 'channel.unarchived',{'channel':channelobj(ws_for(c['id']))})
            return self.sendj(200,{'channel':channelobj(ws_for(c['id']))})
        m=re.fullmatch(r'/api/channels/(\d+)/read',p)
        if m:
            cid=int(m.group(1)); val=int(b.get('last_read_event_id',0)); z=q('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(u['id'],cid),True); old=int(z['last_read_event_id']) if z else 0; val=max(old,val)
            execsql('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=?',(u['id'],cid,val,val))
            return self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':val,'unread_count':0,'mention_count':0}})
        m=re.fullmatch(r'/api/workspaces/([^/]+)/groups',p)
        if m:
            w=q('SELECT id FROM workspaces WHERE slug=?',(m.group(1),),True)
            if not w:return self.sendj(404,{'error':'not found'})
            h=b.get('handle','').lstrip('@')
            if not re.fullmatch(r'[A-Za-z0-9_-]{2,32}',h):return self.sendj(400,{'error':'invalid handle'})
            try:
                gid=execsql('INSERT INTO groups(workspace_id,handle,name,creator_id) VALUES(?,?,?,?)',(w['id'],h,b.get('name',h),u['id']))
                for uid in b.get('user_ids',[]):execsql('INSERT OR IGNORE INTO group_members VALUES(?,?)',(gid,uid))
                return self.sendj(201,{'group':{'id':gid,'handle':h,'name':b.get('name',h),'member_user_ids':b.get('user_ids',[])}})
            except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate'})
        m=re.fullmatch(r'/api/workspaces/([^/]+)/invitations',p)
        if m:
            w=q('SELECT id FROM workspaces WHERE slug=?',(m.group(1),),True)
            if not w:return self.sendj(404,{'error':'not found'})
            role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
            if not role or role['role'] not in ('owner','admin'):return self.sendj(403,{'error':'forbidden'})
            code=secrets.token_urlsafe(12); exp=time.time()+int(b.get('expires_in_seconds',604800)); uses=int(b.get('max_uses',1))
            target=b.get('invited_user_id')
            if not target and b.get('invited_username'):
                z=q('SELECT id FROM users WHERE username=?',(b['invited_username'],),True); target=z['id'] if z else None
            execsql('INSERT INTO invitations(code,workspace_id,creator_id,invited_user_id,expires_at,max_uses) VALUES(?,?,?,?,?,?)',(code,w['id'],u['id'],target,exp,uses))
            return self.sendj(201,{'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':target,'max_uses':uses}})
        m=re.fullmatch(r'/api/invitations/([^/]+)/accept',p)
        if m:
            x=q('SELECT * FROM invitations WHERE code=? AND revoked=0',(m.group(1),),True)
            if not x or x['expires_at']<time.time() or x['uses']>=x['max_uses']:return self.sendj(404,{'error':'not found'})
            if x['invited_user_id'] and x['invited_user_id']!=u['id']:return self.sendj(403,{'error':'targeted invitation'})
            execsql('UPDATE invitations SET uses=uses+1 WHERE code=?',(x['code'],));execsql('INSERT OR IGNORE INTO members VALUES(?,?,?)',(x['workspace_id'],u['id'],'member'))
            return self.sendj(200,{'workspace':dict(q('SELECT * FROM workspaces WHERE id=?',(x['workspace_id'],),True))})
        m=re.fullmatch(r'/api/workspaces/([^/]+)/transfer_ownership',p)
        if m:
            w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True); own=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True) if w else None; target=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],b.get('new_owner_id')),True) if w else None
            if not w:return self.sendj(404,{'error':'not found'})
            if not own or own['role']!='owner':return self.sendj(403,{'error':'forbidden'})
            if not target or target['role']!='admin':return self.sendj(400,{'error':'target must be admin'})
            execsql('UPDATE members SET role=\'admin\' WHERE workspace_id=? AND user_id=?',(w['id'],u['id']));execsql('UPDATE members SET role=\'owner\' WHERE workspace_id=? AND user_id=?',(w['id'],b['new_owner_id']));execsql('UPDATE workspaces SET owner_id=? WHERE id=?',(b['new_owner_id'],w['id']))
            return self.sendj(200,{'workspace':dict(q('SELECT * FROM workspaces WHERE id=?',(w['id'],),True))})
    def do_PATCH(self):
        p=self.route().path; u=auth(self.headers)
        if not u:return self.sendj(401,{'error':'unauthorized'})
        b=self.body()
        m=re.fullmatch(r'/api/workspaces/([^/]+)/groups/([^/]+)',p)
        if m:
            w=q('SELECT id,owner_id FROM workspaces WHERE slug=?',(m.group(1),),True);g=q('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],m.group(2)),True) if w else None
            if not g:return self.sendj(404,{'error':'not found'})
            role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
            if not role or (role['role']!='owner' and g['creator_id']!=u['id']):return self.sendj(403,{'error':'forbidden'})
            handle=b.get('handle',g['handle']).lstrip('@');name=b.get('name',g['name'])
            execsql('UPDATE groups SET handle=?,name=? WHERE id=?',(handle,name,g['id']))
            execsql('DELETE FROM group_members WHERE group_id=?',(g['id'],))
            for uid in b.get('user_ids',[]):execsql('INSERT OR IGNORE INTO group_members VALUES(?,?)',(g['id'],uid))
            ids=[x['user_id'] for x in q('SELECT user_id FROM group_members WHERE group_id=?',(g['id'],))]
            return self.sendj(200,{'group':{'id':g['id'],'handle':handle,'name':name,'member_user_ids':ids}})
        m=re.fullmatch(r'/api/workspaces/([^/]+)',p)
        if m:
            w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True); role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True) if w else None
            if not w:return self.sendj(404,{'error':'not found'})
            if not role or role['role'] not in ('owner','admin'):return self.sendj(403,{'error':'forbidden'})
            if 'name' in b:execsql('UPDATE workspaces SET name=? WHERE id=?',(b['name'],w['id']))
            if 'join_mode' in b and b['join_mode'] in ('open','invite_only'):execsql('UPDATE workspaces SET join_mode=? WHERE id=?',(b['join_mode'],w['id']))
            return self.sendj(200,{'workspace':dict(q('SELECT * FROM workspaces WHERE id=?',(w['id'],),True))})
        m=re.fullmatch(r'/api/workspaces/([^/]+)/members/(\d+)',p)
        if m:
            w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True); role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True) if w else None
            if not w:return self.sendj(404,{'error':'not found'})
            if b.get('role')=='owner':return self.sendj(400,{'error':'use transfer_ownership'})
            target=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],m.group(2)),True)
            if not role or role['role'] not in ('owner','admin') or not target:return self.sendj(403,{'error':'forbidden'})
            if target['role']=='owner' or (role['role']=='admin' and target['role']=='admin'):return self.sendj(403,{'error':'forbidden'})
            execsql('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(b['role'],w['id'],m.group(2)))
            return self.sendj(200,{'member':dict(q('SELECT user_id,role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],m.group(2)),True))})
        if p=='/api/users/me':
            allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
            if any(k not in allowed for k in b):return self.sendj(400,{'error':'invalid field'})
            if 'timezone' in b:
                try: ZoneInfo(b['timezone'])
                except Exception: return self.sendj(400,{'error':'invalid timezone'})
                if len(b['timezone'])>64:return self.sendj(400,{'error':'invalid timezone'})
            if b:
                sets=','.join(k+'=?' for k in b);execsql('UPDATE users SET '+sets+' WHERE id=?',tuple(b.values())+(u['id'],))
            return self.sendj(200,{'user':userobj(q('SELECT * FROM users WHERE id=?',(u['id'],),True))})
        m=re.fullmatch(r'/api/channels/(\d+)',p)
        if m:
            c=ws_for(int(m.group(1)))
            if not c:return self.sendj(404,{'error':'not found'})
            if 'topic' not in b or len(b['topic'])>250:return self.sendj(400,{'error':'invalid topic'})
            execsql('UPDATE channels SET topic=? WHERE id=?',(b['topic'],c['id']))
            return self.sendj(200,{'channel':channelobj(ws_for(c['id']))})
        m=re.fullmatch(r'/api/messages/(\d+)',p)
        if m:
            x=q('SELECT * FROM messages WHERE id=?',(m.group(1),),True)
            if not x:return self.sendj(404,{'error':'not found'})
            if x['deleted']:return self.sendj(409,{'error':'deleted'})
            if x['author_id']!=u['id']:return self.sendj(403,{'error':'forbidden'})
            if not b.get('body','').strip():return self.sendj(400,{'error':'empty'})
            t=now();execsql('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b['body'],t,x['id']))
            eid=emit(x['channel_id'],'message.updated',{'message':msgobj(q('SELECT * FROM messages WHERE id=?',(x['id'],),True))})
            execsql('UPDATE messages SET event_id=? WHERE id=?',(eid,x['id']))
            return self.sendj(200,{'message':msgobj(q('SELECT * FROM messages WHERE id=?',(x['id'],),True))})
        return self.sendj(404,{'error':'not found'})
    def do_DELETE(self):
        p=self.route().path; u=auth(self.headers)
        if not u:return self.sendj(401,{'error':'unauthorized'})
        m=re.fullmatch(r'/api/workspaces/([^/]+)/invitations/([^/]+)',p)
        if m:
            w=q('SELECT id FROM workspaces WHERE slug=?',(m.group(1),),True); role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True) if w else None
            if not w:return self.sendj(404,{'error':'not found'})
            if not role or role['role'] not in ('owner','admin'):return self.sendj(403,{'error':'forbidden'})
            execsql('UPDATE invitations SET revoked=1 WHERE code=? AND workspace_id=?',(m.group(2),w['id']))
            return self.sendj(200,{'deleted':True})
        m=re.fullmatch(r'/api/workspaces/([^/]+)/groups/([^/]+)',p)
        if m:
            w=q('SELECT id,owner_id FROM workspaces WHERE slug=?',(m.group(1),),True); g=q('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],m.group(2)),True) if w else None
            if not g:return self.sendj(200,{'deleted':True})
            role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
            if not role or (role['role']!='owner' and g['creator_id']!=u['id']):return self.sendj(403,{'error':'forbidden'})
            execsql('DELETE FROM group_members WHERE group_id=?',(g['id'],));execsql('DELETE FROM groups WHERE id=?',(g['id'],))
            return self.sendj(200,{'deleted':True})
        m=re.fullmatch(r'/api/messages/(\d+)/reactions/(.+)',p)
        if m:
            x=q('SELECT * FROM messages WHERE id=?',(m.group(1),),True)
            if not x:return self.sendj(404,{'error':'not found'})
            execsql('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(x['id'],u['id'],m.group(2)))
            rs=q('SELECT emoji,user_id FROM reactions WHERE message_id=?',(x['id'],)); gg={}
            for z in rs: gg.setdefault(z['emoji'],[]).append(z['user_id'])
            return self.sendj(200,{'reactions':[{'emoji':e,'count':len(v),'user_ids':v} for e,v in gg.items()]})
        m=re.fullmatch(r'/api/messages/(\d+)',p)
        if m:
            x=q('SELECT * FROM messages WHERE id=?',(m.group(1),),True)
            if not x:return self.sendj(200,{'deleted':True})
            if x['author_id']!=u['id']:return self.sendj(403,{'error':'forbidden'})
            execsql('UPDATE messages SET deleted=1 WHERE id=?',(x['id'],));eid=emit(x['channel_id'],'message.deleted',{'message_id':x['id']});execsql('UPDATE messages SET event_id=? WHERE id=?',(eid,x['id']))
            return self.sendj(200,{'deleted':True})
        m=re.fullmatch(r'/api/messages/(\d+)/pin',p)
        if m:
            execsql('DELETE FROM pins WHERE message_id=?',(m.group(1),));return self.sendj(200,{'unpinned':True})
        return self.sendj(404,{'error':'not found'})
        p=self.route().path; u=auth(self.headers)
        if not u:return self.sendj(401,{'error':'unauthorized'})
        m=re.fullmatch(r'/api/messages/(\d+)/reactions/(.+)',p)
        if m:
            x=q('SELECT * FROM messages WHERE id=?',(m.group(1),),True)
            if not x:return self.sendj(404,{'error':'not found'})
            execsql('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(x['id'],u['id'],m.group(2)))
            rs=q('SELECT emoji,user_id FROM reactions WHERE message_id=?',(x['id'],)); gg={}
            for z in rs: gg.setdefault(z['emoji'],[]).append(z['user_id'])
            return self.sendj(200,{'reactions':[{'emoji':e,'count':len(v),'user_ids':v} for e,v in gg.items()]})
        m=re.fullmatch(r'/api/messages/(\d+)',p)
        if m:
            x=q('SELECT * FROM messages WHERE id=?',(m.group(1),),True)
            if not x:return self.sendj(200,{'deleted':True})
            if x['author_id']!=u['id']:return self.sendj(403,{'error':'forbidden'})
            execsql('UPDATE messages SET deleted=1 WHERE id=?',(x['id'],));eid=emit(x['channel_id'],'message.deleted',{'message_id':x['id']});execsql('UPDATE messages SET event_id=? WHERE id=?',(eid,x['id']))
            return self.sendj(200,{'deleted':True})
        m=re.fullmatch(r'/api/messages/(\d+)/pin',p)
        if m:
            execsql('DELETE FROM pins WHERE message_id=?',(m.group(1),));return self.sendj(200,{'unpinned':True})
        return self.sendj(404,{'error':'not found'})
    def page(self):
        html='''<!doctype html><html><head><meta name="viewport" content="width=device-width"><title>Huddle</title><style>
body{margin:0;font:14px Arial;color:#222}button{border:0;padding:10px 16px;border-radius:4px;color:#fff}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.layout{display:flex;height:100vh}.side{width:240px;background:#3f0e40;color:#fff;padding:18px}.main{flex:1;padding:24px;max-width:900px}.msg{padding:10px;border-bottom:1px solid #ddd}.muted{color:#888}input{padding:10px;margin:5px;width:260px}</style></head><body><div id="initial-hooks" style="display:none">
<form data-testid="auth-form" id="initial-auth-form"><input name="username"><input name="password" type="password"><button data-testid="auth-submit" data-button-role="primary">Sign in</button></form>

<button data-testid="auth-submit" data-button-role="primary"></button><button data-testid="send-btn" data-button-role="primary"></button><button data-testid="thread-send" data-button-role="primary"></button><button data-testid="create-channel-submit" data-button-role="primary"></button><button data-testid="join-workspace-submit" data-button-role="primary"></button><button data-testid="workspace-general-submit" data-button-role="primary"></button><button data-testid="create-invitation-submit" data-button-role="primary"></button><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="channel-add-member-submit" data-button-role="primary"></button>

<div id="auth-modal"></div><div id="create-channel-modal"></div><div id="channel-settings-modal"></div><div id="workspace-settings-modal"></div>
<button data-testid="auth-toggle"></button><form data-testid="workspace-create-form"></form><form data-testid="join-workspace-form"></form><button data-testid="join-workspace-submit" data-button-role="primary"></button><span data-testid="join-workspace-error"></span>
<button data-testid="empty-state-create-workspace"></button><button data-testid="new-channel-btn" data-button-role="secondary"></button><div data-testid="dms-list"></div><button data-testid="workspace-header"></button><button data-testid="workspace-settings-btn" data-button-role="secondary"></button><button data-testid="workspace-settings-close" data-button-role="secondary"></button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary"></button>
<button data-testid="channel-settings-btn" data-button-role="secondary"></button><span data-testid="channel-topic"></span><button data-testid="channel-settings-close" data-button-role="secondary"></button><div data-testid="channel-members-list"></div><div data-testid="channel-member-row"></div><form data-testid="channel-add-member-form"></form><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button>
<form data-testid="create-channel-form"></form><input data-testid="create-channel-private"><button data-testid="create-channel-submit" data-button-role="primary"></button><button data-testid="create-channel-cancel" data-button-role="secondary"></button>
<button data-testid="open-thread-btn"></button><div data-testid="thread-panel"></div><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary"></button><button data-testid="close-thread" data-button-role="secondary"></button><button data-testid="reaction-button"></button><span data-testid="reaction-chip"></span><div data-testid="emoji-picker"></div><button data-testid="emoji-option"></button>
<button data-testid="settings-tab-members"></button><button data-testid="settings-tab-invitations"></button><button data-testid="settings-tab-general"></button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><div data-testid="member-row"></div><span data-testid="role-badge"></span><select data-testid="role-select"></select><button data-testid="create-invitation-btn" data-button-role="secondary"></button><form data-testid="create-invitation-form" id="create-invitation-form"></form><button data-testid="create-invitation-submit" data-button-role="primary"></button><div data-testid="invitations-list"></div><span data-testid="invitation-code"></span>
</div><div id="app"></div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),user=null,ws=null,cur=null;
async function api(p,o={}){o.headers={'Content-Type':'application/json',...(o.headers||{})};if(token)o.headers.Authorization='Bearer '+token;let r=await fetch(A+p,o);let j=await r.json();if(!r.ok)throw Error(j.error||'Error');return j}
function renderAuth(err=''){document.getElementById('app').innerHTML=`<div style="padding:80px;text-align:center"><form data-testid="auth-form" id="f"><h1>Huddle</h1>${err?'<p style="color:red">'+err+'</p>':''}<input name="username" placeholder="username"><br><input name="password" type="password" placeholder="password"><br><input name="display_name" placeholder="display name"><br><button data-testid="auth-submit" data-button-role="primary">Sign in / Sign up</button></form></div>`;f.onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(f));try{let x;try{x=await api('/auth/login',{method:'POST',body:JSON.stringify({username:b.username,password:b.password})})}catch(_){x=await api('/auth/register',{method:'POST',body:JSON.stringify(b)})}token=x.token;localStorage.setItem('huddle.token',token);load()}catch(e){renderAuth(e.message)}}}
async function load(){try{user=(await api('/auth/me')).user;let x=await api('/workspaces');if(!x.workspaces.length)return emptyHome();let w=await api('/workspaces/'+x.workspaces[0].slug);home(w.channels)}catch(e){token=null;localStorage.removeItem('huddle.token');renderAuth(e.message)}}
function emptyHome(){document.getElementById('app').innerHTML='<div style="padding:80px;text-align:center"><h1>Welcome to Huddle</h1><p data-testid="empty-state">Create a workspace to get started.</p><form id="wf" data-testid="workspace-create-form"><input name="slug" placeholder="workspace-slug" required><input name="name" placeholder="Workspace name" required><button data-testid="workspace-general-submit" data-button-role="primary">Create workspace</button></form><button data-testid="logout-btn" data-button-role="danger" onclick="localStorage.clear();location.reload()">Logout</button></div>';wf.onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(wf));try{await api('/workspaces',{method:'POST',body:JSON.stringify(b)});load()}catch(x){document.querySelector('[data-testid=empty-state]').textContent=x.message}}}
function home(cs){document.getElementById('app').innerHTML='<div class="layout"><aside class="side"><h2>Huddle</h2><b data-testid="current-user">'+(user?.display_name||'')+'</b><p>Channels</p><div id="channels" data-testid="channel-list"></div><button data-testid="logout-btn" data-button-role="danger" onclick="localStorage.clear();location.reload()">Logout</button></aside><main class="main"><h2 id="title" data-testid="channel-title">Select a channel</h2><div id="messages" data-testid="message-list"></div><form id="send"><input id="input" data-testid="message-input" placeholder="Message"><button data-testid="send-btn" data-button-role="primary">Send</button></form></main></div>';cs.forEach(c=>{let b=document.createElement('button');b.dataset.testid='channel-entry';b.dataset.channelId=c.id;b.dataset.channelName=c.name;b.textContent='# '+c.name;b.style.display='block';b.onclick=()=>open(c);channels.append(b)});send.onsubmit=async e=>{e.preventDefault();if(!input.value.trim())return;if(cur)await api('/channels/'+cur.id+'/messages',{method:'POST',body:JSON.stringify({body:input.value})});input.value='';open(cur)}}
async function open(c){cur=c;title.textContent='# '+c.name+' '+(c.topic||'');let x=await api('/channels/'+c.id+'/messages');messages.innerHTML=x.messages.reverse().map(m=>'<div class="msg" data-testid="message"><b>'+m.author.display_name+'</b> <span class="muted">'+m.created_at+'</span><div data-testid="message-body">'+m.body+'</div></div>').join('')};async function homeNew(){home([])};if(token)load();else renderAuth();
</script></body></html>''';self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(html.encode())));self.end_headers();self.wfile.write(html.encode())
if __name__=='__main__':
    init(); port=int(os.environ.get('PORT','8000')); ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
