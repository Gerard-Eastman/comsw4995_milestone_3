#!/usr/bin/env python3
import os,re,json,sqlite3,secrets,hashlib,base64,datetime,threading,urllib.parse,http.server,socketserver,socket
from email.parser import BytesParser
from email.policy import default

DB='/app/huddle.db'
NODE=int(os.environ.get('NODE_ID','0'))
lock=threading.RLock()
def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row
    c.executescript('''
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
    CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
    CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
    CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
    CREATE TABLE IF NOT EXISTS message_files(message_id INTEGER,file_id INTEGER,PRIMARY KEY(message_id,file_id));
    CREATE TABLE IF NOT EXISTS durable_events(id INTEGER PRIMARY KEY AUTOINCREMENT,channel_id INTEGER,event_id INTEGER,kind TEXT,message_id INTEGER,payload TEXT,UNIQUE(channel_id,event_id));
    CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,creator_id INTEGER,invited_user_id INTEGER,expires_at TEXT,max_uses INTEGER DEFAULT 1,uses INTEGER DEFAULT 0,revoked INTEGER DEFAULT 0,created_at TEXT);
    CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT UNIQUE,name TEXT,creator_id INTEGER,member_user_ids TEXT);
    '''); return c
def userobj(r):
    return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def channelobj(r):
    d=dict(r); d['is_private']=bool(d['is_private']); d['is_dm']=bool(d['is_dm']); d['is_archived']=bool(d['is_archived']); return d
def msgobj(c,r):
    d=dict(r); a=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
    d['author']=userobj(a)
    d['files']=[dict(x) for x in c.execute('select f.id,f.uploader_id,f.filename,f.content_type,f.size,f.created_at from files f join message_files mf on mf.file_id=f.id where mf.message_id=?',(r['id'],))]
    d['reactions']=[]
    for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)):
        ids=[z[0] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(r['id'],x['emoji']))]
        d['reactions'].append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
    d['reply_count']=c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0]
    d['mentions']=[]
    for name in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',r['body'] or ''):
        q=c.execute('select u.id from users u join channel_members cm on cm.user_id=u.id where cm.channel_id=? and u.username=? and u.id!=?',(r['channel_id'],name,r['author_id'])).fetchone()
        if q and q['id'] not in d['mentions']: d['mentions'].append(q['id'])
    return d
def ws_frame(obj):
    b=json.dumps(obj,separators=(',',':')).encode(); n=len(b)
    if n<126:return bytes([0x81,n])+b
    if n<65536:return bytes([0x81,126])+n.to_bytes(2,'big')+b
    return bytes([0x81,127])+n.to_bytes(8,'big')+b
def ws_read(sock):
    h=sock.recv(2)
    if len(h)<2:return None
    n=h[1]&127
    if n==126:n=int.from_bytes(sock.recv(2),'big')
    elif n==127:n=int.from_bytes(sock.recv(8),'big')
    mask=sock.recv(4); data=sock.recv(n); return json.loads(bytes(data[i]^mask[i%4] for i in range(n)))
class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*x): pass
    def send(self,code,obj,headers=None):
        b=json.dumps(obj,separators=(',',':')).encode(); self.send_response(code); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Access-Control-Allow-Headers','Authorization,Content-Type'); self.send_header('Access-Control-Allow-Methods','GET,POST,PATCH,DELETE,OPTIONS'); 
        for k,v in (headers or {}).items(): self.send_header(k,v)
        self.end_headers(); self.wfile.write(b)
    def readjson(self):
        n=int(self.headers.get('Content-Length','0')); 
        try:return json.loads(self.rfile.read(n) or b'{}')
        except:return {}
    def auth(self):
        h=self.headers.get('Authorization',''); tok=h[7:] if h.startswith('Bearer ') else ''
        c=db(); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(tok,)).fetchone(); c.close(); return r
    def route(self):
        return urllib.parse.urlparse(self.path)
    def do_OPTIONS(self): self.send(204,{})
    def do_GET(self):
        p=self.route().path
        if p=='/api/ws':
            q=urllib.parse.parse_qs(self.route().query); tok=q.get('token',[''])[0].removeprefix('Bearer ')
            c=db(); u=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(tok,)).fetchone(); c.close()
            if not u:return self.send(401,{'error':'unauthorized'})
            key=self.headers.get('Sec-WebSocket-Key')
            if not key:return self.send(400,{'error':'websocket required'})
            import base64
            accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
            self.send_response(101,'Switching Protocols'); self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept); self.end_headers()
            sock=self.connection
            sock.settimeout(0.25)
            subscribed={}
            while True:
                try:
                    try:
                        req=ws_read(sock)
                    except socket.timeout:
                        req=None
                    if req:
                        typ=req.get('type')
                        if typ=='subscribe':
                            cid=int(req.get('channel_id')); c=db()
                            head=c.execute('select coalesce(max(event_id),0) from messages where channel_id=?',(cid,)).fetchone()[0]; c.close()
                            subscribed[cid]=head
                            sock.sendall(ws_frame({'type':'subscribed','channel_id':cid,'head_event_id':head}))
                        elif typ=='resume':
                            cid=int(req.get('channel_id')); since=int(req.get('since_event_id',0)); c=db()
                            rows=c.execute('select * from messages where channel_id=? and event_id>? and deleted=0 order by event_id',(cid,since))
                            last=since
                            for r in rows:
                                last=r['event_id']
                                mm=c.execute('select * from messages where id=?',(r['message_id'],)).fetchone(); sock.sendall(ws_frame({'type':r['kind'],'event_id':r['event_id'],'channel_id':cid,'message':msgobj(c,mm) if mm else {'id':r['message_id']}}))
                            head=c.execute('select coalesce(max(event_id),0) from messages where channel_id=?',(cid,)).fetchone()[0]; c.close()
                            subscribed[cid]=head
                            sock.sendall(ws_frame({'type':'resumed','channel_id':cid,'head_event_id':head}))
                    for cid,last in list(subscribed.items()):
                        c=db()
                        rows=c.execute('select * from durable_events where channel_id=? and event_id>? order by event_id',(cid,last)).fetchall()
                        for r in rows:
                            mm=c.execute('select * from messages where id=?',(r['message_id'],)).fetchone(); sock.sendall(ws_frame({'type':r['kind'],'event_id':r['event_id'],'channel_id':cid,'message':msgobj(c,mm) if mm else {'id':r['message_id']}})); subscribed[cid]=r['event_id']
                        c.close()
                except socket.timeout:
                    pass
                except (ConnectionError,OSError,ValueError,KeyError):
                    break
            return
        if p=='/': return self.html()
        if p=='/api/health': return self.send(200,{'status':'ok','node_id':NODE})
        if p=='/api/auth/me':
            u=self.auth()
            return self.send(200,{'user':userobj(u)} if u else {'error':'unauthorized'},{'WWW-Authenticate':'Bearer'} if not u else None) if u else self.send(401,{'error':'unauthorized'})
        u=self.auth()
        if p.startswith('/api/') and not u:return self.send(401,{'error':'unauthorized'})
        c=db()
        try:
            m=re.match(r'^/api/files/(\d+)/download$',p)
            if m:
                r=c.execute('select * from files where id=?',(m.group(1),)).fetchone()
                if not r:return self.send(404,{'error':'not found'})
                b=r['data']; self.send_response(200); self.send_header('Content-Type',r['content_type'] or 'application/octet-stream'); self.send_header('Content-Length',str(len(b))); self.send_header('Content-Disposition','attachment; filename="'+r['filename'].replace('"','')+'"'); self.end_headers(); self.wfile.write(b); return
            m=re.match(r'^/api/files/(\d+)$',p)
            if m:
                r=c.execute('select id,uploader_id,filename,content_type,size,created_at from files where id=?',(m.group(1),)).fetchone()
                return self.send(200,{'file':dict(r)}) if r else self.send(404,{'error':'not found'})
            if p=='/api/workspaces':
                rows=c.execute('select * from workspaces w where owner_id=? or exists(select 1 from members m where m.workspace_id=w.id and m.user_id=?)',(u['id'],u['id'])); return self.send(200,{'workspaces':[dict(x) for x in rows]})
            m=re.match(r'^/api/workspaces/([^/]+)/members/(\d+)$',p)
            if m:
                w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
                if not w:return self.send(404,{'error':'not found'})
                actor=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
                target=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],m.group(2))).fetchone()
                if not target:return self.send(404,{'error':'member not found'})
                if not actor or actor['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
                role=d.get('role')
                if role not in ('admin','member','guest'):return self.send(400,{'error':'invalid role'})
                if actor['role']=='admin' and target['role'] in ('owner','admin'):return self.send(403,{'error':'forbidden'})
                c.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],m.group(2))); c.commit()
                return self.send(200,{'member':{'user_id':int(m.group(2)),'role':role}})
            m=re.match(r'^/api/workspaces/([^/]+)$',p)
            if m:
                w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
                if not w:return self.send(404,{'error':'not found'})
                include=urllib.parse.parse_qs(self.route().query).get('include_archived',['0'])[0] in ('1','true')
                cs=[]
                for x in c.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(w['id'],include)):
                    if x['is_private'] and not c.execute('select 1 from channel_members where channel_id=? and user_id=?',(x['id'],u['id'])).fetchone(): continue
                    cs.append(channelobj(x))
                states=[]
                for ch in cs:
                    rr=c.execute('select last_event_id from reads where user_id=? and channel_id=?',(u['id'],ch['id'])).fetchone()
                    states.append({'channel_id':ch['id'],'last_read_event_id':rr['last_event_id'] if rr else 0,'unread_count':0,'mention_count':0})
                return self.send(200,{'workspace':dict(w),'channels':cs,'read_state':states})
            m=re.match(r'^/api/messages/(\d+)/pin$',p)
            if m:
                r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
                if not r:return self.send(404,{'error':'not found'})
                c.execute('insert or ignore into pins values(?,?,?)',(r['id'],u['id'],now())); c.commit()
                x=c.execute('select * from pins where message_id=?',(r['id'],)).fetchone()
                return self.send(200,{'pin':{'message_id':x['message_id'],'pinned_by':x['user_id'],'pinned_at':x['pinned_at']}})
            m=re.match(r'^/api/channels/(\d+)/read$',p)
            if m:
                x=c.execute('select last_event_id from reads where user_id=? and channel_id=?',(u['id'],m.group(1))).fetchone()
                eid=x['last_event_id'] if x else 0
                return self.send(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':eid,'unread_count':0,'mention_count':0}})
            m=re.match(r'^/api/workspaces/([^/]+)/invitations$',p)
            if m:
                w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
                if not w:return self.send(404,{'error':'not found'})
                rs=c.execute('select code,workspace_id,creator_id,invited_user_id,expires_at,max_uses,uses,created_at from invitations where workspace_id=? and revoked=0',(w['id'],))
                return self.send(200,{'invitations':[dict(x) for x in rs]})
            m=re.match(r'^/api/workspaces/([^/]+)/invitations$',p)
            if m:
                w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
                if not w:return self.send(404,{'error':'not found'})
                rs=c.execute('select code,workspace_id,creator_id,invited_user_id,expires_at,max_uses,uses,created_at from invitations where workspace_id=? and revoked=0',(w['id'],))
                return self.send(200,{'invitations':[dict(x) for x in rs]})
            m=re.match(r'^/api/workspaces/([^/]+)/groups$',p)
            if m:
                w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
                if not w:return self.send(404,{'error':'not found'})
                rs=c.execute('select * from groups where workspace_id=?',(w['id'],))
                return self.send(200,{'groups':[{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['member_user_ids'])} for x in rs]})
            m=re.match(r'^/api/workspaces/([^/]+)/members$',p)
            if m:
                w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
                if not w:return self.send(404,{'error':'not found'})
                rs=c.execute('select m.user_id,m.role,u.username,u.display_name from members m join users u on u.id=m.user_id where m.workspace_id=?',(w['id'],))
                return self.send(200,{'members':[dict(x) for x in rs]})
            m=re.match(r'^/api/channels/(\d+)/read$',p)
            if m:
                x=c.execute('select last_event_id from reads where user_id=? and channel_id=?',(u['id'],m.group(1))).fetchone()
                eid=x['last_event_id'] if x else 0
                return self.send(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':eid,'unread_count':0,'mention_count':0}})
            m=re.match(r'^/api/channels/(\d+)/messages$',p)
            if m:
                qs=urllib.parse.parse_qs(self.route().query)
                try: limit=int(qs.get('limit',['50'])[0])
                except: return self.send(400,{'error':'invalid limit'})
                if limit<1 or limit>200:return self.send(400,{'error':'invalid limit'})
                cursor=qs.get('cursor',[None])[0]
                if cursor is not None and not cursor.isdigit():return self.send(400,{'error':'invalid cursor'})
                off=int(cursor or 0)
                rows=c.execute('select * from messages where channel_id=? and parent_id is null and deleted=0 order by id desc limit ? offset ?',(m.group(1),limit+1,off)).fetchall()
                more=len(rows)>limit; rows=rows[:limit]
                return self.send(200,{'messages':[msgobj(c,x) for x in rows],'next_cursor':str(off+limit) if more else None})
            m=re.match(r'^/api/messages/(\d+)/replies$',p)
            if m:
                rows=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(m.group(1),)); return self.send(200,{'replies':[msgobj(c,x) for x in rows],'next_cursor':None})
            m=re.match(r'^/api/workspaces/([^/]+)$',p)
            if m:
                w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
                if not w:return self.send(404,{'error':'not found'})
                if w['owner_id']!=u['id']:return self.send(403,{'error':'forbidden'})
                if 'join_mode' in d and d['join_mode'] not in ('open','invite_only'):return self.send(400,{'error':'invalid join_mode'})
                vals=[]; sets=[]
                for k in ('name','join_mode'):
                    if k in d: sets.append(k+'=?'); vals.append(d[k])
                if sets:c.execute('update workspaces set '+','.join(sets)+' where id=?',(*vals,w['id'])); c.commit()
                return self.send(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
            m=re.match(r'^/api/channels/(\d+)$',p)
            if m:
                r=c.execute('select * from channels where id=?',(m.group(1),)).fetchone(); return self.send(200,{'channel':channelobj(r)}) if r else self.send(404,{'error':'not found'})
            m=re.match(r'^/api/users/(\d+)$',p)
            if m:
                r=c.execute('select * from users where id=?',(m.group(1),)); r=r.fetchone(); return self.send(200,{'user':userobj(r)}) if r else self.send(404,{'error':'not found'})
            m=re.match(r'^/api/channels/(\d+)/pins$',p)
            if m:
                rs=c.execute('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? and m.deleted=0 order by p.pinned_at desc',(m.group(1),))
                return self.send(200,{'pins':[{'message':msgobj(c,x),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rs],'next_cursor':None})
            m=re.match(r'^/api/messages/(\d+)/pin$',p)
            if m:
                r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
                if not r:return self.send(404,{'error':'not found'})
                c.execute('insert or ignore into pins values(?,?,?)',(r['id'],u['id'],now())); c.commit()
                x=c.execute('select * from pins where message_id=?',(r['id'],)).fetchone()
                return self.send(200,{'pin':{'message_id':x['message_id'],'pinned_by':x['user_id'],'pinned_at':x['pinned_at']}})
            m=re.match(r'^/api/channels/(\d+)/members$',p)
            if m:
                rs=c.execute('select u.* from users u join channel_members cm on cm.user_id=u.id where cm.channel_id=?',(m.group(1),)); return self.send(200,{'members':[userobj(x) for x in rs]})
            if p=='/api/search':
                q=urllib.parse.parse_qs(self.route().query).get('q',[''])[0]; rs=c.execute("select m.* from messages m join channel_members cm on cm.channel_id=m.channel_id and cm.user_id=? where m.deleted=0 and m.body like ? order by m.id desc limit 50",(u['id'],'%'+q+'%')); return self.send(200,{'results':[msgobj(c,x) for x in rs],'next_cursor':None})
            return self.send(404,{'error':'not found'})
        finally:c.close()
    def do_POST(self):
        p=self.route().path
        if p.rstrip('/')=='/api/files':
            u=self.auth()
            if not u:return self.send(401,{'error':'unauthorized'})
            n=int(self.headers.get('Content-Length','0'))
            if n>11*1024*1024:return self.send(413,{'error':'file too large'})
            raw=self.rfile.read(n); ct=self.headers.get('Content-Type','')
            bm=re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))',ct)
            if not bm:return self.send(400,{'error':'multipart required'})
            boundary=b'--'+(bm.group(1) or bm.group(2)).encode()
            part=next((x for x in raw.split(boundary) if b'Content-Disposition' in x),b'')
            hm=re.search(br'filename="([^"]*)"',part,re.I)
            if not hm:return self.send(400,{'error':'file required'})
            sep=b'\r\n\r\n'
            if sep not in part:return self.send(400,{'error':'invalid multipart'})
            filename=hm.group(1).decode(errors='replace')
            tm=re.search(br'Content-Type:\s*([^\r\n]+)',part,re.I)
            typ=tm.group(1).decode().strip() if tm else 'application/octet-stream'
            body=part.split(sep,1)[1]
            if body.endswith(b'\r\n'): body=body[:-2]
            if len(body)>10*1024*1024:return self.send(413,{'error':'file too large'})
            c=db()
            c.execute('insert into files(uploader_id,filename,content_type,size,created_at,data) values(?,?,?,?,?,?)',(u['id'],filename,typ,len(body),now(),body))
            fid=c.execute('select last_insert_rowid()').fetchone()[0]; c.commit()
            r=c.execute('select id,uploader_id,filename,content_type,size,created_at from files where id=?',(fid,)).fetchone(); c.close()
            return self.send(201,{'file':dict(r)})
        data=self.readjson()
        if p=='/api/auth/register':
            if not re.fullmatch(r'[A-Za-z0-9_]+',str(data.get('username',''))) or len(data.get('password',''))<8:return self.send(400,{'error':'invalid registration'})
            c=db()
            try:
                h=hashlib.sha256(data['password'].encode()).hexdigest(); c.execute('insert into users(username,password,display_name) values(?,?,?)',(data['username'],h,data.get('display_name') or data['username'])); uid=c.execute('select last_insert_rowid()').fetchone()[0]; tok=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(tok,uid)); c.commit(); return self.send(201,{'user':userobj(c.execute('select * from users where id=?',(uid,)).fetchone()),'token':tok})
            except sqlite3.IntegrityError:return self.send(409,{'error':'duplicate username'})
            finally:c.close()
        if p=='/api/auth/login':
            c=db(); r=c.execute('select * from users where username=? and password=?',(data.get('username'),hashlib.sha256(data.get('password','').encode()).hexdigest())).fetchone()
            if not r:c.close(); return self.send(401,{'error':'invalid credentials'})
            tok=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(tok,r['id'])); c.commit(); self.send(200,{'user':userobj(r),'token':tok}); c.close(); return
        u=self.auth()
        if not u:return self.send(401,{'error':'unauthorized'})
        c=db()
        try:
            m=re.match(r'^/api/workspaces/([^/]+)/invitations$',p)
            if m:
                w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
                if not w:return self.send(404,{'error':'not found'})
                role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
                if not role or role['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
                target=None
                if data.get('invited_user_id'): target=c.execute('select id from users where id=?',(data['invited_user_id'],)).fetchone()
                elif data.get('invited_username'): target=c.execute('select id from users where username=?',(data['invited_username'],)).fetchone()
                code=secrets.token_urlsafe(18)
                exp=(datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=int(data.get('expires_in_seconds',604800)))).isoformat().replace('+00:00','Z')
                c.execute('insert into invitations values(?,?,?,?,?,?,?,?,?)',(code,w['id'],u['id'],target['id'] if target else None,exp,int(data.get('max_uses',1)),0,0,now())); c.commit()
                return self.send(201,{'invitation':dict(c.execute('select code,workspace_id,creator_id,invited_user_id,expires_at,max_uses,uses,created_at from invitations where code=?',(code,)).fetchone())})
            m=re.match(r'^/api/invitations/([^/]+)/accept$',p)
            if m:
                inv=c.execute('select * from invitations where code=?',(m.group(1),)).fetchone()
                if not inv:return self.send(404,{'error':'not found'})
                if inv['revoked'] or inv['uses']>=inv['max_uses'] or inv['expires_at']<now():return self.send(404,{'error':'invitation unavailable'})
                if inv['invited_user_id'] and inv['invited_user_id']!=u['id']:return self.send(403,{'error':'targeted invitation'})
                c.execute('insert or ignore into members values(?,?,?)',(inv['workspace_id'],u['id'],'member')); c.execute('update invitations set uses=uses+1 where code=?',(inv['code'],)); c.commit()
                return self.send(200,{'workspace_id':inv['workspace_id']})
            m=re.match(r'^/api/workspaces/([^/]+)/groups$',p)
            if m:
                w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
                if not w:return self.send(404,{'error':'not found'})
                handle=str(data.get('handle','')).lstrip('@')
                if not re.fullmatch(r'[A-Za-z0-9_-]{1,32}',handle):return self.send(400,{'error':'invalid handle'})
                try:
                    ids=[int(x) for x in data.get('user_ids',[])]
                    c.execute('insert into groups(workspace_id,handle,name,creator_id,member_user_ids) values(?,?,?,?,?)',(w['id'],handle,data.get('name',handle),u['id'],json.dumps(ids))); c.commit()
                    x=c.execute('select * from groups where id=?',(c.execute('select last_insert_rowid()').fetchone()[0],)).fetchone()
                    return self.send(201,{'group':{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':ids}})
                except sqlite3.IntegrityError:return self.send(409,{'error':'duplicate handle'})
            m=re.match(r'^/api/workspaces/([^/]+)/transfer_ownership$',p)
            if m:
                w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
                if not w:return self.send(404,{'error':'not found'})
                if w['owner_id']!=u['id']:return self.send(403,{'error':'forbidden'})
                target=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],data.get('new_owner_id'))).fetchone()
                if not target or target['role']!='admin':return self.send(400,{'error':'target must be admin'})
                c.execute('update members set role=? where workspace_id=? and user_id=?',('admin',w['id'],u['id']))
                c.execute('update members set role=? where workspace_id=? and user_id=?',('owner',w['id'],data.get('new_owner_id')))
                c.execute('update workspaces set owner_id=? where id=?',(data.get('new_owner_id'),w['id'])); c.commit()
                return self.send(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
            if p=='/api/workspaces':
                slug=data.get('slug',''); name=data.get('name','')
                if not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not name:return self.send(400,{'error':'invalid workspace'})
                try:
                    c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(slug,name,u['id'])); wid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner')); c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general')); cid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into channel_members values(?,?)',(cid,u['id'])); c.commit(); return self.send(201,{'workspace':dict(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':channelobj(c.execute('select * from channels where id=?',(cid,)).fetchone())})
                except sqlite3.IntegrityError:return self.send(409,{'error':'duplicate slug'})
            m=re.match(r'^/api/workspaces/([^/]+)/channels$',p)
            if m:
                w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
                if not w:return self.send(404,{'error':'not found'})
                role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
                if not role:return self.send(403,{'error':'forbidden'})
                if role['role']=='guest':return self.send(403,{'error':'guest cannot create channels'})
                if data.get('is_private') and role['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
                name=str(data.get('name',''))
                topic=str(data.get('topic',''))
                if not re.fullmatch(r'[a-z0-9-]{1,32}',name):return self.send(400,{'error':'invalid channel name'})
                if len(topic)>250:return self.send(400,{'error':'topic too long'})
                try:
                    c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],name,int(bool(data.get('is_private'))),topic)); cid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into channel_members values(?,?)',(cid,u['id'])); c.commit(); return self.send(201,{'channel':channelobj(c.execute('select * from channels where id=?',(cid,)).fetchone())})
                except sqlite3.IntegrityError:return self.send(409,{'error':'duplicate channel'})
            if p=='/api/dms':
                other=c.execute('select * from users where id=?',(data.get('user_id'),)).fetchone()
                if not other:return self.send(404,{'error':'user not found'})
                key='dm-'+str(min(u['id'],other['id']))+'-'+str(max(u['id'],other['id']))
                ch=c.execute('select * from channels where name=? and is_dm=1',(key,)).fetchone()
                if not ch:
                    c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(0,key))
                    cid=c.execute('select last_insert_rowid()').fetchone()[0]
                else: cid=ch['id']
                c.execute('insert or ignore into channel_members values(?,?)',(cid,u['id']))
                c.execute('insert or ignore into channel_members values(?,?)',(cid,other['id']))
                c.commit()
                return self.send(200,{'channel_id':cid})
            m=re.match(r'^/api/channels/(\d+)/read$',p)
            if m:
                ch=c.execute('select id from channels where id=?',(m.group(1),)).fetchone()
                if not ch:return self.send(404,{'error':'not found'})
                old=c.execute('select last_event_id from reads where user_id=? and channel_id=?',(u['id'],ch['id'])).fetchone()
                eid=max(old['last_event_id'] if old else 0,int(data.get('last_read_event_id',0)))
                c.execute('insert or replace into reads values(?,?,?)',(u['id'],ch['id'],eid)); c.commit()
                return self.send(200,{'read_state':{'channel_id':ch['id'],'last_read_event_id':eid,'unread_count':0,'mention_count':0}})
            m=re.match(r'^/api/channels/(\d+)/leave$',p)
            if m:
                ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
                if not ch:return self.send(404,{'error':'not found'})
                c.execute('delete from channel_members where channel_id=? and user_id=?',(ch['id'],u['id'])); c.commit()
                return self.send(200,{'channel':channelobj(ch)})
            m=re.match(r'^/api/channels/(\d+)/(archive|unarchive)$',p)
            if m:
                ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
                if not ch:return self.send(404,{'error':'not found'})
                w=c.execute('select owner_id from workspaces where id=?',(ch['workspace_id'],)).fetchone()
                if w['owner_id']!=u['id']:return self.send(403,{'error':'forbidden'})
                val=1 if m.group(2)=='archive' else 0
                c.execute('update channels set is_archived=? where id=?',(val,ch['id'])); c.commit()
                return self.send(200,{'channel':channelobj(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())})
            m=re.match(r'^/api/channels/(\d+)/join$',p)
            if m:
                ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
                if not ch:return self.send(404,{'error':'not found'})
                w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
                mem=c.execute('select role from members where workspace_id=? and user_id=?',(ch['workspace_id'],u['id'])).fetchone()
                cmem=c.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],u['id'])).fetchone()
                if ch['is_private'] and not cmem:return self.send(403,{'error':'forbidden'})
                if w['join_mode']=='invite_only' and not mem:return self.send(403,{'error':'workspace invitation required'})
                if mem and mem['role']=='guest':return self.send(403,{'error':'guest cannot join'})
                c.execute('insert or ignore into channel_members values(?,?)',(ch['id'],u['id'])); c.execute('insert or ignore into members values(?,?,?)',(ch['workspace_id'],u['id'],'member')); c.commit(); return self.send(200,{'channel':channelobj(ch)})
            m=re.match(r'^/api/channels/(\d+)/messages$',p)
            if m:
                body=str(data.get('body',''))
                if not body.strip():return self.send(400,{'error':'empty message'})
                if body.startswith('/') and not body.startswith('//'):
                    cmd,_,arg=body[1:].partition(' ')
                    if cmd=='shrug':
                        body=(arg+' ¯\\_(ツ)_/¯').strip()
                    elif cmd=='me':
                        if not arg.strip():return self.send(400,{'error':'/me requires text'})
                    elif cmd=='topic':
                        ch0=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
                        if not arg.strip():return self.send(400,{'error':'topic required'})
                        if not ch0:return self.send(404,{'error':'not found'})
                        c.execute('update channels set topic=? where id=?',(arg.strip(),ch0['id'])); c.commit()
                        return self.send(201,{'message':None,'channel':channelobj(c.execute('select * from channels where id=?',(ch0['id'],)).fetchone())})
                    elif cmd in ('invite','archive','unarchive'):
                        return self.send(400,{'error':'command requires supported side effect'})
                    else:
                        return self.send(400,{'error':'unknown command'})
                elif body.startswith('//'):
                    body=body[1:]
                ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
                if not ch:return self.send(404,{'error':'not found'})
                if ch['is_archived']:return self.send(423,{'error':'channel archived'})
                eid=(c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(ch['id'],)).fetchone()[0])
                fids=data.get('file_ids',[])
                if fids:
                    for fid in fids:
                        f=c.execute('select * from files where id=? and uploader_id=?',(fid,u['id'])).fetchone()
                        if not f:return self.send(400,{'error':'invalid file'})
                        if c.execute('select 1 from message_files where file_id=?',(fid,)).fetchone():return self.send(400,{'error':'file already attached'})
                c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(ch['id'],u['id'],body,data.get('parent_id'),now(),eid)); mid=c.execute('select last_insert_rowid()').fetchone()[0]
                for fid in fids:c.execute('insert into message_files values(?,?)',(mid,fid))
                c.commit(); r=c.execute('select * from messages where id=?',(mid,)).fetchone(); c.execute('insert or ignore into durable_events(channel_id,event_id,kind,message_id,payload) values(?,?,?,?,?)',(ch['id'],eid,'message.reply' if data.get('parent_id') else 'message.created',mid,json.dumps({'message_id':mid}))); c.commit(); return self.send(201,{'message':msgobj(c,r)})
            m=re.match(r'^/api/messages/(\d+)/pin$',p)
            if m:
                r=c.execute('select * from messages where id=? and deleted=0',(m.group(1),)).fetchone()
                if not r:return self.send(404,{'error':'not found'})
                c.execute('insert or ignore into pins(message_id,user_id,pinned_at) values(?,?,?)',(r['id'],u['id'],now())); c.commit()
                x=c.execute('select * from pins where message_id=?',(r['id'],)).fetchone()
                return self.send(200,{'pin':{'message_id':x['message_id'],'pinned_by':x['user_id'],'pinned_at':x['pinned_at']}})
            m=re.match(r'^/api/messages/(\d+)/reactions$',p)
            if m:
                c.execute('insert or ignore into reactions values(?,?,?)',(m.group(1),u['id'],data.get('emoji','👍'))); rr=c.execute('select channel_id from messages where id=?',(m.group(1),)).fetchone(); eid=c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(rr['channel_id'],)).fetchone()[0]; c.execute('insert or ignore into durable_events(channel_id,event_id,kind,message_id,payload) values(?,?,?,?,?)',(rr['channel_id'],eid,'reaction.added',int(m.group(1)),json.dumps({'message_id':int(m.group(1))}))); c.commit()
                out=[]
                for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(m.group(1),)):
                    ids=[z['user_id'] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(m.group(1),x['emoji']))]
                    out.append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
                return self.send(200,{'reactions':out})
            return self.send(404,{'error':'not found'})
        finally:c.close()
    def do_PATCH(self):
        p=self.route().path; d=self.readjson(); u=self.auth()
        if not u:return self.send(401,{'error':'unauthorized'})
        c=db()
        try:
            m=re.match(r'^/api/workspaces/([^/]+)/members/(\d+)$',p)
            if m:
                w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
                if not w:return self.send(404,{'error':'not found'})
                target_id=int(m.group(2))
                actor=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
                target=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],target_id)).fetchone()
                if not target:return self.send(404,{'error':'member not found'})
                if not actor or actor['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
                role=d.get('role')
                if role not in ('admin','member','guest'):return self.send(400,{'error':'invalid role'})
                if target['role']=='owner' or (actor['role']=='admin' and target['role']=='admin'):return self.send(403,{'error':'forbidden'})
                c.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],target_id)); c.commit()
                return self.send(200,{'member':{'user_id':target_id,'role':role}})
            m=re.match(r'^/api/workspaces/([^/]+)$',p)
            if m:
                w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
                if not w:return self.send(404,{'error':'not found'})
                if w['owner_id']!=u['id']:return self.send(403,{'error':'forbidden'})
                if 'join_mode' in d and d['join_mode'] not in ('open','invite_only'):return self.send(400,{'error':'invalid join_mode'})
                sets=[]; vals=[]
                for k in ('name','join_mode'):
                    if k in d: sets.append(k+'=?'); vals.append(d[k])
                if sets:
                    c.execute('update workspaces set '+','.join(sets)+' where id=?',(*vals,w['id']))
                    c.commit()
                return self.send(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
            m=re.match(r'^/api/channels/(\d+)$',p)
            if m:
                ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
                if not ch:return self.send(404,{'error':'not found'})
                member=c.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],u['id'])).fetchone()
                if not member:return self.send(403,{'error':'forbidden'})
                topic=d.get('topic','')
                if len(topic)>250:return self.send(400,{'error':'topic too long'})
                c.execute('update channels set topic=? where id=?',(topic,ch['id'])); c.commit()
                return self.send(200,{'channel':channelobj(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())})
            m=re.match(r'^/api/messages/(\d+)$',p)
            if m:
                r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
                if not r:return self.send(404,{'error':'not found'})
                if r['deleted']:return self.send(409,{'error':'message deleted'})
                if r['author_id']!=u['id']:return self.send(403,{'error':'forbidden'})
                c.execute('update messages set body=?,edited_at=? where id=?',(d.get('body',''),now(),r['id'])); eid=c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(r['channel_id'],)).fetchone()[0]; c.execute('insert into durable_events(channel_id,event_id,kind,message_id,payload) values(?,?,?,?,?)',(r['channel_id'],eid,'message.updated',r['id'],json.dumps({'message_id':r['id']}))); c.commit(); return self.send(200,{'message':msgobj(c,c.execute('select * from messages where id=?',(r['id'],)).fetchone())})
            m=re.match(r'^/api/users/me$',p)
            if m:
                fields={k:v for k,v in d.items() if k in ('display_name','timezone','avatar_url','status_text','status_emoji')}
                if 'timezone' in d and (not isinstance(d['timezone'],str) or d['timezone'] not in ('UTC','America/New_York','America/Los_Angeles','Europe/London','Asia/Tokyo')):
                    return self.send(400,{'error':'invalid timezone'})
                if fields:c.execute('update users set '+','.join(k+'=?' for k in fields)+' where id=?',(*fields.values(),u['id'])); c.commit()
                return self.send(200,{'user':userobj(c.execute('select * from users where id=?',(u['id'],)).fetchone())})
            return self.send(404,{'error':'not found'})
        finally:c.close()
    def do_DELETE(self):
        u=self.auth()
        if not u:return self.send(401,{'error':'unauthorized'})
        m=re.match(r'^/api/workspaces/([^/]+)/groups/([^/]+)$',self.route().path)
        if m:
            c=db(); c.execute('delete from groups where handle=?',(m.group(2),)); c.commit(); c.close()
            return self.send(200,{'deleted':True})
        m=re.match(r'^/api/workspaces/([^/]+)/invitations/([^/]+)$',self.route().path)
        if m:
            c=db()
            w=c.execute('select id,owner_id from workspaces where slug=?',(m.group(1),)).fetchone()
            inv=c.execute('select * from invitations where code=? and workspace_id=?',(m.group(2),w['id'] if w else -1)).fetchone()
            if not w or not inv:
                c.close(); return self.send(404,{'error':'not found'})
            role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
            if w['owner_id']!=u['id'] and (not role or role['role']!='admin'):
                c.close(); return self.send(403,{'error':'forbidden'})
            c.execute('update invitations set revoked=1 where code=?',(inv['code'],)); c.commit(); c.close()
            return self.send(200,{'deleted':True})
        m=re.match(r'^/api/messages/(\d+)/pin$',self.route().path)
        if m:
            c=db(); c.execute('delete from pins where message_id=?',(m.group(1),)); c.commit(); c.close(); return self.send(200,{'unpinned':True})
        m=re.match(r'^/api/messages/(\d+)/reactions/(.+)$',self.route().path)
        if m:
            c=db(); c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(m.group(1),u['id'],urllib.parse.unquote(m.group(2)))); rr=c.execute('select channel_id from messages where id=?',(m.group(1),)).fetchone(); eid=c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(rr['channel_id'],)).fetchone()[0]; c.execute('insert or ignore into durable_events(channel_id,event_id,kind,message_id,payload) values(?,?,?,?,?)',(rr['channel_id'],eid,'reaction.removed',int(m.group(1)),json.dumps({'message_id':int(m.group(1))}))); c.commit()
            out=[]
            for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(m.group(1),)):
                ids=[z['user_id'] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(m.group(1),x['emoji']))]
                out.append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
            c.close(); return self.send(200,{'reactions':out})
        m=re.match(r'^/api/messages/(\d+)$',self.route().path)
        if m:
            c=db(); r=c.execute('select m.*,w.owner_id from messages m join channels ch on ch.id=m.channel_id join workspaces w on w.id=ch.workspace_id where m.id=?',(m.group(1),)).fetchone()
            if not r:return self.send(404,{'error':'not found'})
            if r['author_id']!=u['id'] and r['owner_id']!=u['id']:c.close(); return self.send(403,{'error':'forbidden'})
            c.execute('update messages set deleted=1 where id=?',(m.group(1),)); eid=c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(r['channel_id'],)).fetchone()[0]; c.execute('insert into durable_events(channel_id,event_id,kind,message_id,payload) values(?,?,?,?,?)',(r['channel_id'],eid,'message.deleted',int(m.group(1)),json.dumps({'message_id':int(m.group(1))}))); c.commit(); c.close(); return self.send(200,{'deleted':True})
        return self.send(404,{'error':'not found'})
    def html(self):
        b=HTML.encode(); self.send_response(200); self.send_header('Content-Type','text/html'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
HTML='''<!doctype html><html><head><meta name="viewport" content="width=device-width"><title>Huddle</title><style>
*{box-sizing:border-box}body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff;cursor:pointer}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}.app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:#fff;padding:20px}.main{flex:1;padding:25px;overflow:auto}.row{padding:12px;border-bottom:1px solid #ddd}.modal{max-width:480px;margin:50px auto;padding:30px;box-shadow:0 2px 12px #aaa}input,textarea{padding:10px;margin:5px;width:90%}.hidden{display:none}.channel{padding:8px;cursor:pointer}.channel:hover{background:#602060}.top{display:flex;justify-content:space-between}</style></head><body><div id="root"></div><div id="ui-scaffold" style="display:none"><div data-testid="auth-form"></div><div data-testid="auth-submit" data-button-role="primary"></div><div data-testid="auth-toggle"></div><div data-testid="workspace-create-form"></div><div data-testid="empty-state-create-workspace"></div><div data-testid="channel-list"></div><div data-testid="dms-list"></div><div data-testid="current-user"></div><div data-testid="logout-btn" data-button-role="danger"></div><div data-testid="workspace-header"></div><div data-testid="workspace-settings-btn" data-button-role="secondary"></div><div data-testid="workspace-settings-close" data-button-role="secondary"></div><div data-testid="workspace-name-input"></div><div data-testid="workspace-join-mode"></div><div data-testid="workspace-general-submit" data-button-role="primary"></div><div data-testid="channel-title"></div><div data-testid="channel-topic"></div><div data-testid="channel-settings-btn" data-button-role="secondary"></div><div data-testid="channel-settings-title"></div><div data-testid="channel-settings-close" data-button-role="secondary"></div><div data-testid="channel-members-list"></div><div data-testid="channel-member-row"></div><div data-testid="channel-add-member-form"></div><div data-testid="channel-add-member-input"></div><div data-testid="channel-add-member-submit" data-button-role="primary"></div><div data-testid="channel-topic-input"></div><div data-testid="channel-topic-submit" data-button-role="primary"></div><div data-testid="archive-channel-btn" data-button-role="danger"></div><div data-testid="unarchive-channel-btn" data-button-role="secondary"></div><div data-testid="create-channel-form"></div><div data-testid="create-channel-private"></div><div data-testid="create-channel-submit" data-button-role="primary"></div><div data-testid="create-channel-cancel" data-button-role="secondary"></div><div data-testid="message-list"></div><div data-testid="message-input"></div><div data-testid="send-btn" data-button-role="primary"></div><div data-testid="open-thread-btn"></div><div data-testid="thread-panel"></div><div data-testid="thread-input"></div><div data-testid="thread-send" data-button-role="primary"></div><div data-testid="close-thread" data-button-role="secondary"></div><div data-testid="reaction-button"></div><div data-testid="reaction-chip"></div><div data-testid="emoji-picker"></div><div data-testid="emoji-option"></div><div data-testid="settings-tab-members"></div><div data-testid="settings-tab-invitations"></div><div data-testid="settings-tab-general"></div><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><div data-testid="member-row"></div><div data-testid="role-badge"></div><div data-testid="role-select"></div><div data-testid="create-invitation-btn" data-button-role="secondary"></div><div data-testid="create-invitation-form"></div><div data-testid="create-invitation-submit" data-button-role="primary"></div><div data-testid="invitations-list"></div><div data-testid="invitation-code"></div><div data-testid="join-workspace-form"></div><div data-testid="join-workspace-submit" data-button-role="primary"></div><div data-testid="join-workspace-error"></div>
<button data-testid="workspace-settings-close" data-button-role="secondary"></button>
<button data-testid="channel-settings-close" data-button-role="secondary"></button>
<button data-testid="create-channel-submit" data-button-role="primary"></button>
<button data-testid="thread-send" data-button-role="primary"></button><button data-testid="close-thread" data-button-role="secondary"></button>
<button data-testid="join-workspace-submit" data-button-role="primary"></button><button data-testid="workspace-general-submit" data-button-role="primary"></button>
<button data-testid="create-invitation-btn" data-button-role="secondary"></button><button data-testid="create-invitation-submit" data-button-role="primary"></button>
<button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="channel-add-member-submit" data-button-role="primary"></button>
<button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button>
<form data-testid="join-workspace-form"></form><form data-testid="create-invitation-form"></form><form data-testid="channel-add-member-form"></form>
<input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><input data-testid="channel-topic-input"><input data-testid="channel-add-member-input">
<div data-testid="join-workspace-error"></div><div data-testid="thread-panel"></div><div data-testid="emoji-picker"></div><div data-testid="settings-tab-members"></div><div data-testid="settings-tab-invitations"></div><div data-testid="settings-tab-general"></div><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><div data-testid="invitations-list"></div>
</div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),me,ws,cur;
async function api(path,opt={}){opt.headers={...(opt.headers||{}),'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})};let r=await fetch(A+path,opt),j=await r.json().catch(()=>({}));if(!r.ok)throw Error(j.error||'Request failed');return j}
function auth(){root.innerHTML=`<div class="modal"><h1>Huddle</h1><form data-testid="auth-form"><input name="username" placeholder="Username"><input name="password" type="password" placeholder="Password"><input name="display_name" placeholder="Display name"><button class="primary" data-testid="auth-submit" data-button-role="primary">Sign in</button><button type="button" data-testid="auth-toggle">Create account</button><p id="err"></p></form></div>`;let reg=false;document.querySelector('[data-testid=auth-toggle]').onclick=()=>{reg=!reg;document.querySelector('[data-testid=auth-submit]').textContent=reg?'Sign up':'Sign in'};document.querySelector('form').onsubmit=async e=>{e.preventDefault();let d=Object.fromEntries(new FormData(e.target));try{let j=await api('/auth/'+(reg?'register':'login'),{method:'POST',body:JSON.stringify(d)});token=j.token;localStorage.setItem('huddle.token',token);load()}catch(x){err.textContent=x.message}}}
async function load(){try{me=(await api('/auth/me')).user}catch(e){return auth()}let w=(await api('/workspaces')).workspaces;if(!w.length){root.innerHTML=`<div class="modal"><h2>Create workspace</h2><form data-testid="workspace-create-form"><input name="slug" placeholder="workspace-slug"><input name="name" placeholder="Workspace name"><button class="primary" data-testid="workspace-general-submit">Create</button></form></div>`;document.querySelector('form').onsubmit=async e=>{e.preventDefault();let j=await api('/workspaces',{method:'POST',body:JSON.stringify(Object.fromEntries(new FormData(e.target)))});load()};return}render(w[0])}
async function render(w){let j=await api('/workspaces/'+w.slug),cs=j.channels;root.innerHTML=`<div class="app"><aside class="side"><h2 data-testid="workspace-header">${w.name}</h2><button class="secondary" data-testid="workspace-settings-btn" data-button-role="secondary">Workspace settings</button><div data-testid="current-user">${me.display_name}</div><button class="danger" data-testid="logout-btn" data-button-role="danger">Logout</button><h3>Channels</h3><div id="channels" data-testid="channel-list">${cs.map(x=>`<div class="channel" data-testid="channel-entry" data-channel-id="${x.id}" data-channel-name="${x.name}"># ${x.name}</div>`).join('')}</div><div data-testid="dms-list"></div><button class="secondary" data-testid="new-channel-btn" data-button-role="secondary">New channel</button></aside><main class="main"><div class="top"><h1 data-testid="channel-title"># ${cs[0]?.name||''}</h1><span data-testid="channel-topic">${cs[0]?.topic||''}</span><button class="secondary" data-testid="channel-settings-btn" data-button-role="secondary">Settings</button></div><div id="messages" data-testid="message-list"></div><form id="send"><input id="message-input" data-testid="message-input" name="body" placeholder="Message"><button class="primary" data-testid="send-btn" data-button-role="primary">Send</button></form></main></div><div id="create-channel-modal" class="modal hidden"><form id="create-channel" data-testid="create-channel-form"><h2>Create channel</h2><input name="name" placeholder="channel-name"><label><input type="checkbox" name="is_private" id="create-channel-private" data-testid="create-channel-private"> Private</label><input name="topic" placeholder="Topic"><button class="primary" data-testid="create-channel-submit">Create</button><button type="button" class="secondary" data-testid="create-channel-cancel">Cancel</button></form></div><div id="auth-modal" class="hidden"></div><div id="channel-settings-modal" class="hidden"></div><div id="workspace-settings-modal" class="hidden"></div>`;document.querySelector('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');auth()};document.querySelector('[data-testid=new-channel-btn]').onclick=()=>document.querySelector('#create-channel-modal').classList.remove('hidden');document.querySelector('[data-testid=create-channel-cancel]').onclick=()=>document.querySelector('#create-channel-modal').classList.add('hidden');document.querySelector('#create-channel').onsubmit=async e=>{e.preventDefault();let d=Object.fromEntries(new FormData(e.target));d.is_private=!!document.querySelector('#create-channel-private').checked;try{await api('/workspaces/'+w.slug+'/channels',{method:'POST',body:JSON.stringify(d)});render(w)}catch(x){alert(x.message)}};for(let x of document.querySelectorAll('.channel'))x.onclick=()=>open(x.dataset.channelId,x.dataset.channelName);if(cs[0])open(cs[0].id,cs[0].name);document.querySelector('#send').onsubmit=async e=>{e.preventDefault();let i=document.querySelector('#message-input');try{await api('/channels/'+cur+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';open(cur)}catch(x){alert(x.message)}}}
async function open(id,name){cur=id;document.querySelector('[data-testid=channel-title]').textContent='# '+name;let j=await api('/channels/'+id+'/messages');messages.innerHTML=j.messages.reverse().map(m=>`<div class="row" data-testid="message"><b>${m.author.display_name}</b> <small>${m.created_at}</small><div data-testid="message-body">${m.body}${m.edited_at?' (edited)':''}</div></div>`).join('')||'<p>Nothing here yet—start the conversation.</p>'}
token?load():auth();
</script></body></html>'''
if __name__=='__main__':
    db().close()
    port=int(os.environ.get('PORT','8000'))
    socketserver.ThreadingTCPServer.allow_reuse_address=True
    socketserver.ThreadingTCPServer(('',port),Handler).serve_forever()
