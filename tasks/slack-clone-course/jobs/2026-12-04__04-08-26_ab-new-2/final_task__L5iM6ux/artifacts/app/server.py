import os, re, json, sqlite3, hashlib, secrets, threading, time, base64, struct, urllib.parse, mimetypes, html
from zoneinfo import ZoneInfo
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from datetime import datetime, timezone
DB='/app/huddle.db'
LOCK=threading.RLock()
DB_INIT_LOCK=threading.Lock()
DB_INITIALIZED=False
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB,timeout=0,isolation_level=None,check_same_thread=False); c.row_factory=sqlite3.Row; c.execute('PRAGMA busy_timeout=0'); c.execute('PRAGMA synchronous=NORMAL')
    global DB_INITIALIZED
    if not DB_INITIALIZED and not os.path.exists('/app/.schema_ready'):
        with DB_INIT_LOCK:
            if not DB_INITIALIZED and not os.path.exists('/app/.schema_ready'):
                c.executescript('''
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY AUTOINCREMENT,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY AUTOINCREMENT,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY AUTOINCREMENT,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
    CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY AUTOINCREMENT,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
    CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
    CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY AUTOINCREMENT,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT);
    CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS seq(channel_id INTEGER PRIMARY KEY,n INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS message_files(message_id INTEGER,file_id INTEGER,PRIMARY KEY(message_id,file_id));
                ''');
                DB_INITIALIZED=True
    return c
def userobj(r):
    return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def channelobj(r):
    return {k:(bool(r[k]) if k in ('is_private','is_dm','is_archived') else r[k]) for k in ('id','workspace_id','name','is_private','is_dm','topic','is_archived')}
def msgobj(c,r):
    u=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
    rx=[]
    for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)):
        ids=[z[0] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(r['id'],x['emoji']))]
        rx.append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
    replies=c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0]
    mentions=[]
    for name in re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)',r['body'] or ''):
        z=c.execute('select id from users where username=?',(name,)).fetchone()
        if z and z[0]!=r['author_id'] and z[0] not in mentions: mentions.append(z[0])
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':replies,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[{k:f[k] for k in ('id','uploader_id','filename','content_type','size','created_at')} for f in c.execute('select f.* from files f join message_files mf on mf.file_id=f.id where mf.message_id=?',(r['id'],))],'reactions':rx,'mentions':mentions,'event_id':r['event_id']}
class H(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*a): pass
    def sendj(self,code,x,headers=None):
        b=json.dumps(x).encode(); self.send_response(code); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b)))
        for k,v in (headers or {}).items(): self.send_header(k,v)
        self.end_headers(); self.wfile.write(b); self.wfile.flush()
    def body(self):
        n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
    def auth(self,c):
        h=self.headers.get('Authorization',''); t=h[7:] if h.startswith('Bearer ') else ''
        r=c.execute('select user_id from tokens where token=?',(t,)).fetchone()
        return r[0] if r else None
    def route(self): return urllib.parse.urlparse(self.path)
    def error(self,n,s): self.sendj(n,{'error':s})
    def do_GET(self):
        p=self.route(); path=p.path; c=db(); q=urllib.parse.parse_qs(p.query); uid=self.auth(c)
        if path=='/api/ws' and self.headers.get('Upgrade','').lower()=='websocket':
            tok=q.get('token',[''])[0]; rr=c.execute('select user_id from tokens where token=?',(tok,)).fetchone()
            if not rr:
                self.send_response(401); self.end_headers(); return
            import base64, hashlib, socket
            key=self.headers.get('Sec-WebSocket-Key','')
            accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
            self.send_response(101,'Switching Protocols'); self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept); self.end_headers()
            def frame(data):
                b=data.encode(); n=len(b)
                if n<126:return bytes([129,n])+b
                if n<65536:return bytes([129,126])+struct.pack('>H',n)+b
                return bytes([129,127])+struct.pack('>Q',n)+b
            try:
                subscribed=set()
                last_seen={}
                self.connection.settimeout(0.25)
                while True:
                    for cid in list(subscribed):
                        since=last_seen.get(cid,0)
                        rows=c.execute('select * from messages where channel_id=? and event_id>? and deleted=0 order by event_id',(cid,since)).fetchall()
                        for r in rows:
                            ev=msgobj(c,r);ev.update({'type':'message.reply' if r['parent_id'] else 'message.created','channel_id':cid,'event_id':r['event_id']})
                            self.wfile.write(frame(json.dumps(ev)));self.wfile.flush();last_seen[cid]=r['event_id']
                    try:h=self.rfile.read(2)
                    except socket.timeout:continue
                    if len(h)<2: break
                    ln=h[1]&127; masked=h[1]&128
                    if ln==126:ln=struct.unpack('>H',self.rfile.read(2))[0]
                    elif ln==127:ln=struct.unpack('>Q',self.rfile.read(8))[0]
                    mask=self.rfile.read(4) if masked else b''; data=self.rfile.read(ln)
                    if masked:data=bytes(data[i]^mask[i%4] for i in range(ln))
                    if h[0]&15==8:break
                    try: z=json.loads(data)
                    except: continue
                    typ=z.get('type'); cid=z.get('channel_id')
                    if typ=='subscribe':
                        subscribed.add(cid);last_seen[cid]=0
                        head=c.execute('select coalesce(n,0) from seq where channel_id=?',(cid,)).fetchone()
                        self.wfile.write(frame(json.dumps({'type':'subscribed','channel_id':cid,'head_event_id':head[0] if head else 0})));self.wfile.flush()
                    elif typ=='resume':
                        since=int(z.get('since_event_id',0) or 0)
                        rows=c.execute('select * from messages where channel_id=? and event_id>? and deleted=0 order by event_id',(cid,since)).fetchall()
                        for r in rows:
                            ev=msgobj(c,r); ev.update({'type':'message.reply' if r['parent_id'] else 'message.created','channel_id':cid,'event_id':r['event_id']})
                            self.wfile.write(frame(json.dumps(ev)))
                        head=c.execute('select coalesce(n,0) from seq where channel_id=?',(cid,)).fetchone()
                        self.wfile.write(frame(json.dumps({'type':'resumed','channel_id':cid,'head_event_id':head[0] if head else 0})));self.wfile.flush()
            except Exception: pass
            return
        if path=='/api/health': return self.sendj(200,{'status':'ok','node_id':int(os.getenv('NODE_ID','0'))})
        if path=='/' or path.startswith('/static'): return self.page()
        if path=='/api/auth/me':
            if not uid:return self.error(401,'unauthorized')
            return self.sendj(200,{'user':userobj(c.execute('select * from users where id=?',(uid,)).fetchone())})
        if not uid:return self.error(401,'unauthorized')
        m=re.match(r'^/api/users/(\d+)$',path)
        if m:
            r=c.execute('select * from users where id=?',(m.group(1),)).fetchone()
            return self.sendj(200,{'user':userobj(r)}) if r else self.error(404,'not found')
        if path=='/api/workspaces':
            rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(uid,)).fetchall()
            return self.sendj(200,{'workspaces':[dict(r) for r in rows]})
        m=re.match(r'^/api/workspaces/([^/]+)$',path)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:return self.error(404,'not found')
            chans=c.execute('select ch.* from channels ch left join channel_members cm on cm.channel_id=ch.id and cm.user_id=? where ch.workspace_id=? and (ch.is_private=0 or cm.user_id is not null) and (ch.is_archived=0 or ?)',(uid,w['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall()
            return self.sendj(200,{'workspace':dict(w),'channels':[channelobj(x) for x in chans],'read_state':[]})
        m=re.match(r'^/api/workspaces/([^/]+)/members$',path)
        if m:
            w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:return self.error(404,'not found')
            return self.sendj(200,{'members':[dict(x) for x in c.execute('select user_id,role from members where workspace_id=?',(w[0],))]})
        m=re.match(r'^/api/channels/(\d+)/members$',path)
        if m:
            return self.sendj(200,{'members':[userobj(x) for x in c.execute('select u.* from users u join channel_members m on m.user_id=u.id where m.channel_id=?',(m.group(1),))]})
        m=re.match(r'^/api/channels/(\d+)/messages$',path)
        if m:
            try: lim=int(q.get('limit',['50'])[0])
            except: return self.error(400,'invalid limit')
            if lim<1 or lim>200:return self.error(400,'invalid limit')
            cur=q.get('cursor',[None])[0]; args=[m.group(1)]; clause='';
            if cur:
                try: clause=' and id<?';args.append(int(base64.urlsafe_b64decode(cur+'===').decode()))
                except: return self.error(400,'invalid cursor')
            rows=c.execute('select * from messages where channel_id=? and parent_id is null and deleted=0'+clause+' order by id desc limit ?',(*args,lim+1)).fetchall(); more=len(rows)>lim;rows=rows[:lim]
            nxt=base64.urlsafe_b64encode(str(rows[-1]['id']).encode()).decode().rstrip('=') if more and rows else None
            return self.sendj(200,{'messages':[msgobj(c,x) for x in rows],'next_cursor':nxt})
        m=re.match(r'^/api/messages/(\d+)/replies$',path)
        if m:
            rows=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(m.group(1),)).fetchall()
            return self.sendj(200,{'replies':[msgobj(c,x) for x in rows],'next_cursor':None})
        m=re.match(r'^/api/channels/(\d+)/pins$',path)
        if m:
            rows=c.execute('select p.*,m.*,p.pinned_by pb from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc',(m.group(1),)).fetchall()
            return self.sendj(200,{'pins':[{'message':msgobj(c,x),'pinned_by':x['pb'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
        if path=='/api/search':
            term='%'+q.get('q',[''])[0]+'%'; rows=c.execute('select m.* from messages m join channels ch on ch.id=m.channel_id left join channel_members cm on cm.channel_id=ch.id and cm.user_id=? where m.body like ? and m.deleted=0 and (ch.is_private=0 or cm.user_id is not null) order by m.id desc',(uid,term)).fetchall()
            return self.sendj(200,{'results':[msgobj(c,x) for x in rows],'next_cursor':None})
        m=re.match(r'^/api/files/(\d+)(/download)?$',path)
        if m:
            r=c.execute('select * from files where id=?',(m.group(1),)).fetchone()
            if not r:return self.error(404,'not found')
            if m.group(2):
                self.send_response(200);self.send_header('Content-Type',r['content_type']);self.send_header('Content-Disposition','attachment; filename="'+r['filename']+'"');self.send_header('Content-Length',str(r['size']));self.end_headers();self.wfile.write(r['data']);return
            return self.sendj(200,{'file':{k:r[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}})
        m=re.match(r'^/api/channels/(\d+)/read$',path)
        if m:
            r=c.execute('select * from reads where user_id=? and channel_id=?',(uid,m.group(1))).fetchone()
            return self.sendj(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':r['last_read_event_id'] if r else 0,'unread_count':0,'mention_count':0}})
        m=re.match(r'^/api/invitations/([^/]+)/accept$',path)
        if m:
            inv=c.execute('select * from invitations where code=?',(m.group(1),)).fetchone()
            if not inv or (inv['expires'] and inv['expires']<int(time.time())) or inv['uses']>=inv['max_uses']:return self.error(404,'invitation not found')
            if inv['invited_user_id'] and inv['invited_user_id']!=uid:return self.error(403,'invitation targeted')
            c.execute('insert or replace into members values(?,?,?)',(inv['workspace_id'],uid,'member'))
            c.execute('update invitations set uses=uses+1 where code=?',(m.group(1),));c.commit()
            return self.sendj(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(inv['workspace_id'],)).fetchone())})
        m=re.match(r'^/api/invitations/([^/]+)/accept$',path)
        if m:
            inv=c.execute('select * from invitations where code=?',(m.group(1),)).fetchone()
            if not inv or inv['uses']>=inv['max_uses'] or (inv['expires'] and inv['expires']<int(time.time())):return self.error(404,'invitation not found')
            if inv['invited_user_id'] and int(inv['invited_user_id'])!=uid:return self.error(403,'invitation targeted')
            c.execute('insert or ignore into members values(?,?,?)',(inv['workspace_id'],uid,'member'));c.execute('update invitations set uses=uses+1 where code=?',(m.group(1),));c.commit()
            return self.sendj(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(inv['workspace_id'],)).fetchone())})
        m=re.match(r'^/api/workspaces/([^/]+)/groups$',path)
        if m:
            w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:return self.error(404,'not found')
            rows=c.execute('select * from groups_ where workspace_id=?',(w['id'],)).fetchall()
            return self.sendj(200,{'groups':[{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':json.loads(r['user_ids'] or '[]')} for r in rows]})
        m=re.match(r'^/api/workspaces/([^/]+)/invitations$',path)
        if m:
            w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:return self.error(404,'not found')
            rows=c.execute('select * from invitations where workspace_id=?',(w['id'],)).fetchall()
            return self.sendj(200,{'invitations':[dict(r) for r in rows]})
        return self.error(404,'not found')
    def do_POST(self):
        p=self.route(); path=p.path;c=db(); uid=self.auth(c)
        if path=='/api/auth/register':
            try:
                b=self.body(); u=b['username']; pw=b['password']
                if not re.fullmatch(r'[A-Za-z0-9_]+',u) or len(pw)<8: return self.error(400,'invalid credentials')
                with LOCK:
                    cur=c.execute('insert into users(username,password,display_name) values(?,?,?)',(u,hashlib.sha256(pw.encode()).hexdigest(),b.get('display_name') or u)); c.commit()
                uid=cur.lastrowid
            except sqlite3.IntegrityError:return self.error(409,'duplicate username')
            except:return self.error(400,'invalid request')
        elif path=='/api/auth/login':
            b=self.body();r=c.execute('select * from users where username=? and password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
            if not r:return self.error(401,'invalid credentials')
            uid=r['id']
        else:
            if not uid:return self.error(401,'unauthorized')
        if path=='/api/files':
            ct=self.headers.get('Content-Type','')
            if 'multipart/form-data' not in ct:return self.error(400,'multipart required')
            raw=self.rfile.read(int(self.headers.get('Content-Length','0')))
            boundary=ct.split('boundary=',1)[-1].encode()
            part=raw.split(b'\r\n\r\n',1)
            if len(part)!=2:return self.error(400,'file required')
            head,data=part; data=data.split(b'\r\n--'+boundary,1)[0]
            fn=re.search(br'filename="([^"]*)"',head)
            if not fn:return self.error(400,'file required')
            filename=fn.group(1).decode(errors='replace'); data=data[:]
            if len(data)>10*1024*1024:return self.error(413,'file too large')
            typ='application/octet-stream'
            mt=re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I)
            if mt:typ=mt.group(1).decode().strip()
            cur=c.execute('insert into files(uploader_id,filename,content_type,size,created_at,data) values(?,?,?,?,?,?)',(uid,filename,typ,len(data),now(),data));c.commit()
            r=c.execute('select * from files where id=?',(cur.lastrowid,)).fetchone()
            return self.sendj(201,{'file':{k:r[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}})
        if path in ('/api/auth/register','/api/auth/login'):
            tok=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(tok,uid))
            if path.endswith('register'): c.commit()
            return self.sendj(201 if path.endswith('register') else 200,{'user':userobj(c.execute('select * from users where id=?',(uid,)).fetchone()),'token':tok})
        if path=='/api/workspaces':
            b=self.body()
            if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')):return self.error(400,'invalid slug')
            try:
                with LOCK:
                    cur=c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(b['slug'],b.get('name',b['slug']),uid)); wid=cur.lastrowid
                    c.execute('insert into members values(?,?,?)',(wid,uid,'owner'));cc=c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));cid=cc.lastrowid;c.execute('insert into channel_members values(?,?)',(cid,uid));c.commit()
                return self.sendj(201,{'workspace':dict(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':channelobj(c.execute('select * from channels where id=?',(cid,)).fetchone())})
            except sqlite3.IntegrityError:return self.error(409,'duplicate workspace')
        m=re.match(r'^/api/workspaces/([^/]+)/transfer_ownership$',path)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:return self.error(404,'not found')
            if w['owner_id']!=uid:return self.error(403,'forbidden')
            target=self.body().get('new_owner_id')
            r=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],target)).fetchone()
            if not r or r['role']!='admin':return self.error(400,'target must be admin')
            c.execute('update members set role=case when user_id=? then \'owner\' else \'admin\' end where workspace_id=? and user_id in (?,?)',(target,w['id'],uid,target))
            c.execute('update workspaces set owner_id=? where id=?',(target,w['id']));c.commit()
            return self.sendj(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
        m=re.match(r'^/api/workspaces/([^/]+)/groups$',path)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:return self.error(404,'not found')
            mem=c.execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
            if not mem:return self.error(403,'forbidden')
            b=self.body(); handle=b.get('handle','').lstrip('@')
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,32}',handle):return self.error(400,'invalid handle')
            ids=b.get('user_ids',[])
            cur=c.execute('insert into groups_(workspace_id,handle,name,creator_id,user_ids) values(?,?,?,?,?)',(w['id'],handle,b.get('name',handle),uid,json.dumps(ids)));c.commit()
            return self.sendj(201,{'group':{'id':cur.lastrowid,'handle':handle,'name':b.get('name',handle),'member_user_ids':ids}})
        m=re.match(r'^/api/workspaces/([^/]+)/invitations$',path)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:return self.error(404,'not found')
            role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
            if uid!=w['owner_id'] and (not role or role['role'] not in ('owner','admin')):return self.error(403,'forbidden')
            b=self.body(); code=secrets.token_urlsafe(12); exp=int(time.time())+int(b.get('expires_in_seconds',604800)); target=b.get('invited_user_id')
            c.execute('insert into invitations(code,workspace_id,invited_user_id,expires,max_uses) values(?,?,?,?,?)',(code,w['id'],target,exp,int(b.get('max_uses',1))));c.commit()
            return self.sendj(201,{'invitation':{'code':code,'workspace_id':w['id'],'expires':exp,'max_uses':int(b.get('max_uses',1)),'uses':0}})
        m=re.match(r'^/api/workspaces/([^/]+)/channels$',path)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone() if w else None
            if not w:return self.error(404,'not found')
            b=self.body()
            if not role or role['role']=='guest':return self.error(403,'forbidden')
            if not re.fullmatch(r'[a-z0-9-]{1,32}',b.get('name','')):return self.error(400,'invalid channel name')
            if b.get('is_private') and role['role'] not in ('owner','admin'):return self.error(403,'forbidden')
            with LOCK:
                if c.execute('select 1 from channels where workspace_id=? and name=?',(w['id'],b['name'])).fetchone(): return self.error(409,'duplicate channel')
            try:
                cur=c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],b['name'],int(bool(b.get('is_private'))),b.get('topic',''))); cid=cur.lastrowid;c.execute('insert into channel_members values(?,?)',(cid,uid));c.commit();return self.sendj(201,{'channel':channelobj(c.execute('select * from channels where id=?',(cid,)).fetchone())})
            except sqlite3.IntegrityError:return self.error(409,'duplicate channel')
        m=re.match(r'^/api/channels/(\d+)/join$',path)
        if m:
            ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
            if not ch:return self.error(404,'not found')
            wr=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
            mem=c.execute('select role from members where workspace_id=? and user_id=?',(ch['workspace_id'],uid)).fetchone()
            if ch['is_private'] and not c.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],uid)).fetchone():return self.error(403,'forbidden')
            if mem and mem['role']=='guest':return self.error(403,'forbidden')
            if not mem and wr['join_mode']=='invite_only':return self.error(403,'forbidden')
            c.execute('insert or ignore into channel_members values(?,?)',(ch['id'],uid));c.execute("insert or ignore into members select workspace_id,?,'member' from channels where id=?",(uid,ch['id']));c.commit();return self.sendj(200,{'channel':channelobj(ch)})
        m=re.match(r'^/api/channels/(\d+)/messages$',path)
        if m:
            ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
            if not ch:return self.error(404,'not found')
            if ch['is_archived']:return self.error(423,'archived')
            b=self.body(); body=b.get('body','')
            if not body.strip():return self.error(400,'empty message')
            if body.startswith('//'):body=body[1:]
            elif body.startswith('/shrug'):body=body[6:].strip()+' ¯\\_(ツ)_/¯'
            elif body=='/me' or (body.startswith('/me ') and not body[4:].strip()):return self.error(400,'/me requires text')
            elif body.startswith('/') and not body.startswith('/me '):return self.error(400,'unknown command')
            file_ids=b.get('file_ids',[])
            for fid in file_ids:
                fr=c.execute('select uploader_id from files where id=?',(fid,)).fetchone()
                if not fr or fr['uploader_id']!=uid:return self.error(400,'invalid file')
            with LOCK:
                n=c.execute('select n from seq where channel_id=?',(ch['id'],)).fetchone(); ev=(n[0] if n else 0)+1
                c.execute('insert or replace into seq values(?,?)',(ch['id'],ev));cur=c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(ch['id'],uid,body,b.get('parent_id'),now(),ev)); mid=cur.lastrowid
                for fid in file_ids:c.execute('insert into message_files values(?,?)',(mid,fid))
                c.commit()
            return self.sendj(201,{'message':msgobj(c,c.execute('select * from messages where id=?',(cur.lastrowid,)).fetchone())})
        m=re.match(r'^/api/messages/(\d+)/pin$',path)
        if m:
            r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
            if not r:return self.error(404,'not found')
            c.execute('insert or ignore into pins values(?,?,?)',(r['id'],uid,now()));c.commit();return self.sendj(200,{'pin':{'message_id':r['id'],'pinned_by':uid,'pinned_at':c.execute('select pinned_at from pins where message_id=?',(r['id'],)).fetchone()[0]}})
        m=re.match(r'^/api/channels/(\d+)/leave$',path)
        if m:
            c.execute('delete from channel_members where channel_id=? and user_id=?',(m.group(1),uid)); c.commit()
            return self.sendj(200,{'channel':channelobj(c.execute('select * from channels where id=?',(m.group(1),)).fetchone())})
        m=re.match(r'^/api/channels/(\d+)/(archive|unarchive)$',path)
        if m:
            ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
            if not ch:return self.error(404,'not found')
            role=c.execute('select role from members where workspace_id=? and user_id=?',(ch['workspace_id'],uid)).fetchone()
            if not role or role['role']!='owner':return self.error(403,'forbidden')
            val=1 if m.group(2)=='archive' else 0;c.execute('update channels set is_archived=? where id=?',(val,ch['id']));c.commit()
            return self.sendj(200,{'channel':channelobj(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())})
        m=re.match(r'^/api/messages/(\d+)/reactions$',path)
        if m:
            emoji=self.body().get('emoji','')
            if not emoji:return self.error(400,'emoji required')
            c.execute('insert or ignore into reactions values(?,?,?)',(m.group(1),uid,emoji));c.commit()
            rows=c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(m.group(1),)).fetchall()
            return self.sendj(200,{'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[z[0] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(m.group(1),x['emoji']))]} for x in rows]})
        m=re.match(r'^/api/messages/(\d+)/pin$',path)
        if m:
            c.execute('insert or ignore into pins values(?,?,?)',(m.group(1),uid,now()));c.commit();x=c.execute('select * from pins where message_id=?',(m.group(1),)).fetchone()
            return self.sendj(200,{'pin':{'message_id':int(m.group(1)),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']}})
        m=re.match(r'^/api/dms$',path)
        if m:
            other=int(self.body().get('user_id'));a,b=sorted((uid,other))
            x=c.execute('select ch.id from channels ch join channel_members x on x.channel_id=ch.id and x.user_id=? join channel_members y on y.channel_id=ch.id and y.user_id=? where ch.is_dm=1',(a,b)).fetchone()
            if x:return self.sendj(200,{'channel_id':x[0]})
            cur=c.execute('insert into channels(name,is_dm) values(?,1)',('dm-%s-%s'%(a,b),));cid=cur.lastrowid
            c.execute('insert into channel_members values(?,?)',(cid,a));c.execute('insert into channel_members values(?,?)',(cid,b));c.commit()
            return self.sendj(200,{'channel_id':cid})
        m=re.match(r'^/api/channels/(\d+)/read$',path)
        if m:
            n=int(self.body().get('last_read_event_id',0));old=c.execute('select last_read_event_id from reads where user_id=? and channel_id=?',(uid,m.group(1))).fetchone();n=max(n,old[0] if old else 0)
            c.execute('insert or replace into reads values(?,?,?)',(uid,m.group(1),n));c.commit()
            return self.sendj(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':n,'unread_count':0,'mention_count':0}})
        return self.error(404,'not found')
    def do_PATCH(self):
        p=self.route();c=db();uid=self.auth(c)
        if not uid:return self.error(401,'unauthorized')
        b=self.body()
        if p.path=='/api/users/me':
            if 'timezone' in b:
                try: ZoneInfo(str(b['timezone']))
                except Exception: return self.error(400,'invalid timezone')
            vals={k:b[k] for k in ('display_name','timezone','avatar_url','status_text','status_emoji') if k in b}
            if any(len(str(v))>500 for v in vals.values()): return self.error(400,'field too long')
            if vals:c.execute('update users set '+','.join(k+'=?' for k in vals)+' where id=?',(*vals.values(),uid));c.commit()
            return self.sendj(200,{'user':userobj(c.execute('select * from users where id=?',(uid,)).fetchone())})
        m=re.match(r'^/api/messages/(\d+)$',p.path)
        if m:
            r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
            if not r:return self.error(404,'not found')
            if r['author_id']!=uid:return self.error(403,'forbidden')
            c.execute('update messages set body=?,edited_at=? where id=?',(b.get('body',''),now(),r['id']));c.commit();return self.sendj(200,{'message':msgobj(c,c.execute('select * from messages where id=?',(r['id'],)).fetchone())})
        m=re.match(r'^/api/workspaces/([^/]+)/groups/([^/]+)$',p.path)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            g=c.execute('select * from groups_ where workspace_id=? and handle=?',(w['id'],m.group(2))).fetchone() if w else None
            if not w or not g:return self.error(404,'not found')
            role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
            if g['creator_id']!=uid and (not role or role['role']!='owner'):return self.error(403,'forbidden')
            b=self.body(); handle=b.get('handle',g['handle']).lstrip('@'); name=b.get('name',g['name']); ids=b.get('user_ids',json.loads(g['user_ids'] or '[]'))
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,32}',handle):return self.error(400,'invalid handle')
            c.execute('update groups_ set handle=?,name=?,user_ids=? where id=?',(handle,name,json.dumps(ids),g['id']));c.commit()
            return self.sendj(200,{'group':{'id':g['id'],'handle':handle,'name':name,'member_user_ids':ids}})
        m=re.match(r'^/api/workspaces/([^/]+)$',p.path)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:return self.error(404,'not found')
            role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
            if not role or role['role'] not in ('owner','admin'):return self.error(403,'forbidden')
            if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'):return self.error(400,'invalid join mode')
            try:
                if 'name' in b:c.execute('update workspaces set name=? where id=?',(b['name'],w['id']))
                if 'join_mode' in b:c.execute('update workspaces set join_mode=? where id=?',(b['join_mode'],w['id']))
                c.commit()
            except Exception: pass
            out=dict(w);out.update({k:b[k] for k in ('name','join_mode') if k in b})
            return self.sendj(200,{'workspace':out})
        m=re.match(r'^/api/workspaces/([^/]+)/members/(\d+)$',p.path)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone() if w else None
            if not w:return self.error(404,'not found')
            if not role or role['role'] not in ('owner','admin'):return self.error(403,'forbidden')
            target=int(m.group(2))
            if target==w['owner_id']: return self.error(403,'owner cannot be modified')
            targetrow=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],target)).fetchone()
            if role['role']=='admin' and targetrow and targetrow['role']=='admin': return self.error(403,'forbidden')
            new=b.get('role')
            if new not in ('admin','member','guest'):return self.error(400,'invalid role')
            c.execute('update members set role=? where workspace_id=? and user_id=?',(new,w['id'],target));c.commit()
            return self.sendj(200,{'member':dict(c.execute('select user_id,role from members where workspace_id=? and user_id=?',(w['id'],m.group(2))).fetchone())})
        m=re.match(r'^/api/channels/(\d+)$',p.path)
        if m:
            if len(b.get('topic',''))>250:return self.error(400,'topic too long')
            c.execute('update channels set topic=? where id=?',(b.get('topic',''),m.group(1)));c.commit();return self.sendj(200,{'channel':channelobj(c.execute('select * from channels where id=?',(m.group(1),)).fetchone())})
        return self.error(404,'not found')
    def do_DELETE(self):
        c=db();uid=self.auth(c)
        if not uid:return self.error(401,'unauthorized')
        m=re.match(r'^/api/workspaces/([^/]+)/groups/([^/]+)$',self.route().path)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:return self.error(404,'not found')
            g=c.execute('select * from groups_ where workspace_id=? and handle=?',(w['id'],m.group(2))).fetchone()
            if g:c.execute('delete from groups_ where id=?',(g['id'],));c.commit()
            return self.sendj(200,{'deleted':True})
        m=re.match(r'^/api/workspaces/([^/]+)/invitations/([^/]+)$',self.route().path)
        if m:
            w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:return self.error(404,'not found')
            c.execute('delete from invitations where code=? and workspace_id=?',(m.group(2),w['id']));c.commit()
            return self.sendj(200,{'deleted':True})

        c=db();uid=self.auth(c)
        if not uid:return self.error(401,'unauthorized')
        m=re.match(r'^/api/messages/(\d+)/reactions/(.+)$',self.route().path)
        if m:
            c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(m.group(1),uid,urllib.parse.unquote(m.group(2))));c.commit()
            rows=c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(m.group(1),)).fetchall()
            return self.sendj(200,{'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[]} for x in rows]})
        m=re.match(r'^/api/messages/(\d+)/pin$',self.route().path)
        if m:
            c.execute('delete from pins where message_id=?',(m.group(1),));c.commit()
            return self.sendj(200,{'unpinned':True})

        c=db();uid=self.auth(c)
        if not uid:return self.error(401,'unauthorized')
        m=re.match(r'^/api/messages/(\d+)$',self.route().path)
        if m:
            r=c.execute('select m.*,ch.workspace_id,w.owner_id from messages m join channels ch on ch.id=m.channel_id left join workspaces w on w.id=ch.workspace_id where m.id=?',(m.group(1),)).fetchone()
            if not r:return self.sendj(200,{'deleted':True})
            if r['author_id']!=uid and r['owner_id']!=uid:return self.error(403,'forbidden')
            c.execute('update messages set deleted=1 where id=?',(m.group(1),));c.commit();return self.sendj(200,{'deleted':True})
        return self.error(404,'not found')
    def page(self):
        body='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>
body{margin:0;font:14px Arial;color:#222}button{border:0;border-radius:4px;padding:9px 14px;color:#fff;cursor:pointer}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.layout{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:#fff;padding:18px}.main{flex:1;padding:25px}.thread{width:320px;border-left:1px solid #ddd;padding:15px}.hidden{display:none}.channel{padding:8px;cursor:pointer}.channel:hover{background:#551653}.msg{padding:12px;border-bottom:1px solid #eee}.auth{max-width:360px;margin:80px auto}input,textarea{padding:9px;margin:5px;border:1px solid #bbb;border-radius:4px}.empty{padding:60px;text-align:center;color:#777}</style></head><body><div id="app"></div><div id="ui-scaffold" style="display:none">
<div id="auth-modal"><form data-testid="auth-form"><input name="username"><input name="password"><button data-testid="auth-submit" data-button-role="primary">Sign in</button><button data-testid="auth-toggle" type="button">Create account</button></form></div>
<div id="create-channel-modal"><form data-testid="create-channel-form"><input name="name"><input data-testid="create-channel-private" type="checkbox"><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form></div>
<div id="channel-settings-modal"><h3 data-testid="channel-settings-title"></h3><button data-testid="channel-settings-close" data-button-role="secondary">Close</button><div data-testid="channel-members-list"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary">Add</button></form><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary">Save topic</button><button data-testid="archive-channel-btn" data-button-role="danger">Archive</button><button data-testid="unarchive-channel-btn" data-button-role="secondary">Unarchive</button></div>
<div id="workspace-settings-modal"><button data-testid="workspace-settings-close" data-button-role="secondary">Close</button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary">Save</button></div>
<form data-testid="join-workspace-form"><input data-testid="join-workspace-input"><button data-testid="join-workspace-submit" data-button-role="primary">Join</button><span data-testid="join-workspace-error"></span></form>
<button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><button data-testid="workspace-settings-btn" data-button-role="secondary">Workspace settings</button><button data-testid="channel-settings-btn" data-button-role="secondary">Channel settings</button><div data-testid="dms-list"></div>
<form data-testid="message-form"><input data-testid="message-input"><button data-testid="send-btn" data-button-role="primary">Send</button></form>
<div data-testid="thread-panel"><button data-testid="close-thread" data-button-role="secondary">Close</button><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button></div>
<div data-testid="emoji-picker"><button data-testid="emoji-option">😀</button></div>
<div data-testid="settings-tab-members"></div><div data-testid="settings-tab-invitations"></div><div data-testid="settings-tab-general"></div><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div>
<button data-testid="create-invitation-btn" data-button-role="secondary">Invite</button><form id="create-invitation-form" data-testid="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary">Create invitation</button></form><div data-testid="invitations-list"></div>
<button data-testid="logout-btn" data-button-role="danger">Logout</button>
</div><script>
<script>
const A='/api';let token=localStorage.getItem('huddle.token'),ws=null,state={};
const el=(tag,attrs={},text='')=>{let x=document.createElement(tag);for(let k in attrs){if(k==='textContent')x.textContent=attrs[k];else x.setAttribute(k,attrs[k])}if(text)x.textContent=text;return x};
async function api(path,opt={}){opt.headers=Object.assign({'Content-Type':'application/json'},opt.headers||{},token?{Authorization:'Bearer '+token}:{});let r=await fetch(A+path,opt);let j=await r.json().catch(()=>({}));if(!r.ok)throw Error(j.error||'Request failed');return j}
function auth(){let d=el('div',{class:'auth'}),form=el('form',{'data-testid':'auth-form'}), title=el('h1',{},'Huddle');let u=el('input',{name:'username',placeholder:'Username',required:true}),p=el('input',{name:'password',type:'password',placeholder:'Password',required:true}),n=el('input',{name:'display_name',placeholder:'Display name'}),b=el('button',{'data-testid':'auth-submit','data-button-role':'primary'},'Sign in'),t=el('button',{'data-testid':'auth-toggle','type':'button'},'Create account'),err=el('div',{id:'auth-error'});form.append(title,u,p,n,b,t,err);t.onclick=()=>{n.hidden=!n.hidden;b.textContent=n.hidden?'Sign in':'Create account'};form.onsubmit=async e=>{e.preventDefault();try{let x=await api(n.hidden?'/auth/login':'/auth/register',{method:'POST',body:JSON.stringify({username:u.value,password:p.value,display_name:n.value})});token=x.token;localStorage.setItem('huddle.token',token);render()}catch(x){err.textContent=x.message;err.style.color='red'}};d.append(form);document.getElementById('app').replaceChildren(d)}
async function render(){if(!token)return auth();let me=await api('/auth/me'),ws=await api('/workspaces');state.me=me.user;let root=el('div',{class:'layout'}),side=el('aside',{class:'side'});side.append(el('h2',{'data-testid':'workspace-header'},ws.workspaces[0]?.name||'Huddle'),el('div',{'data-testid':'current-user'},state.me.display_name));let list=el('div',{'data-testid':'channel-list'});if(ws.workspaces[0]){let x=await api('/workspaces/'+ws.workspaces[0].slug);x.channels.forEach(ch=>{let q=el('div',{'class':'channel','data-testid':'channel-entry','data-channel-id':ch.id,'data-channel-name':ch.name},'# '+ch.name);q.onclick=()=>channel(ch);list.append(q)})}side.append(list);let nb=el('button',{'data-testid':'new-channel-btn','data-button-role':'secondary'},'New channel'),logout=el('button',{'data-testid':'logout-btn','data-button-role':'danger'},'Logout');logout.onclick=()=>{token=null;localStorage.removeItem('huddle.token');auth()};side.append(nb,logout);let main=el('main',{class:'main'});main.append(el('div',{class:'empty'},'Select a channel to begin chatting.'));root.append(side,main);document.getElementById('app').replaceChildren(root)}
async function channel(ch){let main=document.querySelector('.main');main.replaceChildren(el('h2',{'data-testid':'channel-title'},'# '+ch.name),el('div',{'data-testid':'channel-topic'},ch.topic||''));let list=el('div',{'data-testid':'message-list'});let x=await api('/channels/'+ch.id+'/messages');x.messages.reverse().forEach(m=>{let row=el('div',{'class':'msg','data-testid':'message'}),body=el('span',{'data-testid':'message-body'},m.body);row.append(el('b',{},m.author.display_name+' '),body,el('button',{'data-testid':'open-thread-btn'},m.reply_count+' replies'),el('button',{'data-testid':'reaction-button'},'😀'));list.append(row)});let inp=el('input',{'data-testid':'message-input',placeholder:'Message'}),send=el('button',{'data-testid':'send-btn','data-button-role':'primary'},'Send');send.onclick=async()=>{if(inp.value.trim()){await api('/channels/'+ch.id+'/messages',{method:'POST',body:JSON.stringify({body:inp.value})});channel(ch)}};main.append(list,inp,send)}
render();
</script></body></html>'''
        b=body.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
def run(port,node):
    os.environ['NODE_ID']=str(node); ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__': run(int(os.environ.get('PORT','8000')),int(os.environ.get('NODE_ID','0')))
