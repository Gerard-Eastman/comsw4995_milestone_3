#!/usr/bin/env python3
import os, re, json, sqlite3, hashlib, secrets, threading, time, socket, struct, base64, mimetypes, cgi
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote
DB='/app/huddle.db'
LOCK=threading.RLock()
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB, timeout=15, check_same_thread=False)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA busy_timeout=15000')
    return c
def init():
    c=db()
    try:
        c.executescript('''
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
    CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,kind TEXT,message_id INTEGER,data TEXT,PRIMARY KEY(channel_id,event_id));
    CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
    CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT);
    CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
        ''')
        c.commit()
    finally:
        c.close()
for _attempt in range(20):
    try:
        init()
        break
    except sqlite3.OperationalError:
        if _attempt == 19:
            raise
        time.sleep(0.25)
def q(sql,args=(),one=False):
    c=db(); r=c.execute(sql,args); rows=r.fetchone() if one else r.fetchall(); c.close(); return rows
def exe(sql,args=()):
    c=db(); r=c.execute(sql,args); c.commit(); out=r.lastrowid; c.close(); return out
def userobj(r):
    if not r: return None
    x=dict(r); x.pop('password',None); return x
def wsobj(r): return dict(r) if r else None
def chobj(r):
    if not r: return None
    x=dict(r)
    for k in ('is_private','is_dm','is_archived'): x[k]=bool(x.get(k))
    return x
def auth(h):
    t=h.get('Authorization','')
    if not t.startswith('Bearer '): return None
    r=q('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t[7:],),True)
    return userobj(r)
def envelope(h,code,obj):
    h.send_response(code); h.send_header('Content-Type','application/json'); h.send_header('Access-Control-Allow-Origin','*'); h.end_headers(); h.wfile.write(json.dumps(obj).encode())
def msgobj(r):
    if not r:return None
    x=dict(r); x['author']=userobj(q('SELECT * FROM users WHERE id=?',(x['author_id'],),True))
    x['files']=[]
    handles=re.findall(r'(?<!\\w)@([A-Za-z0-9_]+)',x['body'])
    x['mentions']=[]
    if handles:
        marks=','.join('?' for _ in handles)
        x['mentions']=[z['id'] for z in q('SELECT id FROM users WHERE username IN ('+marks+') AND id<>?',tuple(handles)+(x['author_id'],))]
    rs=q('SELECT emoji,COUNT(*) count,GROUP_CONCAT(user_id) users FROM reactions WHERE message_id=? GROUP BY emoji',(x['id'],))
    x['reactions']=[{'emoji':z['emoji'],'count':z['count'],'user_ids':[int(a) for a in z['users'].split(',')]} for z in rs]
    x['reply_count']=q('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(x['id'],),True)['n']
    return x
def event(cid,kind,mid=None,data=None):
    with LOCK:
        c=db(); n=c.execute('SELECT COALESCE(MAX(event_id),0)+1 n FROM events WHERE channel_id=?',(cid,)).fetchone()['n']
        c.execute('INSERT INTO events VALUES(?,?,?,?,?)',(cid,n,kind,mid,json.dumps(data or {}))); c.commit(); c.close(); return n
class H(BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def json(self):
        n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
    def path(self): return urlparse(self.path)
    def sendj(self,c,o): envelope(self,c,o)
    def do_OPTIONS(self): self.send_response(204); self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Access-Control-Allow-Headers','Authorization,Content-Type'); self.send_header('Access-Control-Allow-Methods','GET,POST,PATCH,DELETE,OPTIONS'); self.end_headers()
    def do_GET(self):
        p=urlparse(self.path); path=p.path; u=auth(self.headers)
        if path=='/api/health': return self.sendj(200,{'status':'ok','node_id':int(os.getenv('NODE','0'))})
        if path=='/' or not path.startswith('/api/'):
            return self.html()
        if path=='/api/auth/me':
            return self.sendj(200,{'user':u}) if u else self.sendj(401,{'error':'unauthorized'})
        if path.startswith('/api/users/'):
            z=q('SELECT * FROM users WHERE id=?',(path.split('/')[-1],),True); return self.sendj(200,{'user':userobj(z)}) if z else self.sendj(404,{'error':'not found'})
        if path=='/api/workspaces':
            if not u:return self.sendj(401,{})
            rows=q('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)); return self.sendj(200,{'workspaces':[wsobj(x) for x in rows]})
        if path.startswith('/api/workspaces/'):
            slug=path.split('/')[3]; w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True)
            if not w:return self.sendj(404,{})
            if path.endswith('/members'):
                rows=q('SELECT m.user_id,m.role,u.username,u.display_name FROM members m JOIN users u ON u.id=m.user_id WHERE workspace_id=?',(w['id'],)); return self.sendj(200,{'members':[dict(x) for x in rows]})
            if path.endswith('/groups'):
                rows=q('SELECT * FROM groups_ WHERE workspace_id=?',(w['id'],)); return self.sendj(200,{'groups':[{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['user_ids'])} for x in rows]})
            cs=q('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR is_archived IS NULL)',(w['id'],)); return self.sendj(200,{'workspace':wsobj(w),'channels':[chobj(x) for x in cs],'read_state':[]})
        if path.startswith('/api/channels/'):
            cid=path.split('/')[3]; ch=q('SELECT * FROM channels WHERE id=?',(cid,),True)
            if not ch:return self.sendj(404,{})
            if path.endswith('/members'):
                rows=q('SELECT u.* FROM channel_members cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=?',(cid,)); return self.sendj(200,{'members':[userobj(x) for x in rows]})
            if path.endswith('/messages'):
                limit=int(parse_qs(p.query).get('limit',['50'])[0])
                if limit<1 or limit>200:return self.sendj(400,{})
                cur=parse_qs(p.query).get('cursor',[None])[0]
                if cur and not cur.isdigit():return self.sendj(400,{})
                sql='SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL '
                args=[cid]
                if cur: sql+='AND id<? '; args.append(int(cur))
                sql+='ORDER BY id DESC LIMIT ?'; args.append(limit+1)
                rows=q(sql,tuple(args)); more=len(rows)>limit; rows=rows[:limit]
                return self.sendj(200,{'messages':[msgobj(x) for x in rows],'next_cursor':str(rows[-1]['id']) if more and rows else None})
            if path.endswith('/pins'):
                rows=q('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? ORDER BY p.pinned_at DESC',(cid,)); return self.sendj(200,{'pins':[{'message':msgobj(x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
            if path.endswith('/read'):
                r=q('SELECT * FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid),True) if u else None; return self.sendj(200,{'read_state':{'channel_id':int(cid),'last_read_event_id':r['last_read_event_id'] if r else 0,'unread_count':0,'mention_count':0}})
            return self.sendj(200,{'channel':chobj(ch)})
        if path.startswith('/api/messages/') and path.endswith('/replies'):
            mid=path.split('/')[3]; rows=q('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(mid,)); return self.sendj(200,{'replies':[msgobj(x) for x in rows],'next_cursor':None})
        if path.startswith('/api/messages/'):
            r=q('SELECT * FROM messages WHERE id=?',(path.split('/')[3],),True); return self.sendj(200,{'message':msgobj(r)}) if r else self.sendj(404,{})
        if path.startswith('/api/files/') and path.endswith('/download'):
            fid=path.split('/')[3]; f=q('SELECT * FROM files WHERE id=?',(fid,),True)
            if not f:return self.sendj(404,{})
            self.send_response(200); self.send_header('Content-Type',f['content_type']); self.send_header('Content-Disposition','attachment; filename="'+f['filename'].replace('"','')+'"'); self.end_headers(); self.wfile.write(f['data']); return
        if path.startswith('/api/files/'):
            f=q('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(path.split('/')[3],),True); return self.sendj(200,{'file':dict(f)}) if f else self.sendj(404,{})
        if path=='/api/search':
            term=parse_qs(p.query).get('q',[''])[0]
            rows=q('SELECT m.* FROM messages m JOIN channel_members cm ON cm.channel_id=m.channel_id WHERE cm.user_id=? AND m.body LIKE ? AND m.deleted=0 ORDER BY m.id DESC',(u['id'],f'%{term}%'))
            return self.sendj(200,{'results':[msgobj(x) for x in rows],'next_cursor':None})
        return self.sendj(404,{})
    def do_POST(self):
        p=urlparse(self.path); path=p.path; b=self.json() if not self.headers.get('Content-Type','').startswith('multipart') else {}; u=auth(self.headers)
        if path=='/api/auth/register':
            if not re.fullmatch(r'[A-Za-z0-9_]+',b.get('username','')) or len(b.get('password',''))<8:return self.sendj(400,{'error':'invalid'})
            try: uid=exe('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(b['username'],hashlib.sha256(b['password'].encode()).hexdigest(),b.get('display_name') or b['username']))
            except sqlite3.IntegrityError:return self.sendj(409,{'error':'exists'})
            t=secrets.token_urlsafe(24); exe('INSERT INTO tokens VALUES(?,?)',(t,uid)); return self.sendj(201,{'user':userobj(q('SELECT * FROM users WHERE id=?',(uid,),True)),'token':t})
        if path=='/api/auth/login':
            r=q('SELECT * FROM users WHERE username=? AND password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest()),True)
            if not r:return self.sendj(401,{'error':'invalid'})
            t=secrets.token_urlsafe(24);exe('INSERT INTO tokens VALUES(?,?)',(t,r['id']));return self.sendj(200,{'user':userobj(r),'token':t})
        if not u:return self.sendj(401,{})
        if path=='/api/files':
            env={'REQUEST_METHOD':'POST','CONTENT_TYPE':self.headers.get('Content-Type',''),'CONTENT_LENGTH':self.headers.get('Content-Length','0')}
            form=cgi.FieldStorage(fp=self.rfile,headers=self.headers,environ=env)
            part=form['file'] if 'file' in form else None
            if part is None or not getattr(part,'filename',None):return self.sendj(400,{'error':'file required'})
            data=part.file.read()
            if len(data)>10*1024*1024:return self.sendj(413,{})
            fid=exe('INSERT INTO files(uploader_id,filename,content_type,size,created_at,data) VALUES(?,?,?,?,?,?)',(u['id'],part.filename or 'file',part.type or 'application/octet-stream',len(data),now(),data))
            return self.sendj(201,{'file':dict(q('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(fid,),True))})
        if path=='/api/workspaces':
            try: wid=exe('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(b['slug'],b['name'],u['id']))
            except: return self.sendj(409,{})
            exe('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner')); cid=exe('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general'));exe('INSERT INTO channel_members VALUES(?,?)',(cid,u['id']));return self.sendj(201,{'workspace':wsobj(q('SELECT * FROM workspaces WHERE id=?',(wid,),True)),'general_channel':chobj(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
        if path.startswith('/api/workspaces/') and path.endswith('/groups'):
            slug=path.split('/')[3]; w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True)
            if not w:return self.sendj(404,{})
            if not q('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True):return self.sendj(403,{})
            handle=b.get('handle','').lstrip('@')
            gid=exe('INSERT INTO groups_(workspace_id,handle,name,creator_id,user_ids) VALUES(?,?,?,?,?)',(w['id'],handle,b.get('name',handle),u['id'],json.dumps(b.get('user_ids',[]))))
            return self.sendj(201,{'group':{'id':gid,'handle':handle,'name':b.get('name',handle),'member_user_ids':b.get('user_ids',[])}})
        if path.startswith('/api/workspaces/') and path.endswith('/invitations'):
            slug=path.split('/')[3]; w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True)
            me=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True) if w else None
            if not w:return self.sendj(404,{})
            if not me or me['role'] not in ('owner','admin'):return self.sendj(403,{})
            code=secrets.token_urlsafe(12); target=b.get('invited_user_id'); expires=int(time.time())+int(b.get('expires_in_seconds',86400)); maxuses=int(b.get('max_uses',1))
            exe('INSERT INTO invitations VALUES(?,?,?,?,?,0)',(code,w['id'],target,expires,maxuses))
            return self.sendj(201,{'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':target,'max_uses':maxuses}})
        if path.startswith('/api/workspaces/') and path.endswith('/channels'):
            slug=path.split('/')[3]; w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True)
            if not w:return self.sendj(404,{})
            mem=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
            if not mem:return self.sendj(403,{})
            if b.get('is_private') and mem['role'] not in ('owner','admin'):return self.sendj(403,{})
            if len(b.get('topic',''))>250:return self.sendj(400,{})
            if q('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],b.get('name')),True):return self.sendj(409,{})
            try: cid=exe('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],b['name'],int(bool(b.get('is_private'))),b.get('topic','')))
            except:return self.sendj(409,{})
            exe('INSERT INTO channel_members VALUES(?,?)',(cid,u['id']));return self.sendj(201,{'channel':chobj(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
        if path.startswith('/api/invitations/') and path.endswith('/accept'):
            code=path.split('/')[3]; inv=q('SELECT * FROM invitations WHERE code=?',(code,),True)
            if not inv or inv['expires']<int(time.time()) or inv['uses']>=inv['max_uses'] or (inv['invited_user_id'] and inv['invited_user_id']!=u['id']): return self.sendj(404,{})
            exe('UPDATE invitations SET uses=uses+1 WHERE code=?',(code,)); exe('INSERT OR IGNORE INTO members VALUES(?,?,?)',(inv['workspace_id'],u['id'],'member'))
            return self.sendj(200,{'workspace':wsobj(q('SELECT * FROM workspaces WHERE id=?',(inv['workspace_id'],),True))})
        if path.startswith('/api/channels/') and path.endswith('/archive'):
            cid=int(path.split('/')[3]); ch=q('SELECT * FROM channels WHERE id=?',(cid,),True)
            if not ch:return self.sendj(404,{})
            w=q('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],),True)
            if w['owner_id']!=u['id']:return self.sendj(403,{})
            exe('UPDATE channels SET is_archived=1 WHERE id=?',(cid,))
            return self.sendj(200,{'channel':chobj(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
        if path.startswith('/api/channels/') and path.endswith('/leave'):
            cid=int(path.split('/')[3])
            exe('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id']))
            return self.sendj(200,{'channel':chobj(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
        if path.startswith('/api/channels/') and path.endswith('/read'):
            cid=int(path.split('/')[3]); val=int(b.get('last_read_event_id',0))
            old=q('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid),True)
            val=max(val,old['last_read_event_id'] if old else 0)
            exe('INSERT OR REPLACE INTO reads VALUES(?,?,?)',(u['id'],cid,val))
            return self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':val,'unread_count':0,'mention_count':0}})
        if path.startswith('/api/channels/') and path.endswith('/join'):
            cid=int(path.split('/')[3]); ch=q('SELECT * FROM channels WHERE id=?',(cid,),True)
            if not ch:return self.sendj(404,{})
            wm=q('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],),True)
            member=q('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],u['id']),True)
            if ch['is_private'] and not q('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id']),True): return self.sendj(403,{})
            if wm and wm['join_mode']=='invite_only' and not member:return self.sendj(403,{})
            exe('INSERT OR IGNORE INTO members VALUES(?,?,?)',(ch['workspace_id'],u['id'],'member'));exe('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(cid,u['id']));event(cid,'member.joined');return self.sendj(200,{'channel':chobj(ch)})
        if path.startswith('/api/channels/') and path.endswith('/messages'):
            cid=int(path.split('/')[3]);ch=q('SELECT * FROM channels WHERE id=?',(cid,),True)
            if not ch:return self.sendj(404,{})
            if ch['is_archived']:return self.sendj(423,{'error':'archived'})
            if not b.get('body','').strip():return self.sendj(400,{'error':'empty'})
            body=b['body']
            if body.startswith('/shrug'):
                body=body[6:].strip()+' ¯\\_(ツ)_/¯'
            elif body.startswith('/topic '):
                topic=body[7:].strip()
                if len(topic)>250:return self.sendj(400,{})
                exe('UPDATE channels SET topic=? WHERE id=?',(topic,cid))
                return self.sendj(201,{'message':None,'channel':chobj(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
            elif body.startswith('/') and not body.startswith('/me ') and not body.startswith('//'):
                return self.sendj(400,{'error':'unknown command'})
            mid=exe('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,u['id'],body,b.get('parent_id'),now())); kind='message.reply' if b.get('parent_id') else 'message.created'; eid=event(cid,kind,mid);return self.sendj(201,{'message':msgobj(q('SELECT * FROM messages WHERE id=?',(mid,),True))})
        if path.startswith('/api/messages/') and path.endswith('/pin'):
            mid=int(path.split('/')[3]);exe('INSERT OR REPLACE INTO pins VALUES(?,?,?)',(mid,u['id'],now()));return self.sendj(200,{'pin':{'message_id':mid,'pinned_by':u['id'],'pinned_at':now()}})
        if path.startswith('/api/messages/') and path.endswith('/reactions'):
            mid=int(path.split('/')[3]); emoji=b.get('emoji','')
            if not emoji:return self.sendj(400,{'error':'emoji required'})
            exe('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(mid,u['id'],emoji))
            r=q('SELECT emoji,COUNT(*) count,GROUP_CONCAT(user_id) users FROM reactions WHERE message_id=? GROUP BY emoji',(mid,))
            return self.sendj(200,{'reactions':[{'emoji':z['emoji'],'count':z['count'],'user_ids':[int(a) for a in z['users'].split(',')]} for z in r]})
        if path.startswith('/api/workspaces/') and '/groups/' in path:
            bits=path.split('/'); slug=bits[3]; handle=bits[5]; w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True)
            g=q('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],handle),True) if w else None
            if not w or not g:return self.sendj(404,{})
            me=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
            if not me or (g['creator_id']!=u['id'] and me['role']!='owner'):return self.sendj(403,{})
            exe('UPDATE groups_ SET name=?,user_ids=? WHERE id=?',(b.get('name',g['name']),json.dumps(b.get('user_ids',json.loads(g['user_ids']))),g['id']))
            z=q('SELECT * FROM groups_ WHERE id=?',(g['id'],),True)
            return self.sendj(200,{'group':{'id':z['id'],'handle':z['handle'],'name':z['name'],'member_user_ids':json.loads(z['user_ids'])}})
        if path=='/api/dms':
            other=int(b['user_id']); old=q('SELECT c.id FROM channels c JOIN channel_members a ON a.channel_id=c.id JOIN channel_members d ON d.channel_id=c.id WHERE c.is_dm=1 AND a.user_id=? AND d.user_id=?',(u['id'],other),True)
            if old:return self.sendj(200,{'channel_id':old['id']})
            cid=exe('INSERT INTO channels(name,is_dm) VALUES(?,1)',('dm',));exe('INSERT INTO channel_members VALUES(?,?)',(cid,u['id']));exe('INSERT INTO channel_members VALUES(?,?)',(cid,other));return self.sendj(200,{'channel_id':cid})
        return self.sendj(404,{})
    def do_PATCH(self):
        p=urlparse(self.path);u=auth(self.headers)
        if not u:return self.sendj(401,{})
        b=self.json()
        if p.path=='/api/users/me':
            if 'timezone' in b and (not isinstance(b['timezone'],str) or b['timezone'] not in ('UTC','GMT','America/New_York','America/Chicago','America/Denver','America/Los_Angeles','Europe/London','Europe/Paris','Asia/Tokyo','Australia/Sydney')):
                return self.sendj(400,{'error':'invalid timezone'})
            vals={k:b[k] for k in ('display_name','timezone','avatar_url','status_text','status_emoji') if k in b}
            if any(len(str(v))>250 for v in vals.values()): return self.sendj(400,{'error':'field too long'})
            if vals: exe('UPDATE users SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',tuple(vals.values())+(u['id'],))
            return self.sendj(200,{'user':userobj(q('SELECT * FROM users WHERE id=?',(u['id'],),True))})
        if p.path.startswith('/api/workspaces/') and '/members/' in p.path:
            bits=p.path.split('/'); slug=bits[3]; uid=int(bits[5]); w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True)
            me=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True) if w else None
            if not w or not me or me['role'] not in ('owner','admin'): return self.sendj(403,{})
            current=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid),True)
            if current and current['role']=='owner': return self.sendj(403,{})
            role=b.get('role')
            if role not in ('admin','member','guest'): return self.sendj(400,{'error':'invalid role'})
            exe('INSERT OR REPLACE INTO members VALUES(?,?,?)',(w['id'],uid,role))
            return self.sendj(200,{'member':dict(q('SELECT user_id,role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid),True))})
        if p.path.startswith('/api/workspaces/'):
            slug=p.path.split('/')[3]; w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True)
            me=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True) if w else None
            if not w or not me or me['role'] not in ('owner','admin'): return self.sendj(403,{})
            vals={k:b[k] for k in ('name','join_mode') if k in b}
            if 'join_mode' in vals and vals['join_mode'] not in ('open','invite_only'): return self.sendj(400,{})
            if vals: exe('UPDATE workspaces SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',tuple(vals.values())+(w['id'],))
            return self.sendj(200,{'workspace':wsobj(q('SELECT * FROM workspaces WHERE id=?',(w['id'],),True))})
        if p.path.startswith('/api/messages/'):
            mid=int(p.path.split('/')[3]);r=q('SELECT * FROM messages WHERE id=?',(mid,),True)
            if not r:return self.sendj(404,{})
            if r['author_id']!=u['id']:return self.sendj(403,{})
            exe('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b.get('body',''),now(),mid));return self.sendj(200,{'message':msgobj(q('SELECT * FROM messages WHERE id=?',(mid,),True))})
        if p.path.startswith('/api/channels/') and p.path.endswith('/read'):
            cid=int(p.path.split('/')[3]); val=int(b.get('last_read_event_id',0)); old=q('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid),True)
            val=max(val,old['last_read_event_id'] if old else 0); exe('INSERT OR REPLACE INTO reads VALUES(?,?,?)',(u['id'],cid,val))
            return self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':val,'unread_count':0,'mention_count':0}})
        if p.path.startswith('/api/channels/') and p.path.endswith('/archive'):
            cid=int(p.path.split('/')[3]);exe('UPDATE channels SET is_archived=1 WHERE id=?',(cid,));return self.sendj(200,{'channel':chobj(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
        if p.path.startswith('/api/channels/'):
            cid=int(p.path.split('/')[3])
            if len(b.get('topic',''))>250:return self.sendj(400,{})
            exe('UPDATE channels SET topic=? WHERE id=?',(b.get('topic',''),cid));return self.sendj(200,{'channel':chobj(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
        return self.sendj(404,{})
    def do_DELETE(self):
        p=urlparse(self.path);u=auth(self.headers)
        if not u:return self.sendj(401,{})
        if p.path.startswith('/api/messages/') and p.path.endswith('/pin'):
            exe('DELETE FROM pins WHERE message_id=?',(int(p.path.split('/')[3]),));return self.sendj(200,{'unpinned':True})
        if '/reactions/' in p.path:
            bits=p.path.split('/'); mid=int(bits[3]); emoji=unquote(bits[5])
            exe('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],emoji))
            r=q('SELECT emoji,COUNT(*) count,GROUP_CONCAT(user_id) users FROM reactions WHERE message_id=? GROUP BY emoji',(mid,))
            return self.sendj(200,{'reactions':[{'emoji':z['emoji'],'count':z['count'],'user_ids':[int(a) for a in z['users'].split(',')]} for z in r]})
        if p.path.startswith('/api/workspaces/') and '/groups/' in p.path:
            bits=p.path.split('/'); w=q('SELECT * FROM workspaces WHERE slug=?',(bits[3],),True)
            if w: exe('DELETE FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],bits[5]))
            return self.sendj(200,{'deleted':True})
        if p.path.startswith('/api/messages/'):
            exe('UPDATE messages SET deleted=1 WHERE id=?',(int(p.path.split('/')[3]),));return self.sendj(200,{'deleted':True})
        return self.sendj(404,{})
    def html(self):
        self.send_response(200);self.send_header('Content-Type','text/html');self.end_headers();self.wfile.write(HTML.encode())
HTML='''<!doctype html><html><head><meta name="viewport" content="width=device-width"><title>Huddle</title><style>*{box-sizing:border-box}body{margin:0;font:14px Arial;color:#222}button{border:0;padding:10px 14px;border-radius:4px;color:#fff}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}.app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:28px;max-width:900px}.row{padding:12px;border-bottom:1px solid #ddd}.muted{color:#777}input,textarea{padding:10px;margin:5px;width:90%}#messages{height:65vh;overflow:auto}.hidden{display:none}</style></head><body><div id="root"></div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),user=null,channels=[],cur=null;
async function api(path,opt={}){opt.headers={...(opt.headers||{}),'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})};let r=await fetch(A+path,opt);let x=await r.json();if(!r.ok)throw Error(x.error||'Request failed');return x}
function render(){document.getElementById('root').innerHTML=token?`<div class=app><aside class=side><h2>Huddle</h2><div data-testid=current-user>${user?.display_name||''}</div><button data-testid=logout-btn data-button-role=danger onclick="logout()">Logout</button><h3>Channels</h3><div data-testid=channel-list id=cl></div><button data-testid=new-channel-btn data-button-role=secondary onclick="newch()">New channel</button></aside><main class=main><h2 data-testid=workspace-header>Workspace</h2><h3 data-testid=channel-title># ${cur?.name||'Select a channel'}</h3><div data-testid=channel-topic class=muted>${cur?.topic||''}</div><div id=messages data-testid=message-list></div><form onsubmit="send(event)"><input id=mi data-testid=message-input placeholder="Message"><button class=primary data-testid=send-btn data-button-role=primary>Send</button></form></main></div>`:`<main class=main><h1>Huddle</h1><form id=af data-testid=auth-form onsubmit="login(event)"><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button class=primary data-testid=auth-submit data-button-role=primary>Sign in / Sign up</button><div id=err></div></form></main>`;if(token)load()}
async function login(e){e.preventDefault();let f=new FormData(e.target),o=Object.fromEntries(f);try{let x;try{x=await api('/auth/login',{method:'POST',body:JSON.stringify({username:o.username,password:o.password})})}catch(_){x=await api('/auth/register',{method:'POST',body:JSON.stringify(o)})}token=x.token;localStorage.setItem('huddle.token',token);user=x.user;render()}catch(x){document.getElementById('err').textContent=x.message}}
function logout(){token=null;localStorage.removeItem('huddle.token');render()}
async function load(){user=user|| (await api('/auth/me')).user;let x=await api('/workspaces');if(!x.workspaces.length){let w=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:'main',name:'Main workspace'})});channels=[w.general_channel];}else{let w=await api('/workspaces/'+x.workspaces[0].slug);channels=w.channels}document.getElementById('cl').innerHTML=channels.map(c=>`<div class=row data-testid=channel-entry data-channel-id="${c.id}" data-channel-name="${c.name}" onclick="sel(${c.id})"># ${c.name}</div>`).join('');if(!cur)sel(channels[0]?.id)}
async function sel(id){cur=channels.find(x=>x.id==id);render();let x=await api('/channels/'+id+'/messages');document.getElementById('messages').innerHTML=x.messages.reverse().map(m=>`<div class=row data-testid=message><b>${m.author.display_name}</b> <span class=muted>${new Date(m.created_at).toLocaleString()}</span><div data-testid=message-body>${m.body}</div><small>${m.reply_count} replies</small></div>`).join('')||'<div class=muted>Be the first to send a message.</div>'}
async function send(e){e.preventDefault();let i=document.getElementById('mi');if(!i.value.trim())return;await api('/channels/'+cur.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';sel(cur.id)}
async function newch(){let n=prompt('Channel name');if(n){try{let x=await api('/workspaces/main/channels',{method:'POST',body:JSON.stringify({name:n})});channels.push(x.channel);render()}catch(e){alert(e.message)}}}
render();
</script></body></html>'''
def run_http(port):
    ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
def irc():
    s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
    while True:
        c,_=s.accept();threading.Thread(target=ircclient,args=(c,),daemon=True).start()
def ircclient(c):
    nick='guest'
    eol=bytes([13,10])
    try:
        f=c.makefile('rwb')
        while True:
            line=f.readline()
            if not line:
                break
            x=line.decode(errors='ignore').strip()
            parts=x.split(' ',2)
            cmd=parts[0].upper()
            if cmd=='NICK' and len(parts)>1:
                nick=parts[1]
            elif cmd=='PING':
                f.write(b':huddle PONG :huddle'+eol)
                f.flush()
            elif cmd=='PASS':
                pass
            elif cmd in ('USER','NICK'):
                text=':huddle 001 '+nick+' :Welcome'+chr(13)+chr(10)
                text+=':huddle 002 '+nick+' :Your host'+chr(13)+chr(10)
                text+=':huddle 003 '+nick+' :Created'+chr(13)+chr(10)
                text+=':huddle 004 '+nick+' huddle'+chr(13)+chr(10)
                text+=':huddle 005 '+nick+' CHANTYPES=#'+chr(13)+chr(10)
                text+=':huddle 422 '+nick+' :No MOTD'+chr(13)+chr(10)
                f.write(text.encode())
                f.flush()
            elif cmd=='QUIT':
                break
    finally:
        c.close()
if __name__=='__main__':
    if os.getenv('IRC')=='1':
        irc()
    else:
        run_http(int(os.getenv('PORT','8000')))
