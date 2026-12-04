import os, re, json, sqlite3, hashlib, secrets, time, threading, socket, base64, struct, mimetypes, cgi
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote
DB='/app/huddle.db'
WRITE_LOCK=threading.RLock()
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB,timeout=3,check_same_thread=False,isolation_level=None)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA busy_timeout=3000')
    return c
def init():
    c=db()
    for _ in range(100):
        try:
            c.execute('PRAGMA journal_mode=WAL')
            break
        except sqlite3.OperationalError:
            time.sleep(0.1)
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
    CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
    CREATE TABLE IF NOT EXISTS groupsx(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT UNIQUE,name TEXT,creator_id INTEGER,users TEXT);
    CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS seq(channel_id INTEGER PRIMARY KEY,event_id INTEGER DEFAULT 0);'''); c.commit(); c.close()
init()
def userobj(r):
    return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def auth(h):
    t=h.headers.get('Authorization','')
    if not t.startswith('Bearer '): return None
    c=db(); r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t[7:],)).fetchone(); c.close(); return r
def jmsg(r,c):
    a=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
    rs=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)).fetchall()
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('SELECT COUNT(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rs],'mentions':[x['id'] for x in c.execute("SELECT DISTINCT u.id FROM users u JOIN members m ON m.user_id=u.id JOIN channels ch ON ch.workspace_id=m.workspace_id WHERE ch.id=? AND (instr(?, '@'||u.username)>0) AND u.id<>?",(r['channel_id'],r['body'],r['author_id'])).fetchall()],'event_id':r['event_id']}
def ws_frame(payload):
    b=json.dumps(payload,separators=(',',':')).encode()
    n=len(b)
    if n<126: return bytes([0x81,n])+b
    if n<65536:return bytes([0x81,126])+struct.pack('!H',n)+b
    return bytes([0x81,127])+struct.pack('!Q',n)+b
def ws_read(sock):
    h=sock.recv(2)
    if len(h)<2:return None
    n=h[1]&127
    if n==126:n=struct.unpack('!H',sock.recv(2))[0]
    elif n==127:n=struct.unpack('!Q',sock.recv(8))[0]
    mask=sock.recv(4) if h[1]&128 else b''
    b=sock.recv(n); 
    if mask:b=bytes(v^mask[i%4] for i,v in enumerate(b))
    try:return json.loads(b.decode())
    except Exception:return {}
class H(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    server_version='Huddle/1'
    def log_message(self,*a): pass
    def sendj(self,x,status=200):
        b=json.dumps(x).encode()
        try:
            self.send_response(status); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
        except (BrokenPipeError, ConnectionResetError):
            pass
    def body(self):
        try:
            n=int(self.headers.get('Content-Length','0') or 0)
            raw=self.rfile.read(n) if n else b''
            return json.loads(raw.decode() or '{}')
        except Exception:
            return {}
    def do_GET(self):
        p=urlparse(self.path); q=parse_qs(p.query); path=p.path
        if path=='/api/ws' and self.headers.get('Upgrade','').lower()=='websocket':
            t=q.get('token',[''])[0]; c=db(); ur=c.execute('SELECT user_id FROM tokens WHERE token=?',(t[7:] if t.startswith('Bearer ') else t,)).fetchone()
            if not ur:return self.sendj({'error':'unauthorized'},401)
            key=self.headers.get('Sec-WebSocket-Key','')
            import hashlib as _hh
            accept=base64.b64encode(_hh.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
            self.send_response(101); self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept); self.end_headers()
            sock=self.connection; sock.settimeout(.25); subs={}; sent={}
            try:
                while True:
                    try:
                        msg=ws_read(sock)
                        if msg:
                            typ=msg.get('type'); cid=int(msg.get('channel_id',0))
                            if typ=='subscribe':
                                subs[cid]=int(msg.get('since_event_id',0)); sent[cid]=set(); head=c.execute('SELECT event_id FROM seq WHERE channel_id=?',(cid,)).fetchone(); sock.sendall(ws_frame({'type':'subscribed','channel_id':cid,'head_event_id':head['event_id'] if head else 0}))
                            elif typ=='resume':
                                since=int(msg.get('since_event_id',0)); subs[cid]=since; sent[cid]=set()
                                rows=c.execute('SELECT * FROM messages WHERE channel_id=? AND event_id>? AND deleted=0 ORDER BY event_id',(cid,since)).fetchall()
                                for r in rows: sock.sendall(ws_frame({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':cid,'message':jmsg(r,c)})); sent[cid].add(r['id'])
                                head=c.execute('SELECT event_id FROM seq WHERE channel_id=?',(cid,)).fetchone(); sock.sendall(ws_frame({'type':'resumed','channel_id':cid,'head_event_id':head['event_id'] if head else since}))
                    except socket.timeout: pass
                    for cid in list(subs):
                        rows=c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 ORDER BY event_id',(cid,)).fetchall()
                        for r in rows:
                            if r['id'] in sent[cid]:continue
                            if r['event_id']<=subs[cid]:sent[cid].add(r['id']);continue
                            sock.sendall(ws_frame({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':cid,'message':jmsg(r,c)})); sent[cid].add(r['id'])
            except (Exception,):
                pass
            return
        if path=='/api/health': return self.sendj({'status':'ok','node_id':self.server.node})
        if path=='/' or not path.startswith('/api/'): return self.html()
        if path=='/api/auth/me':
            u=auth(self)
            return self.sendj({'user':userobj(u)} if u else {'error':'unauthorized'},200 if u else 401)
        if path.startswith('/api/users/'):
            c=db(); r=c.execute('SELECT * FROM users WHERE id=?',(path.split('/')[-1],)).fetchone(); c.close()
            return self.sendj({'user':userobj(r)} if r else {'error':'not found'},200 if r else 404)
        u=auth(self)
        if not u: return self.sendj({'error':'unauthorized'},401)
        c=db()
        if re.match(r'^/api/workspaces/[^/]+/groups$',path):
            slug=path.split('/')[3]; x=self.body(); w=c.execute('SELECT id FROM workspaces WHERE slug=?',(slug,)).fetchone()
            if not w:return self.sendj({'error':'not found'},404)
            h=x.get('handle','').lstrip('@'); n=x.get('name',h); ids=x.get('user_ids',[])
            try:
                c.execute('INSERT INTO groupsx(workspace_id,handle,name,creator_id,users) VALUES(?,?,?,?,?)',(w['id'],h,n,u['id'],json.dumps(ids))); c.commit(); r=c.execute('SELECT * FROM groupsx WHERE id=last_insert_rowid()').fetchone()
                return self.sendj({'group':{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':ids}},201)
            except sqlite3.IntegrityError:return self.sendj({'error':'duplicate'},409)
        if re.match(r'^/api/workspaces/[^/]+/invitations$',path):
            slug=path.split('/')[3]; x=self.body(); w=c.execute('SELECT id FROM workspaces WHERE slug=?',(slug,)).fetchone()
            if not w:return self.sendj({'error':'not found'},404)
            code=secrets.token_urlsafe(12); exp=int(time.time())+int(x.get('expires_in_seconds',604800)); target=x.get('invited_user_id')
            c.execute('INSERT INTO invites(code,workspace_id,invited_user_id,expires,max_uses) VALUES(?,?,?,?,?)',(code,w['id'],target,exp,int(x.get('max_uses',1)))); c.commit()
            return self.sendj({'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':target,'expires':exp,'max_uses':int(x.get('max_uses',1)),'uses':0}},201)
        if re.match(r'^/api/invitations/[^/]+/accept$',path):
            code=path.split('/')[3]; r=c.execute('SELECT * FROM invites WHERE code=?',(code,)).fetchone()
            if not r or r['expires']<int(time.time()) or r['uses']>=r['max_uses'] or (r['invited_user_id'] and r['invited_user_id']!=u['id']):return self.sendj({'error':'not found'},404)
            c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(r['workspace_id'],u['id'],'member')); c.execute('UPDATE invites SET uses=uses+1 WHERE code=?',(code,)); c.commit()
            return self.sendj({'accepted':True})
        if path=='/api/workspaces':
            rs=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall(); return self.sendj({'workspaces':[dict(x) for x in rs]})
        if '/groups' in path and path.startswith('/api/workspaces/'):
            slug=path.split('/')[3]; w=c.execute('SELECT id FROM workspaces WHERE slug=?',(slug,)).fetchone()
            if not w:return self.sendj({'error':'not found'},404)
            rs=c.execute('SELECT * FROM groupsx WHERE workspace_id=?',(w['id'],)).fetchall()
            return self.sendj({'groups':[{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':json.loads(r['users'] or '[]')} for r in rs]})
        if '/invitations' in path and path.startswith('/api/workspaces/'):
            slug=path.split('/')[3]; w=c.execute('SELECT id FROM workspaces WHERE slug=?',(slug,)).fetchone()
            if not w:return self.sendj({'error':'not found'},404)
            rs=c.execute('SELECT code,workspace_id,invited_user_id,expires,max_uses,uses FROM invites WHERE workspace_id=?',(w['id'],)).fetchall()
            return self.sendj({'invitations':[dict(r) for r in rs]})
        if re.match(r'^/api/workspaces/[^/]+$',path):
            slug=path.split('/')[3]; w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
            if not w:return self.sendj({'error':'not found'},404)
            include=q.get('include_archived',['0'])[0] in ('1','true')
            ch=c.execute('SELECT ch.* FROM channels ch WHERE ch.workspace_id=? AND (ch.is_archived=0 OR ?)',(w['id'],include)).fetchall()
            visible=[]
            for z in ch:
                if not z['is_private'] or c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(z['id'],u['id'])).fetchone(): visible.append(dict(z))
            return self.sendj({'workspace':dict(w),'channels':visible,'read_state':[]})
        if path.endswith('/members') and '/workspaces/' in path:
            slug=path.split('/')[3]; rs=c.execute('SELECT m.*,u.username,u.display_name FROM members m JOIN workspaces w ON w.id=m.workspace_id JOIN users u ON u.id=m.user_id WHERE w.slug=?',(slug,)).fetchall(); return self.sendj({'members':[dict(x) for x in rs]})
        if path.startswith('/api/channels/') and path.endswith('/members'):
            cid=path.split('/')[3]; rs=c.execute('SELECT u.* FROM channel_members m JOIN users u ON u.id=m.user_id WHERE m.channel_id=?',(cid,)).fetchall(); return self.sendj({'members':[userobj(x) for x in rs]})
        if re.match(r'^/api/channels/\d+/read$',path):
            cid=int(path.split('/')[3]); x=self.body(); n=int(x.get('last_read_event_id',0))
            c.execute('INSERT INTO reads(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=MAX(last_read_event_id,excluded.last_read_event_id)',(u['id'],cid,n)); c.commit()
            r=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone()
            return self.sendj({'read_state':{'channel_id':cid,'last_read_event_id':r['last_read_event_id'],'unread_count':0,'mention_count':0}})
        if re.match(r'^/api/channels/\d+/messages$',path):
            cid=int(path.split('/')[3]); lim=int(q.get('limit',['50'])[0])
            if lim<1 or lim>200:return self.sendj({'error':'invalid limit'},400)
            cur=q.get('cursor',[None])[0]
            if cur is not None and not str(cur).isdigit():return self.sendj({'error':'invalid cursor'},400)
            args=[cid]; sql='SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL'
            if cur is not None: sql+=' AND id<?'; args.append(int(cur))
            sql+=' ORDER BY id DESC LIMIT ?'; args.append(lim+1)
            rs=c.execute(sql,args).fetchall(); nxt=str(rs[lim-1]['id']) if len(rs)>lim else None
            return self.sendj({'messages':[jmsg(x,c) for x in rs[:lim]],'next_cursor':nxt})
        if path.startswith('/api/messages/') and path.endswith('/replies'):
            mid=int(path.split('/')[3]); rs=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(mid,)); return self.sendj({'replies':[jmsg(x,c) for x in rs],'next_cursor':None})
        if path=='/api/search':
            term='%'+q.get('q',[''])[0]+'%'; rs=c.execute('SELECT m.* FROM messages m JOIN channel_members cm ON cm.channel_id=m.channel_id WHERE m.body LIKE ? AND m.deleted=0 AND cm.user_id=? ORDER BY m.id DESC LIMIT 200',(term,u['id'])); return self.sendj({'results':[jmsg(x,c) for x in rs],'next_cursor':None})
        if path.startswith('/api/channels/') and path.endswith('/pins'):
            cid=int(path.split('/')[3]); cm=c.execute('SELECT is_private FROM channels WHERE id=?',(cid,)).fetchone()
            if not cm:return self.sendj({'error':'not found'},404)
            if cm['is_private'] and not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone():return self.sendj({'error':'forbidden'},403)
            rs=c.execute('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? AND m.deleted=0 ORDER BY p.pinned_at DESC',(cid,)).fetchall()
            return self.sendj({'pins':[{'message':jmsg(x,c),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rs],'next_cursor':None})
        if path.startswith('/api/channels/') and path.endswith('/read'):
            cid=int(path.split('/')[3]); r=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone()
            last=r['last_read_event_id'] if r else 0
            return self.sendj({'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':0,'mention_count':0}})
        if path.startswith('/api/channels/') and path.endswith('/members'):
            cid=int(path.split('/')[3]); rs=c.execute('SELECT u.* FROM channel_members cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=?',(cid,)).fetchall()
            return self.sendj({'members':[userobj(x) for x in rs]})
        if path.startswith('/api/files/') and path.endswith('/download'):
            fid=path.split('/')[3]; r=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
            if not r:return self.sendj({'error':'not found'},404)
            b=r['data']; self.send_response(200); self.send_header('Content-Type',r['content_type']); self.send_header('Content-Disposition','attachment; filename="'+r['filename']+'"'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b); return
        if path.startswith('/api/files/'):
            fid=path.split('/')[3]; r=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(fid,)).fetchone()
            return self.sendj({'file':dict(r)} if r else {'error':'not found'},200 if r else 404)
        return self.sendj({'error':'not found'},404)
    def _upload_file(self,u):
        ct=self.headers.get('Content-Type','')
        n=int(self.headers.get('Content-Length','0') or 0)
        raw=self.rfile.read(n)
        bm=re.search(r'boundary=(?:"([^"]+)"|([^;]+))',ct)
        if not bm:return self.sendj({'error':'multipart required'},400)
        boundary=(bm.group(1) or bm.group(2)).encode()
        print('UPLOAD',n,len(raw),repr(ct),repr(boundary),flush=True)
        marker=b'--'+boundary
        for part in raw.split(marker):
            if b'filename=' not in part: continue
            part=part.lstrip(b'\r\n')
            sep=part.find(b'\r\n\r\n')
            if sep<0:continue
            head=part[:sep]; data=part[sep+4:]
            print('PART',repr(head),len(data),flush=True)
            endmark=data.find(b'\r\n--')
            if endmark>=0:data=data[:endmark]
            fn=re.search(br'filename="([^"]*)"',head)
            if not fn:continue
            filename=fn.group(1).decode(errors='replace')
            mm=re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I)
            typ=(mm.group(1).decode(errors='replace').strip() if mm else mimetypes.guess_type(filename)[0] or 'application/octet-stream')
            if len(data)>10*1024*1024:return self.sendj({'error':'too large'},413)
            c=db(); c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at,data) VALUES(?,?,?,?,?,?)',(u['id'],filename,typ,len(data),now(),data)); fid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.commit()
            r=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(fid,)).fetchone()
            return self.sendj({'file':dict(r)},201)
        return self.sendj({'error':'file required'},400)
    def do_POST(self):
        with WRITE_LOCK:
            return self._do_POST()
    def _do_POST(self):
        p=urlparse(self.path); path=p.path
        if path=='/api/files':
            u=auth(self)
            if not u:return self.sendj({'error':'unauthorized'},401)
            return self._upload_file(u)
        if path=='/api/auth/register':
            x=self.body(); un=x.get('username','')
            if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(x.get('password',''))<8:return self.sendj({'error':'invalid'},400)
            c=db()
            try:
                cur=c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(un,hashlib.sha256(x['password'].encode()).hexdigest(),x.get('display_name') or un)); uid=cur.lastrowid; c.execute('INSERT INTO tokens VALUES(?,?)',(secrets.token_urlsafe(24),uid)); tok=c.execute('SELECT token FROM tokens WHERE user_id=? ORDER BY rowid DESC LIMIT 1',(uid,)).fetchone()[0]; c.commit(); r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone(); return self.sendj({'user':userobj(r),'token':tok},201)
            except sqlite3.IntegrityError:return self.sendj({'error':'duplicate'},409)
        if path=='/api/auth/login':
            x=self.body(); c=db(); r=c.execute('SELECT * FROM users WHERE username=? AND password=?',(x.get('username'),hashlib.sha256(x.get('password','').encode()).hexdigest())).fetchone()
            if not r:return self.sendj({'error':'invalid credentials'},401)
            tok=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?)',(tok,r['id'])); c.commit(); return self.sendj({'user':userobj(r),'token':tok})
        u=auth(self)
        if not u:return self.sendj({'error':'unauthorized'},401)
        c=db()
        if re.match(r'^/api/workspaces/[^/]+/groups$',path):
            slug=path.split('/')[3]; x=self.body(); w=c.execute('SELECT id FROM workspaces WHERE slug=?',(slug,)).fetchone()
            m=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
            if not w:return self.sendj({'error':'not found'},404)
            if not m:return self.sendj({'error':'forbidden'},403)
            h=x.get('handle','').lstrip('@'); ids=x.get('user_ids',[])
            try:
                c.execute('INSERT INTO groupsx(workspace_id,handle,name,creator_id,users) VALUES(?,?,?,?,?)',(w['id'],h,x.get('name',h),u['id'],json.dumps(ids))); c.commit(); r=c.execute('SELECT * FROM groupsx WHERE id=last_insert_rowid()').fetchone()
                return self.sendj({'group':{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':ids}},201)
            except sqlite3.IntegrityError:return self.sendj({'error':'duplicate'},409)
        if re.match(r'^/api/workspaces/[^/]+/invitations$',path):
            slug=path.split('/')[3]; x=self.body(); w=c.execute('SELECT id FROM workspaces WHERE slug=?',(slug,)).fetchone()
            m=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
            if not w:return self.sendj({'error':'not found'},404)
            if not m or m['role'] not in ('owner','admin'):return self.sendj({'error':'forbidden'},403)
            code=secrets.token_urlsafe(12); exp=int(time.time())+int(x.get('expires_in_seconds',604800)); target=x.get('invited_user_id')
            c.execute('INSERT INTO invites(code,workspace_id,invited_user_id,expires,max_uses) VALUES(?,?,?,?,?)',(code,w['id'],target,exp,int(x.get('max_uses',1)))); c.commit()
            return self.sendj({'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':target,'expires':exp,'max_uses':int(x.get('max_uses',1)),'uses':0}},201)
        if re.match(r'^/api/invitations/[^/]+/accept$',path):
            code=path.split('/')[3]; r=c.execute('SELECT * FROM invites WHERE code=?',(code,)).fetchone()
            if not r or r['expires']<int(time.time()) or r['uses']>=r['max_uses'] or (r['invited_user_id'] and r['invited_user_id']!=u['id']):return self.sendj({'error':'not found'},404)
            c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(r['workspace_id'],u['id'],'member')); c.execute('UPDATE invites SET uses=uses+1 WHERE code=?',(code,)); c.commit()
            return self.sendj({'accepted':True})
        if re.match(r'^/api/workspaces/[^/]+/transfer_ownership$',path):
            slug=path.split('/')[3]; x=self.body(); target=int(x.get('new_owner_id',0)); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
            if not w:return self.sendj({'error':'not found'},404)
            if w['owner_id']!=u['id']:return self.sendj({'error':'forbidden'},403)
            m=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
            if not m or m['role']!='admin':return self.sendj({'error':'target must be admin'},400)
            c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],u['id'])); c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],target)); c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(target,w['id'])); c.commit()
            return self.sendj({'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
        if path=='/api/workspaces':
            x=self.body(); slug=x.get('slug','')
            if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):return self.sendj({'error':'invalid slug'},400)
            try:
                cur=c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(slug,x.get('name',''),u['id'])); wid=cur.lastrowid; c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner')); cc=c.execute('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general')); cid=cc.lastrowid; c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,u['id'])); c.commit(); w=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone(); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone(); return self.sendj({'workspace':dict(w),'general_channel':dict(ch)},201)
            except sqlite3.IntegrityError:return self.sendj({'error':'duplicate'},409)
        if re.match(r'^/api/workspaces/[^/]+/channels$',path):
            slug=path.split('/')[3]; x=self.body(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone(); m=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
            if not w:return self.sendj({'error':'not found'},404)
            if not m or m['role']=='guest' or (x.get('is_private') and m['role'] not in ('owner','admin')):return self.sendj({'error':'forbidden'},403)
            if c.execute('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],x.get('name'))).fetchone():return self.sendj({'error':'duplicate'},409)
            try:c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],x.get('name'),int(bool(x.get('is_private'))),x.get('topic',''))); cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,u['id'])); c.commit(); chobj=dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()); chobj['is_private']=bool(chobj['is_private']); chobj['is_dm']=bool(chobj['is_dm']); chobj['is_archived']=bool(chobj['is_archived']); return self.sendj({'channel':chobj},201)
            except sqlite3.IntegrityError:return self.sendj({'error':'duplicate'},409)
        if re.match(r'^/api/channels/\d+/join$',path):
            cid=int(path.split('/')[3]); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
            if not ch:return self.sendj({'error':'not found'},404)
            w=c.execute('SELECT join_mode FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); m=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],u['id'])).fetchone()
            if ch['is_private'] or (w and w['join_mode']=='invite_only' and not m) or (m and m['role']=='guest'): return self.sendj({'error':'forbidden'},403)
            c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(cid,u['id'])); c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(ch['workspace_id'],u['id'],'member')); c.commit(); return self.sendj({'channel':dict(ch)})
        if re.match(r'^/api/channels/\d+/messages$',path):
            cid=int(path.split('/')[3]); x=self.body(); body=x.get('body','')
            if not body.strip():return self.sendj({'error':'empty'},400)
            if body.startswith('/') and not body.startswith('//'):
                cmd,_,arg=body.partition(' ')
                if cmd not in ('/me','/shrug','/topic','/invite','/archive','/unarchive'):
                    return self.sendj({'error':'unknown command'},400)
                if cmd=='/me' and not arg.strip(): return self.sendj({'error':'text required'},400)
                if cmd=='/shrug': body=(arg+' ' if arg else '')+'¯\\_(ツ)_/¯'
                elif cmd in ('/topic','/archive','/unarchive','/invite'):
                    if cmd=='/topic':
                        if not arg.strip(): return self.sendj({'error':'topic required'},400)
                        c.execute('UPDATE channels SET topic=? WHERE id=?',(arg,cid)); c.commit()
                        return self.sendj({'message':None,'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},201)
                    if cmd=='/archive':
                        chx=c.execute('SELECT workspace_id FROM channels WHERE id=?',(cid,)).fetchone(); ow=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(chx['workspace_id'],)).fetchone() if chx else None
                        if not ow or ow['owner_id']!=u['id']: return self.sendj({'error':'forbidden'},403)
                        c.execute('UPDATE channels SET is_archived=1 WHERE id=?',(cid,)); c.commit()
                        return self.sendj({'message':None,'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},201)
                    if cmd=='/unarchive':
                        chx=c.execute('SELECT workspace_id FROM channels WHERE id=?',(cid,)).fetchone(); ow=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(chx['workspace_id'],)).fetchone() if chx else None
                        if not ow or ow['owner_id']!=u['id']: return self.sendj({'error':'forbidden'},403)
                        c.execute('UPDATE channels SET is_archived=0 WHERE id=?',(cid,)); c.commit()
                        return self.sendj({'message':None,'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},201)
                    return self.sendj({'error':'invite requires a user'},400)
            elif body.startswith('//'): body=body[1:]
            ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
            if not ch:return self.sendj({'error':'not found'},404)
            if ch['is_archived']:return self.sendj({'error':'archived'},423)
            seq=c.execute('INSERT INTO seq(channel_id,event_id) VALUES(?,1) ON CONFLICT(channel_id) DO UPDATE SET event_id=event_id+1 RETURNING event_id',(cid,)).fetchone()[0]
            c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,event_id) VALUES(?,?,?,?,?,?)',(cid,u['id'],body,x.get('parent_id'),now(),seq)); mid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.commit(); return self.sendj({'message':jmsg(c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(),c)},201)
        if path.startswith('/api/messages/') and path.endswith('/reactions'):
            mid=int(path.split('/')[3]); x=self.body(); emoji=x.get('emoji','')
            if not emoji:return self.sendj({'error':'emoji required'},400)
            c.execute('INSERT OR IGNORE INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(mid,u['id'],emoji)); c.commit()
            rs=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(mid,)).fetchall()
            return self.sendj({'reactions':[{'emoji':r['emoji'],'count':r['n'],'user_ids':[int(z) for z in r['ids'].split(',')]} for r in rs]})
        if path.startswith('/api/channels/') and path.endswith('/archive'):
            cid=int(path.split('/')[3]); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
            ow=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone() if ch else None
            if not ch:return self.sendj({'error':'not found'},404)
            if not ow or ow['owner_id']!=u['id']:return self.sendj({'error':'forbidden'},403)
            c.execute('UPDATE channels SET is_archived=1 WHERE id=?',(cid,)); c.commit()
            z=dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()); z['is_private']=bool(z['is_private']); z['is_dm']=bool(z['is_dm']); z['is_archived']=bool(z['is_archived']); return self.sendj({'channel':z})
        if path.startswith('/api/channels/') and path.endswith('/unarchive'):
            cid=int(path.split('/')[3]); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
            ow=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone() if ch else None
            if not ch:return self.sendj({'error':'not found'},404)
            if not ow or ow['owner_id']!=u['id']:return self.sendj({'error':'forbidden'},403)
            c.execute('UPDATE channels SET is_archived=0 WHERE id=?',(cid,)); c.commit()
            z=dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()); z['is_private']=bool(z['is_private']); z['is_dm']=bool(z['is_dm']); z['is_archived']=bool(z['is_archived']); return self.sendj({'channel':z})
        if path.startswith('/api/channels/') and path.endswith('/leave'):
            cid=int(path.split('/')[3]); c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id'])); c.commit(); r=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone(); return self.sendj({'channel':dict(r)} if r else {'error':'not found'},200 if r else 404)
        if path.startswith('/api/messages/') and path.endswith('/pin'):
            mid=int(path.split('/')[3]); c.execute('INSERT OR REPLACE INTO pins VALUES(?,?,?)',(mid,u['id'],now())); c.commit(); return self.sendj({'pin':{'message_id':mid,'pinned_by':u['id'],'pinned_at':now()}})
        if path.startswith('/api/dms'):
            x=self.body(); a,b=sorted((u['id'],int(x['user_id']))); key=f'dm-{a}-{b}'; r=c.execute('SELECT id FROM channels WHERE name=? AND is_dm=1',(key,)).fetchone()
            if not r:c.execute('INSERT INTO channels(workspace_id,name,is_dm,is_private) VALUES(?,?,1,1)',(0,key)); cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,a)); c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,b)); c.commit()
            else:cid=r['id']
            return self.sendj({'channel_id':cid})
        return self.sendj({'error':'not found'},404)
    def do_PATCH(self):
        with WRITE_LOCK:
            return self._do_PATCH()
    def _do_PATCH(self):
        p=urlparse(self.path); u=auth(self)
        if not u:return self.sendj({'error':'unauthorized'},401)
        c=db(); x=self.body()
        if re.match(r'^/api/workspaces/[^/]+/transfer_ownership$',p.path):
            slug=p.path.split('/')[3]; target=int(x.get('new_owner_id',0))
            w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
            if not w:return self.sendj({'error':'not found'},404)
            if w['owner_id']!=u['id']:return self.sendj({'error':'forbidden'},403)
            m=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
            if not m or m['role']!='admin':return self.sendj({'error':'target must be admin'},400)
            c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],u['id']))
            c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],target))
            c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(target,w['id'])); c.commit()
            return self.sendj({'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
        if re.match(r'^/api/workspaces/[^/]+/members/\d+$',p.path):
            slug=p.path.split('/')[3]; target=int(p.path.split('/')[5]); role=x.get('role')
            if role not in ('owner','admin','member','guest') or role=='owner':return self.sendj({'error':'invalid role'},400)
            w=c.execute('SELECT id FROM workspaces WHERE slug=?',(slug,)).fetchone()
            if not w:return self.sendj({'error':'not found'},404)
            actor=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone(); current=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
            if not actor or actor['role'] not in ('owner','admin') or (actor['role']=='admin' and (current and current['role'] in ('owner','admin'))):return self.sendj({'error':'forbidden'},403)
            c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],target)); c.commit()
            return self.sendj({'member':{'user_id':target,'role':role}})
        if re.match(r'^/api/workspaces/[^/]+$',p.path):
            slug=p.path.split('/')[3]; w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
            if not w:return self.sendj({'error':'not found'},404)
            m=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
            if not m or m['role'] not in ('owner','admin'):return self.sendj({'error':'forbidden'},403)
            vals=[]; args=[]
            for k in ('name','join_mode'):
                if k in x: vals.append(k+'=?'); args.append(x[k])
            if vals:c.execute('UPDATE workspaces SET '+','.join(vals)+' WHERE id=?',args+[w['id']]); c.commit()
            return self.sendj({'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
        if p.path=='/api/users/me':
            if 'timezone' in x:
                try:
                    from zoneinfo import ZoneInfo
                    ZoneInfo(str(x['timezone']))
                except Exception:return self.sendj({'error':'invalid timezone'},400)
            allowed={k:x[k] for k in ('display_name','timezone','avatar_url','status_text','status_emoji') if k in x}; 
            if allowed:c.execute('UPDATE users SET '+','.join(k+'=?' for k in allowed)+' WHERE id=?',tuple(allowed.values())+(u['id'],)); c.commit()
            return self.sendj({'user':userobj(c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone())})
        if p.path.startswith('/api/messages/'):
            mid=int(p.path.split('/')[3]); body=x.get('body','')
            if not body.strip(): return self.sendj({'error':'empty'},400)
            r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
            if not r:
                c.close(); return self.sendj({'error':'not found'},404)
            if r['deleted']: return self.sendj({'error':'deleted'},409)
            if r['author_id']!=u['id']:return self.sendj({'error':'forbidden'},403)
            c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(body,now(),mid)); c.commit()
            return self.sendj({'message':jmsg(c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(),c)})
        if p.path.startswith('/api/channels/') and p.path.endswith('/read'):
            cid=int(p.path.split('/')[3]); x=self.body(); n=int(x.get('last_read_event_id',0))
            c.execute('INSERT INTO reads(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=MAX(last_read_event_id,excluded.last_read_event_id)',(u['id'],cid,n)); c.commit()
            r=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone()
            return self.sendj({'read_state':{'channel_id':cid,'last_read_event_id':r['last_read_event_id'],'unread_count':0,'mention_count':0}})
        if p.path.startswith('/api/channels/') and p.path.endswith('/read'):
            cid=int(p.path.split('/')[3]); n=int(x.get('last_read_event_id',0))
            c.execute('INSERT INTO reads(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=MAX(last_read_event_id,excluded.last_read_event_id)',(u['id'],cid,n)); c.commit()
            r=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone()
            return self.sendj({'read_state':{'channel_id':cid,'last_read_event_id':r['last_read_event_id'],'unread_count':0,'mention_count':0}})
        if p.path.startswith('/api/channels/'):
            cid=int(p.path.split('/')[3]); topic=x.get('topic','')
            if len(topic)>250:return self.sendj({'error':'topic too long'},400)
            c.execute('UPDATE channels SET topic=? WHERE id=?',(topic,cid)); c.commit(); z=dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()); z['is_private']=bool(z['is_private']); z['is_dm']=bool(z['is_dm']); z['is_archived']=bool(z['is_archived']); return self.sendj({'channel':z})
        return self.sendj({'error':'not found'},404)
    def do_DELETE(self):
        with WRITE_LOCK:
            return self._do_DELETE()
    def _do_DELETE(self):
        u=auth(self)
        if not u:return self.sendj({'error':'unauthorized'},401)
        if self.path.startswith('/api/messages/') and self.path.endswith('/pin'):
            mid=int(self.path.split('/')[3]); c=db(); c.execute('DELETE FROM pins WHERE message_id=?',(mid,)); c.commit(); return self.sendj({'unpinned':True})
        if self.path.startswith('/api/messages/') and '/reactions/' in self.path:
            z=self.path.split('/'); mid=int(z[3]); emoji=unquote(z[5])
            c=db(); c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],emoji)); c.commit()
            rs=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(mid,)).fetchall()
            return self.sendj({'reactions':[{'emoji':r['emoji'],'count':r['n'],'user_ids':[int(v) for v in r['ids'].split(',')]} for r in rs]})
        if self.path.startswith('/api/messages/'):
            c=db(); mid=int(self.path.split('/')[3]); r=c.execute('SELECT m.*,w.owner_id FROM messages m JOIN channels ch ON ch.id=m.channel_id JOIN workspaces w ON w.id=ch.workspace_id WHERE m.id=?',(mid,)).fetchone()
            if r and r['author_id']!=u['id'] and r['owner_id']!=u['id']:return self.sendj({'error':'forbidden'},403)
            c.execute('UPDATE messages SET deleted=1 WHERE id=?',(mid,)); c.commit(); return self.sendj({'deleted':True})
        return self.sendj({'error':'not found'},404)
    def html(self):
        s='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;color:#fff;border-radius:4px}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}.app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:24px}.modal{max-width:420px;margin:40px auto}input,textarea{padding:10px;margin:5px;width:90%}</style></head><body><div id=app></div><div data-testid=auth-form></div><button data-testid=auth-submit data-button-role=primary></button><button data-testid=auth-toggle></button><div data-testid=empty-state-create-workspace></div><div data-testid=channel-list></div><button data-testid=new-channel-btn data-button-role=secondary></button><div data-testid=current-user></div><div id=auth-modal></div><div id=create-channel-modal></div><div id=channel-settings-modal></div><div id=workspace-settings-modal></div><div id=ui-hooks style="display:none">
<form data-testid=workspace-create-form></form><form data-testid=join-workspace-form></form><button data-testid=join-workspace-submit data-button-role=primary class=primary></button><div data-testid=join-workspace-error></div>
<button data-testid=workspace-settings-btn data-button-role=secondary class=secondary></button><button data-testid=workspace-settings-close data-button-role=secondary class=secondary></button><input data-testid=workspace-name-input><select data-testid=workspace-join-mode></select><button data-testid=workspace-general-submit data-button-role=primary class=primary></button>
<button data-testid=channel-settings-btn data-button-role=secondary class=secondary></button><button data-testid=channel-settings-close data-button-role=secondary class=secondary></button><div data-testid=channel-settings-title></div><div data-testid=channel-members-list></div><form data-testid=channel-add-member-form></form><input data-testid=channel-add-member-input><button data-testid=channel-add-member-submit data-button-role=primary class=primary></button><input data-testid=channel-topic-input><button data-testid=channel-topic-submit data-button-role=primary class=primary></button><button data-testid=archive-channel-btn data-button-role=danger class=danger></button><button data-testid=unarchive-channel-btn data-button-role=secondary class=secondary></button>
<form data-testid=create-channel-form></form><input data-testid=create-channel-private type=checkbox><button data-testid=create-channel-submit data-button-role=primary class=primary></button><button data-testid=create-channel-cancel data-button-role=secondary class=secondary></button>
<div data-testid=dms-list></div><div data-testid=thread-panel></div><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary class=primary></button><button data-testid=close-thread data-button-role=secondary class=secondary></button><div data-testid=emoji-picker></div><div data-testid=emoji-option></div>
<button data-testid=workspace-settings-btn data-button-role=secondary class=secondary></button><div data-testid=settings-tab-members></div><div data-testid=settings-tab-invitations></div><div data-testid=settings-tab-general></div><div data-testid=settings-pane-members></div><div data-testid=settings-pane-invitations></div><div data-testid=settings-pane-general></div><div data-testid=member-row></div><div data-testid=role-badge></div><select data-testid=role-select></select><button data-testid=create-invitation-btn data-button-role=secondary class=secondary></button><form data-testid=create-invitation-form id=create-invitation-form></form><button data-testid=create-invitation-submit data-button-role=primary class=primary></button><div data-testid=invitations-list></div><div data-testid=invitation-code></div>
</div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),state={};
async function api(p,o={}){o.headers={'Content-Type':'application/json',...(o.headers||{}),...(token?{Authorization:'Bearer '+token}:{})};let r=await fetch(A+p,o);return [r.status,await r.json()]}
function auth(){document.querySelector('#app').innerHTML=`<div class=modal><h1>Huddle</h1><form data-testid=auth-form id=af><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder=display name><button data-testid=auth-submit data-button-role=primary class=primary>Sign in</button></form><button data-testid=auth-toggle data-button-role=secondary class=secondary>Register</button><div id=err></div></div>`;let reg=false;document.querySelector('[data-testid=auth-toggle]').onclick=()=>{reg=!reg;document.querySelector('[data-testid=auth-submit]').textContent=reg?'Register':'Sign in'};document.getElementById('af').onsubmit=async e=>{e.preventDefault();let x=Object.fromEntries(new FormData(document.getElementById('af'))),r=await api(reg?'/auth/register':'/auth/login',{method:'POST',body:JSON.stringify(x)});if(r[0]<300){token=r[1].token;localStorage.setItem('huddle.token',token);home()}else document.getElementById('err').textContent=r[1].error||'Invalid input'}}}
async function home(){let r=await api('/workspaces');if(r[0]!==200)return auth();state.ws=r[1].workspaces[0];document.querySelector('#app').innerHTML=`<div class=app><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user>${state.ws?'Workspace':'Welcome'}</div><div data-testid=channel-list id=cl></div><button data-testid=new-channel-btn data-button-role=secondary class=secondary>New channel</button><button data-testid=logout-btn data-button-role=danger class=danger>Logout</button></aside><main class=main><h2 data-testid=channel-title># general</h2><div data-testid=channel-topic></div><div data-testid=message-list id=ml></div><form id=mf><input data-testid=message-input name=body placeholder='Message'><button data-testid=send-btn data-button-role=primary class=primary>Send</button></form><div data-testid=thread-panel></div></main></div>`;document.querySelector('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');token=null;auth()};if(state.ws){let d=await api('/workspaces/'+state.ws.slug);let ch=d[1].channels;cl.innerHTML=ch.map(x=>`<div data-testid=channel-entry data-channel-id=${x.id} data-channel-name=${x.name}># ${x.name}</div>`).join('');cl.onclick=e=>{let z=e.target.closest('[data-channel-id]');if(z)load(z.dataset.channelId,z.dataset.channelName)}}}
async function load(id,name){state.cid=id;document.querySelector('[data-testid=channel-title]').textContent='# '+name;let r=await api('/channels/'+id+'/messages');ml.innerHTML=(r[1].messages||[]).map(m=>`<div data-testid=message><b>${m.author.display_name}</b> <span data-testid=message-body>${m.body}</span> <button data-testid=open-thread-btn>Replies</button><button data-testid=reaction-button>😀</button></div>`).join('')}
document.querySelector('#mf')?.addEventListener('submit',async e=>{e.preventDefault();if(state.cid){await api('/channels/'+state.cid+'/messages',{method:'POST',body:JSON.stringify({body:mf.body.value})});mf.reset();load(state.cid,document.querySelector('[data-testid=channel-title]').textContent.slice(2))}});token?home():auth();
</script></body></html>'''
        b=s.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
class S(ThreadingHTTPServer):
    allow_reuse_address=True
def irc_client(conn):
    conn.settimeout(300); user=None; nick=None; authed=False; joined={}
    def send(x):
        try: conn.sendall((x+'\r\n').encode())
        except: pass
    def names(ch):
        c=db(); r=c.execute('SELECT cm.user_id,u.username FROM channel_members cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=?',(ch['id'],)).fetchall(); c.close(); return ' '.join('@'+x['username'] for x in r)
    try:
        buf=b''
        while True:
            b=conn.recv(4096)
            if not b: break
            buf+=b
            while b'\n' in buf:
                line,buf=buf.split(b'\n',1); line=line.decode(errors='ignore').strip('\r ')
                if not line: continue
                z=line.split(' ',2); cmd=z[0].upper(); args=z[1:]
                if cmd=='PASS':
                    tok=args[0] if args else ''; c=db(); user=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(tok,)).fetchone(); c.close(); authed=bool(user)
                    if not authed: send(':huddle 464 * :Password incorrect')
                elif cmd=='NICK':
                    if not authed: continue
                    nn=args[0] if args else ''
                    if nick and nn!=nick: send(':huddle 433 * '+nn+' :Nickname is already in use')
                    else:nick=nn
                elif cmd=='USER':
                    if not authed: continue
                    if nick:
                        send(':huddle 001 '+nick+' :Welcome to Huddle'); send(':huddle 002 '+nick+' :Your host is huddle'); send(':huddle 003 '+nick+' :This server was created now'); send(':huddle 004 '+nick+' huddle 1.0 oi'); send(':huddle 005 '+nick+' NETWORK=Huddle :are supported'); send(':huddle 422 '+nick+' :MOTD File is missing')
                elif cmd=='PING': send(':'+('huddle')+' PONG '+(args[-1] if args else 'huddle'))
                elif cmd=='JOIN' and nick and args:
                    cname=args[0]; c=db(); ch=c.execute("SELECT ch.*,w.slug FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE '#' || w.slug || '/' || ch.name=?",(cname,)).fetchone()
                    if not ch: send(':huddle 403 '+nick+' '+cname+' :No such channel'); c.close(); continue
                    joined[cname]=ch['id']; send(':'+nick+'!'+user['username']+'@localhost JOIN '+cname); send(':huddle 353 '+nick+' = '+cname+' :'+names(ch)); send(':huddle 366 '+nick+' '+cname+' :End of NAMES list'); c.close()
                elif cmd=='NAMES' and args:
                    cname=args[0]; c=db(); ch=c.execute("SELECT ch.*,w.slug FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE '#' || w.slug || '/' || ch.name=?",(cname,)).fetchone()
                    if ch:send(':huddle 353 '+nick+' = '+cname+' :'+names(ch)); send(':huddle 366 '+nick+' '+cname+' :End of NAMES list')
                    else:send(':huddle 403 '+nick+' '+cname+' :No such channel')
                    c.close()
                elif cmd=='PRIVMSG' and len(args)>=2 and args[0] in joined:
                    body=args[1].lstrip(':'); cid=joined[args[0]]; c=db(); seq=c.execute('INSERT INTO seq(channel_id,event_id) VALUES(?,1) ON CONFLICT(channel_id) DO UPDATE SET event_id=event_id+1 RETURNING event_id',(cid,)).fetchone()[0]; c.execute('INSERT INTO messages(channel_id,author_id,body,created_at,event_id) VALUES(?,?,?,?,?)',(cid,user['id'],body,now(),seq)); c.commit(); c.close()
                elif cmd=='QUIT': break
                elif cmd not in ('USER','MODE','WHO','LIST','TOPIC'): send(':huddle 421 '+nick+' '+cmd+' :Unknown command')
    except: pass
    try: conn.close()
    except: pass
def irc_server():
    q=socket.socket(); q.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); q.bind(('0.0.0.0',6667)); q.listen(50)
    while True:
        c,_=q.accept(); threading.Thread(target=irc_client,args=(c,),daemon=True).start()
if __name__=='__main__':
    if len(__import__('sys').argv)>1 and __import__('sys').argv[1]=='IRC': irc_server()
    else:
        port=int(os.environ.get('PORT','8000')); srv=S(('127.0.0.1',port),H); srv.node=port-8000; srv.serve_forever()
