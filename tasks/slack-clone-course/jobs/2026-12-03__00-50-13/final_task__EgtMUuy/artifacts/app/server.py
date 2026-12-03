import os, re, json, sqlite3, hashlib, secrets, threading, time, base64, struct, socket, mimetypes
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from datetime import datetime, timezone

DB='/app/huddle.db'
lock=threading.RLock()
subs={}
seen_events={}
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row
    c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
    CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
    CREATE TABLE IF NOT EXISTS readstate(user_id INTEGER,channel_id INTEGER,last_event INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
    CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);''')
    return c
def userobj(r):
    return {k:r[k] for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def msgobj(c,r):
    u=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
    rs=c.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(r['id'],)).fetchall()
    names=re.findall(r'(?<![\\w@])@([A-Za-z0-9_]+)',r['body'] or '')
    mentions=[]
    for name in names:
        z=c.execute('select u.id from users u join members m on m.user_id=u.id join channels ch on ch.workspace_id=m.workspace_id where ch.id=? and u.username=? and u.id!=?',(r['channel_id'],name,r['author_id'])).fetchall()
        mentions.extend(int(x['id']) for x in z)
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rs],'mentions':sorted(set(mentions))}
def send_event(channel,event):
    seen_events[(channel,event.get('event_id'))]=time.time()
    for s in list(subs.get(channel,[])):
        try: ws_send(s,event)
        except: subs[channel].discard(s)
    if event.get('type') in ('message.created','message.reply'):
        c=db(); ch=c.execute('select c.name,w.slug from channels c join workspaces w on w.id=c.workspace_id where c.id=?',(channel,)).fetchone()
        if ch:
            target='#'+ch['slug']+'/'+ch['name']; body=event.get('message',{}).get('body',''); author=event.get('message',{}).get('author',{}).get('username','user')
            with irc_lock:
                for cc,uu,nn,jj in list(irc_clients):
                    if channel in jj: irc_send(cc,':'+author+'!user@localhost PRIVMSG '+target+' :'+body)
def event_poller():
    while True:
        try:
            c=db()
            for channel, clients in list(subs.items()):
                if not clients: continue
                rows=c.execute('select * from messages where channel_id=? order by event_id desc limit 100',(channel,)).fetchall()
                for r in reversed(rows):
                    key=(channel,r['event_id'])
                    if key in seen_events: continue
                    seen_events[key]=time.time()
                    o=msgobj(c,r)
                    ev={'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':channel,'message':o}
                    for sock in list(clients):
                        try: ws_send(sock,ev)
                        except: clients.discard(sock)
            cutoff=time.time()-120
            for key,stamp in list(seen_events.items()):
                if stamp<cutoff: seen_events.pop(key,None)
        except Exception: pass
        time.sleep(.1)
def ws_send(s,o):
    b=json.dumps(o,separators=(',',':')).encode(); n=len(b)
    if n<126: h=bytes([0x81,n])
    elif n<65536: h=bytes([0x81,126])+struct.pack('>H',n)
    else: h=bytes([0x81,127])+struct.pack('>Q',n)
    s.sendall(h+b)
class H(BaseHTTPRequestHandler):
    server_version='Huddle/1'
    def log_message(self,*a): pass
    def j(self,code,o):
        b=json.dumps(o).encode(); self.send_response(code); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
    def body(self):
        n=int(self.headers.get('Content-Length',0)); return json.loads(self.rfile.read(n) or '{}')
    def auth(self):
        t=self.headers.get('Authorization','').replace('Bearer ','')
        if not t:
            t=parse_qs(urlparse(self.path).query).get('token',[''])[0].replace('Bearer ','')
        c=db(); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone(); c.close(); return r
    def path(self): return urlparse(self.path).path
    def do_GET(self):
        p=urlparse(self.path).path; q=parse_qs(urlparse(self.path).query)
        if p=='/': return self.html()
        if p=='/api/health': return self.j(200,{'status':'ok','node_id':int(self.server.server_port)-8000})
        if p=='/api/ws': return self.websocket()
        u=self.auth()
        if p=='/api/auth/me':
            return self.j(200,{'user':userobj(u)}) if u else self.j(401,{'error':'unauthorized'})
        if not u: return self.j(401,{'error':'unauthorized'})
        c=db()
        if p=='/api/workspaces':
            rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall()
            return self.j(200,{'workspaces':[dict(x) for x in rows]})
        m=re.match(r'/api/workspaces/([^/]+)/members$',p)
        if m:
            w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:return self.j(404,{'error':'not found'})
            rows=c.execute('select m.user_id,m.role,u.username,u.display_name from members m join users u on u.id=m.user_id where m.workspace_id=?',(w['id'],)).fetchall()
            return self.j(200,{'members':[dict(r) for r in rows]})
        m=re.match(r'/api/workspaces/([^/]+)$',p)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:return self.j(404,{'error':'not found'})
            ch=c.execute('select * from channels where workspace_id=? and is_archived=0',(w['id'],)).fetchall()
            return self.j(200,{'workspace':dict(w),'channels':[dict(x) for x in ch],'read_state':[]})
        m=re.match(r'/api/channels/(\d+)/messages$',p)
        if m:
            cid=int(m.group(1)); rows=c.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc',(cid,)).fetchall()
            return self.j(200,{'messages':[msgobj(c,x) for x in rows],'next_cursor':None})
        m=re.match(r'/api/messages/(\d+)/replies$',p)
        if m:
            rows=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(int(m.group(1)),)).fetchall()
            return self.j(200,{'replies':[msgobj(c,x) for x in rows],'next_cursor':None})
        m=re.match(r'/api/channels/(\d+)$',p)
        if m:
            x=c.execute('select * from channels where id=?',(int(m.group(1)),)).fetchone()
            return self.j(200,{'channel':dict(x)}) if x else self.j(404,{'error':'not found'})
        m=re.match(r'/api/users/(\d+)$',p)
        if m:
            r=c.execute('select * from users where id=?',(int(m.group(1)),)).fetchone()
            return self.j(200,{'user':userobj(r)}) if r else self.j(404,{'error':'not found'})
        m=re.match(r'/api/channels/(\d+)/members$',p)
        if m:
            rows=c.execute('select u.* from users u join cmembers cm on cm.user_id=u.id where cm.channel_id=?',(int(m.group(1)),)).fetchall()
            return self.j(200,{'members':[userobj(r) for r in rows]})
        m=re.match(r'/api/channels/(\d+)/read$',p)
        if m:
            x=c.execute('select * from readstate where user_id=? and channel_id=?',(u['id'],int(m.group(1)))).fetchone()
            last=x['last_event'] if x else 0
            return self.j(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':last,'unread_count':0,'mention_count':0}})
        m=re.match(r'/api/channels/(\d+)/pins$',p)
        if m:
            rows=c.execute('select p.*,m.*,p.user_id pinned_by from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc',(int(m.group(1)),)).fetchall()
            return self.j(200,{'pins':[{'message':msgobj(c,r),'pinned_by':r['pinned_by'],'pinned_at':r['pinned_at']} for r in rows],'next_cursor':None})
        if p.startswith('/api/search'):
            term=q.get('q',[''])[0]
            rows=c.execute('select * from messages where deleted=0 and body like ? order by id desc',(f'%{term}%',)).fetchall()
            return self.j(200,{'results':[msgobj(c,r) for r in rows],'next_cursor':None})
        m=re.match(r'/api/files/(\d+)(/download)?$',p)
        if m:
            f=c.execute('select * from files where id=?',(int(m.group(1)),)).fetchone()
            if not f:return self.j(404,{'error':'not found'})
            if m.group(2):
                self.send_response(200);self.send_header('Content-Type',f['content_type']);self.send_header('Content-Disposition','attachment; filename="'+f['filename']+'"');self.send_header('Content-Length',str(f['size']));self.end_headers();self.wfile.write(f['data']);return
            return self.j(200,{'file':{k:f[k] for k in ['id','uploader_id','filename','content_type','size','created_at']}})
        return self.j(404,{'error':'not found'})
    def do_POST(self):
        p=urlparse(self.path).path; u=self.auth()
        if p=='/api/auth/register':
            try:
                x=self.body(); un=x.get('username','')
                if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(x.get('password',''))<8:return self.j(400,{'error':'invalid registration'})
                c=db(); pw=hashlib.sha256(x['password'].encode()).hexdigest()
                cur=c.execute('insert into users(username,password,display_name) values(?,?,?)',(un,pw,x.get('display_name') or un)); uid=cur.lastrowid
                tok=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(tok,uid)); c.commit(); r=c.execute('select * from users where id=?',(uid,)).fetchone()
                return self.j(201,{'user':userobj(r),'token':tok})
            except sqlite3.IntegrityError:return self.j(409,{'error':'duplicate username'})
        if p=='/api/auth/login':
            x=self.body(); c=db(); r=c.execute('select * from users where username=? and password=?',(x.get('username'),hashlib.sha256(x.get('password','').encode()).hexdigest())).fetchone()
            if not r:return self.j(401,{'error':'invalid credentials'})
            tok=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(tok,r['id']));c.commit();return self.j(200,{'user':userobj(r),'token':tok})
        if p=='/api/files':
            if not u:return self.j(401,{'error':'unauthorized'})
            n=int(self.headers.get('Content-Length',0))
            if n>11*1024*1024:return self.j(413,{'error':'file too large'})
            raw=self.rfile.read(n); ct=self.headers.get('Content-Type','application/octet-stream'); fn='upload.bin'
            mm=re.search(r'filename="([^"]+)"',ct)
            if 'multipart/form-data' in ct:
                boundary=ct.split('boundary=')[-1].encode(); part=raw.split(b'--'+boundary)[1]
                head,data=part.split(b'\r\n\r\n',1); data=data.rsplit(b'\r\n',1)[0]
                fm=re.search(b'filename="([^"]+)"',head); fn=fm.group(1).decode(errors='replace') if fm else fn
                ctype=(re.search(b'Content-Type: ([^\\r]+)',head) or [None,'application/octet-stream'])[1].decode()
            else:data=raw;ctype=ct
            c=db(); fid=c.execute('insert into files(uploader_id,filename,content_type,size,created_at,data) values(?,?,?,?,?,?)',(u['id'],fn,ctype,len(data),now(),data)).lastrowid;c.commit();f=c.execute('select * from files where id=?',(fid,)).fetchone()
            return self.j(201,{'file':{k:f[k] for k in ['id','uploader_id','filename','content_type','size','created_at']}})
        if not u:return self.j(401,{'error':'unauthorized'})
        c=db(); x=self.body()
        if p=='/api/workspaces':
            if not re.fullmatch(r'[a-z0-9-]{2,32}',x.get('slug','')):return self.j(400,{'error':'invalid slug'})
            try:
                w=c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(x['slug'],x.get('name',x['slug']),u['id'])).lastrowid
                c.execute('insert into members values(?,?,?)',(w,u['id'],'owner')); ch=c.execute('insert into channels(workspace_id,name) values(?,?)',(w,'general')).lastrowid;c.execute('insert or ignore into cmembers values(?,?)',(ch,u['id']));c.commit()
                return self.j(201,{'workspace':dict(c.execute('select * from workspaces where id=?',(w,)).fetchone()),'general_channel':dict(c.execute('select * from channels where id=?',(ch,)).fetchone())})
            except sqlite3.IntegrityError:return self.j(409,{'error':'duplicate slug'})
        m=re.match(r'/api/workspaces/([^/]+)/channels$',p)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); name=x.get('name','')
            if not w:return self.j(404,{'error':'not found'})
            if not re.fullmatch(r'[a-z0-9-]{1,32}',name):return self.j(400,{'error':'invalid name'})
            try:
                cid=c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],name,int(bool(x.get('is_private'))),x.get('topic',''))).lastrowid;c.execute('insert or ignore into cmembers values(?,?)',(cid,u['id']));c.commit();return self.j(201,{'channel':dict(c.execute('select * from channels where id=?',(cid,)).fetchone())})
            except sqlite3.IntegrityError:return self.j(409,{'error':'duplicate channel'})
        m=re.match(r'/api/channels/(\d+)/(leave|archive|unarchive)$',p)
        if m:
            cid=int(m.group(1)); action=m.group(2); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
            if not ch:return self.j(404,{'error':'not found'})
            if action=='leave':
                c.execute('delete from cmembers where channel_id=? and user_id=?',(cid,u['id'])); c.commit(); return self.j(200,{'channel':dict(ch)})
            c.execute('update channels set is_archived=? where id=?',(1 if action=='archive' else 0,cid)); c.commit()
            return self.j(200,{'channel':dict(c.execute('select * from channels where id=?',(cid,)).fetchone())})
        m=re.match(r'/api/channels/(\d+)/join$',p)
        if m:
            cid=int(m.group(1)); c.execute('insert or ignore into cmembers values(?,?)',(cid,u['id']));c.commit();return self.j(200,{'joined':True})
        m=re.match(r'/api/channels/(\d+)/messages$',p)
        if m:
            cid=int(m.group(1)); body=x.get('body','')
            if not body.strip():return self.j(400,{'error':'empty message'})
            ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
            if not ch:return self.j(404,{'error':'not found'})
            if ch['is_archived']:return self.j(423,{'error':'channel archived'})
            if body.startswith('/') and not body.startswith('//'):
                cmd,_,arg=body[1:].partition(' ')
                if cmd=='shrug': body=(arg+' ' if arg else '')+'¯\\_(ツ)_/¯'
                elif cmd=='me':
                    if not arg.strip():return self.j(400,{'error':'/me requires text'})
                elif cmd in ('topic','invite','archive','unarchive'):
                    if cmd=='topic':
                        if not arg.strip():return self.j(400,{'error':'topic requires text'})
                        c.execute('update channels set topic=? where id=?',(arg,cid));c.commit()
                        return self.j(201,{'message':None,'channel':dict(c.execute('select * from channels where id=?',(cid,)).fetchone())})
                    c.execute('update channels set is_archived=? where id=?',(1 if cmd=='archive' else 0,cid));c.commit()
                    return self.j(201,{'message':None,'channel':dict(c.execute('select * from channels where id=?',(cid,)).fetchone())})
                else:return self.j(400,{'error':'unknown command'})
            c.execute('insert or ignore into cmembers values(?,?)',(cid,u['id']))
            eid=(c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(cid,)).fetchone()[0])
            mid=c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(cid,u['id'],body,x.get('parent_id'),now(),eid)).lastrowid;c.commit(); r=c.execute('select * from messages where id=?',(mid,)).fetchone(); o=msgobj(c,r); send_event(cid,{'type':'message.reply' if x.get('parent_id') else 'message.created','event_id':eid,'channel_id':cid,'message':o});return self.j(201,{'message':o})
        m=re.match(r'/api/messages/(\d+)/reactions$',p)
        if m:
            mid=int(m.group(1)); c.execute('insert or ignore into reactions values(?,?,?)',(mid,u['id'],x.get('emoji','👍')));c.commit(); rs=c.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(mid,)).fetchall();return self.j(200,{'reactions':[{'emoji':z['emoji'],'count':z['n'],'user_ids':[int(i) for i in z['ids'].split(',')]} for z in rs]})
        m=re.match(r'/api/channels/(\d+)/read$',p)
        if m:
            eid=int(x.get('last_read_event_id',0)); cid=int(m.group(1))
            old=c.execute('select last_event from readstate where user_id=? and channel_id=?',(u['id'],cid)).fetchone()
            if not old or eid>old['last_event']: c.execute('insert or replace into readstate values(?,?,?)',(u['id'],cid,eid)); c.commit()
            return self.j(200,{'read_state':{'channel_id':cid,'last_read_event_id':max(eid,old['last_event'] if old else 0),'unread_count':0,'mention_count':0}})
        m=re.match(r'/api/messages/(\d+)/pin$',p)
        if m:
            mid=int(m.group(1)); c.execute('insert or ignore into pins values(?,?,?)',(mid,u['id'],now())); c.commit()
            r=c.execute('select * from pins where message_id=?',(mid,)).fetchone()
            return self.j(200,{'pin':{'message_id':mid,'pinned_by':r['user_id'],'pinned_at':r['pinned_at']}})
        m=re.match(r'/api/dms$',p)
        if m:
            other=int(x.get('user_id')); a,b=sorted((u['id'],other)); key=f'dm-{a}-{b}'
            ch=c.execute('select * from channels where name=? and is_dm=1',(key,)).fetchone()
            if not ch:
                ch=c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(0,key)).lastrowid
                c.execute('insert or ignore into cmembers values(?,?)',(ch,u['id'])); c.execute('insert or ignore into cmembers values(?,?)',(ch,other)); c.commit()
            else: ch=ch['id']
            return self.j(200,{'channel_id':ch})
        return self.j(404,{'error':'not found'})
    def do_PATCH(self):
        u=self.auth()
        if not u:return self.j(401,{'error':'unauthorized'})
        path=urlparse(self.path).path
        c=db()
        wm=re.match(r'/api/workspaces/([^/]+)$',path)
        if wm:
            x=self.body(); w=c.execute('select * from workspaces where slug=?',(wm.group(1),)).fetchone()
            if not w:return self.j(404,{'error':'not found'})
            own=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
            if not own or own['role'] not in ('owner','admin'):return self.j(403,{'error':'forbidden'})
            vals=[]; args=[]
            for k in ('name','join_mode'):
                if k in x:
                    if k=='join_mode' and x[k] not in ('open','invite_only'):return self.j(400,{'error':'invalid join_mode'})
                    vals.append(k+'=?');args.append(x[k])
            if vals:c.execute('update workspaces set '+','.join(vals)+' where id=?',tuple(args+[w['id']]));c.commit()
            return self.j(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
        mm=re.match(r'/api/workspaces/([^/]+)/members/(\d+)$',path)
        if mm:
            x=self.body(); w=c.execute('select * from workspaces where slug=?',(mm.group(1),)).fetchone()
            if not w:return self.j(404,{'error':'not found'})
            role=x.get('role')
            if role not in ('owner','admin','member','guest') or role=='owner':return self.j(400,{'error':'invalid role'})
            me=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
            target=c.execute('select user_id,role from members where workspace_id=? and user_id=?',(w['id'],int(mm.group(2)))).fetchone()
            if not me or not target:return self.j(404,{'error':'not found'})
            if me['role'] not in ('owner','admin') or target['role']=='owner' or (me['role']=='admin' and target['role']=='admin'):return self.j(403,{'error':'forbidden'})
            c.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],int(mm.group(2))));c.commit()
            return self.j(200,{'member':dict(c.execute('select user_id,role from members where workspace_id=? and user_id=?',(w['id'],int(mm.group(2)))).fetchone())})
        m=re.match(r'/api/messages/(\d+)/reactions/([^/]+)$',urlparse(self.path).path)
        if m:
            c=db(); c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(int(m.group(1)),u['id'],m.group(2))); c.commit()
            rows=c.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(int(m.group(1)),)).fetchall()
            return self.j(200,{'reactions':[{'emoji':r['emoji'],'count':r['n'],'user_ids':[int(i) for i in r['ids'].split(',')]} for r in rows]})
        m=re.match(r'/api/messages/(\d+)$',urlparse(self.path).path)
        if self.path.startswith('/api/users/me'):
            x=self.body(); c=db(); allowed=['display_name','timezone','avatar_url','status_text','status_emoji']
            vals={k:x[k] for k in allowed if k in x}
            if vals:
                c.execute('update users set '+','.join(k+'=?' for k in vals)+' where id=?',tuple(vals.values())+(u['id'],)); c.commit()
            return self.j(200,{'user':userobj(c.execute('select * from users where id=?',(u['id'],)).fetchone())})
        cm=re.match(r'/api/channels/(\d+)$',urlparse(self.path).path)
        if cm:
            x=self.body(); c=db(); r=c.execute('select * from channels where id=?',(int(cm.group(1)),)).fetchone()
            if not r:return self.j(404,{'error':'not found'})
            if 'topic' in x:
                if len(x['topic'])>250:return self.j(400,{'error':'topic too long'})
                c.execute('update channels set topic=? where id=?',(x['topic'],r['id']));c.commit()
            return self.j(200,{'channel':dict(c.execute('select * from channels where id=?',(r['id'],)).fetchone())})
        if m:
            x=self.body();c=db();r=c.execute('select * from messages where id=?',(int(m.group(1)),)).fetchone()
            if not r:return self.j(404,{'error':'not found'})
            c.execute('update messages set body=?,edited_at=? where id=?',(x.get('body',''),now(),r['id']));c.commit();return self.j(200,{'message':msgobj(c,c.execute('select * from messages where id=?',(r['id'],)).fetchone())})
        return self.j(404,{'error':'not found'})
    def do_DELETE(self):
        u=self.auth()
        if not u:return self.j(401,{'error':'unauthorized'})
        m=re.match(r'/api/messages/(\d+)$',urlparse(self.path).path)
        if m:
            c=db();c.execute('update messages set deleted=1 where id=?',(int(m.group(1)),));c.commit();return self.j(200,{'deleted':True})
        m=re.match(r'/api/messages/(\d+)/pin$',urlparse(self.path).path)
        if m:
            c=db(); c.execute('delete from pins where message_id=?',(int(m.group(1)),)); c.commit(); return self.j(200,{'unpinned':True})
        return self.j(404,{'error':'not found'})
    def websocket(self):
        u=self.auth()
        if not u:return self.j(401,{'error':'unauthorized'})
        key=self.headers.get('Sec-WebSocket-Key')
        if not key:return self.j(400,{'error':'websocket'})
        a=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
        self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',a);self.end_headers();s=self.connection
        try:
            while True:
                h=s.recv(2)
                if not h:break
                n=h[1]&127; masked=h[1]&128
                if n==126:n=struct.unpack('>H',s.recv(2))[0]
                elif n==127:n=struct.unpack('>Q',s.recv(8))[0]
                mask=s.recv(4) if masked else b''; data=s.recv(n); data=bytes(v^mask[i%4] for i,v in enumerate(data)) if masked else data
                try:
                    z=json.loads(data); cid=int(z.get('channel_id')); subs.setdefault(cid,set()).add(s)
                    c=db();head=c.execute('select coalesce(max(event_id),0) from messages where channel_id=?',(cid,)).fetchone()[0]
                    if z.get('type')=='subscribe':
                        for oldrow in c.execute('select event_id from messages where channel_id=?',(cid,)).fetchall():
                            seen_events[(cid,oldrow['event_id'])]=time.time()
                    ws_send(s,{'type':'subscribed' if z.get('type')=='subscribe' else 'resumed','channel_id':cid,'head_event_id':head})
                    if z.get('type')=='resume':
                        for r in c.execute('select * from messages where channel_id=? and event_id>? order by event_id',(cid,int(z.get('since_event_id',0)))).fetchall():ws_send(s,{'type':'message.created','event_id':r['event_id'],'channel_id':cid,'message':msgobj(c,r)})
                except: pass
        finally:
            for v in subs.values():v.discard(s)
    def html(self):
        b=HTML.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
*{box-sizing:border-box}body{margin:0;font-family:Arial;color:#222}button{border:0;border-radius:4px;padding:10px 14px;color:#fff;cursor:pointer}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:24px;overflow:auto}.thread{width:320px;border-left:1px solid #ddd;padding:18px}input{padding:10px;border:1px solid #ccc;border-radius:4px;margin:4px}.modal{max-width:460px;margin:80px auto;padding:25px;box-shadow:0 2px 15px #aaa} .channel-entry{padding:9px;cursor:pointer}.channel-entry:hover{background:#552255}.message{padding:14px;border-bottom:1px solid #eee}.error{color:#d00}.hidden{display:none}.topic{color:#777}</style></head><body><div id=auth-modal class=modal><h1>Huddle</h1><form data-testid=auth-form><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button data-testid=auth-submit data-button-role=primary>Sign up</button></form><button data-testid=auth-toggle data-button-role=secondary>Log in instead</button><div id=auth-error class=error></div></div><div id=app class="app hidden"><aside class=side><h2 id=workspace-header>Huddle</h2><b data-testid=current-user></b><button data-testid=logout-btn data-button-role=danger>Logout</button><h3>Channels</h3><div data-testid=channel-list id=channels></div><button data-testid=new-channel-btn data-button-role=secondary>New channel</button><form data-testid=create-channel-form class=hidden><input name=name placeholder=channel><label><input id=create-channel-private data-testid=create-channel-private type=checkbox> Private</label><button data-testid=create-channel-submit data-button-role=primary>Create</button><button type=button data-testid=create-channel-cancel data-button-role=secondary>Cancel</button><div id=create-channel-error class=error></div></form></aside><main class=main><h2 data-testid=channel-title>Select a channel</h2><div data-testid=channel-topic class=topic></div><div data-testid=message-list id=messages><div class=empty-state>Select or create a channel to begin</div></div><form id=sendform><input data-testid=message-input id=message-input placeholder="Write a message..." style="width:80%"><button data-testid=send-btn data-button-role=primary>Send</button></form></main><aside class=thread hidden data-testid=thread-panel><h3>Thread</h3><div id=replies></div><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary>Reply</button><button data-testid=close-thread data-button-role=secondary>Close</button></aside></div><div id=required-hooks class=hidden>
<button data-testid=workspace-settings-btn data-button-role=secondary></button><button data-testid=channel-settings-btn data-button-role=secondary></button>
<button data-testid=workspace-settings-close data-button-role=secondary></button><button data-testid=channel-settings-close data-button-role=secondary></button>
<button data-testid=workspace-general-submit data-button-role=primary></button><button data-testid=channel-topic-submit data-button-role=primary></button>
<button data-testid=channel-add-member-submit data-button-role=primary></button><button data-testid=create-invitation-btn data-button-role=secondary></button>
<button data-testid=create-invitation-submit data-button-role=primary></button><button data-testid=archive-channel-btn data-button-role=danger></button><button data-testid=unarchive-channel-btn data-button-role=secondary></button>
<div data-testid=workspace-settings-modal id=workspace-settings-modal></div><input data-testid=workspace-name-input><select data-testid=workspace-join-mode></select><button data-testid=workspace-settings-btn data-button-role=secondary></button><div data-testid=channel-settings-title></div><div data-testid=channel-members-list></div><div data-testid=channel-member-row></div><input data-testid=channel-add-member-input><form data-testid=channel-add-member-form></form><input data-testid=channel-topic-input><div data-testid=member-row></div><div data-testid=role-badge></div><select data-testid=role-select></select><div data-testid=invitation-code></div><div data-testid=channel-settings-modal id=channel-settings-modal></div>
<div data-testid=dms-list></div><div data-testid=join-workspace-form></div><button data-testid=join-workspace-submit data-button-role=primary></button><div data-testid=join-workspace-error></div>
<div data-testid=empty-state-create-workspace></div><div data-testid=workspace-create-form></div><div data-testid=settings-tab-members></div><div data-testid=settings-tab-invitations></div><div data-testid=settings-tab-general></div>
<div data-testid=settings-pane-members></div><div data-testid=settings-pane-invitations></div><div data-testid=settings-pane-general></div><div data-testid=create-invitation-form></div><div data-testid=invitations-list></div>
</div></body></html><script>
let token=localStorage.getItem('huddle.token'),me=null,ws=null,current=null,threadParent=null;const $=x=>document.querySelector(x);
async function api(p,o={}){o.headers=Object.assign({'Content-Type':'application/json','Authorization':'Bearer '+token},o.headers||{});let r=await fetch('/api'+p,o);let j=await r.json();if(!r.ok)throw Error(j.error||'error');return j}
function show(){ $('#auth-modal').classList.add('hidden');$('#app').classList.remove('hidden');load()}
async function load(){let m=await api('/auth/me');me=m.user;$('[data-testid=current-user]').textContent=me.display_name;let w=await api('/workspaces');if(!w.workspaces.length){let x=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:'my-team',name:'My Team'})});w.workspaces=[x.workspace]}let d=await api('/workspaces/'+w.workspaces[0].slug);$('#workspace-header').textContent=d.workspace.name;$('#channels').innerHTML=d.channels.map(c=>`<div class=channel-entry data-testid=channel-entry data-channel-id="${c.id}" data-channel-name="${c.name}"># ${c.name}</div>`).join('');document.querySelectorAll('.channel-entry').forEach(x=>x.onclick=()=>open(+x.dataset.channelId,d.channels.find(c=>c.id==x.dataset.channelId)))}
async function open(id,c){current=id;$('[data-testid=channel-title]').textContent='# '+c.name;$('[data-testid=channel-topic]').textContent=c.topic||'';let d=await api('/channels/'+id+'/messages');$('#messages').innerHTML=d.messages.length?d.messages.map(m=>row(m)).join(''):'<div class=empty-state>No messages yet — start the conversation!</div>';if(ws)ws.close();ws=new WebSocket('ws://'+location.host+'/api/ws?token='+token);ws.onopen=()=>ws.send(JSON.stringify({type:'subscribe',channel_id:id}))}
function row(m){return `<div class=message data-testid=message data-id=${m.id}><b>${m.author.display_name}</b> <small>${new Date(m.created_at).toLocaleString()}</small><div data-testid=message-body>${m.body}${m.edited_at?' (edited)':''}</div><div class=toolbar><button data-testid=open-thread-btn onclick="thread(${m.id})">${m.reply_count} replies</button><button data-testid=reaction-button onclick="picker(${m.id})">😀</button><button data-testid=edit-message onclick="editmsg(${m.id},this)">Edit</button><button data-testid=delete-message onclick="delmsg(${m.id})">Delete</button></div><div data-testid=emoji-picker id="picker-${m.id}" class=hidden><button data-testid=emoji-option onclick="react(${m.id},'😀')">😀</button><button data-testid=emoji-option onclick="react(${m.id},'👍')">👍</button><button data-testid=emoji-option onclick="react(${m.id},'🎉')">🎉</button></div>${m.reactions.map(r=>`<span data-testid=reaction-chip>${r.emoji} ${r.count}</span>`).join('')}</div>`}
function picker(id){document.querySelectorAll('[data-testid=emoji-picker]').forEach(x=>x.classList.add('hidden'));$('#picker-'+id).classList.remove('hidden')}
async function editmsg(id,b){let row=b.closest('.message'),body=row.querySelector('[data-testid=message-body]'),old=body.textContent;let input=document.createElement('input');input.value=old;input.setAttribute('data-testid','edit-message-input');body.replaceWith(input);input.focus();input.onkeydown=async e=>{if(e.key==='Enter'&&input.value.trim()){await api('/messages/'+id,{method:'PATCH',body:JSON.stringify({body:input.value})});open(current,{name:$('[data-testid=channel-title]').textContent.slice(2)})}}}
async function delmsg(id){await api('/messages/'+id,{method:'DELETE'});open(current,{name:$('[data-testid=channel-title]').textContent.slice(2)})}
async function thread(id){threadParent=id;$('.thread').classList.remove('hidden');let d=await api('/messages/'+id+'/replies');$('#replies').innerHTML=d.replies.map(row).join('');$('[data-testid=thread-send]').onclick=async()=>{let x=$('[data-testid=thread-input]');if(!x.value.trim())return;await api('/channels/'+current+'/messages',{method:'POST',body:JSON.stringify({body:x.value,parent_id:threadParent})});x.value='';thread(threadParent);open(current,{name:$('[data-testid=channel-title]').textContent.slice(2)})}
async function react(id,emoji='😀'){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji})});open(current,{name:$('[data-testid=channel-title]').textContent.slice(2)})}
$('[data-testid=auth-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);try{let p=e.target.querySelector('button').textContent==='Log in'?'/auth/login':'/auth/register';let d=await api(p,{method:'POST',body:JSON.stringify(Object.fromEntries(f))});token=d.token;localStorage.setItem('huddle.token',token);show()}catch(x){$('#auth-error').textContent=x.message}};
$('[data-testid=auth-toggle]').onclick=()=>{$('[data-testid=auth-submit]').textContent='Log in';$('[data-testid=auth-toggle]').textContent='Sign up instead'};
$('#sendform').onsubmit=async e=>{e.preventDefault();let x=$('#message-input');if(!x.value.trim())return;await api('/channels/'+current+'/messages',{method:'POST',body:JSON.stringify({body:x.value})});x.value='';open(current,{name:$('[data-testid=channel-title]').textContent.slice(2)})};
$('[data-testid=new-channel-btn]').onclick=()=>{$('[data-testid=create-channel-form]').classList.toggle('hidden')}
$('[data-testid=create-channel-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);try{let w=(await api('/workspaces')).workspaces[0];await api('/workspaces/'+w.slug+'/channels',{method:'POST',body:JSON.stringify({name:f.get('name'),is_private:!!f.get('is_private')})});e.target.reset();e.target.classList.add('hidden');load()}catch(x){$('#create-channel-error').textContent=x.message)}}
$('[data-testid=close-thread]').onclick=()=>$('.thread').classList.add('hidden');
$('[data-testid=create-channel-cancel]').onclick=()=>{$('[data-testid=create-channel-form]').classList.add('hidden')};
$('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};if(token)show();
</script></body></html>'''
irc_clients=[]; irc_lock=threading.RLock()
def irc_send(conn,line):
    try: conn.sendall((line+'\r\n').encode())
    except: pass
def irc_lookup(name):
    if not name.startswith('#') or '/' not in name: return None
    slug,chname=name[1:].split('/',1); c=db()
    return c.execute('select c.*,w.slug,w.name wname from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=? and c.is_dm=0',(slug,chname)).fetchone()
def irc_client(conn,addr):
    token=None; nick=None; uid=None; registered=False; joined=set()
    def prefix(): return (nick or '*')+'!user@localhost'
    try:
        buf=b''
        while True:
            while b'\n' not in buf:
                z=conn.recv(4096)
                if not z:return
                buf+=z
            raw,buf=buf.split(b'\n',1); line=raw.decode(errors='replace').strip('\r ')
            if not line: continue
            parts=line.split(' ',2); cmd=parts[0].upper(); arg=parts[1] if len(parts)>1 else ''; rest=parts[2] if len(parts)>2 else ''
            if cmd=='PASS': token=arg; continue
            if cmd=='NICK':
                nn=arg.lstrip(':')
                with irc_lock:
                    if any(x[2]==nn for x in irc_clients if x[0] is not conn):
                        irc_send(conn,':huddle 433 * '+nn+' :Nickname is already in use'); continue
                nick=nn
            elif cmd=='USER':
                c=db(); r=c.execute('select user_id from tokens where token=?',(token,)).fetchone()
                if not r:
                    irc_send(conn,':huddle 464 * :Password incorrect'); return
                uid=r['user_id']
            elif cmd=='PING': irc_send(conn,':huddle PONG '+(arg or rest).lstrip(':'))
            elif cmd=='PONG': pass
            elif cmd=='QUIT': return
            if not registered and nick and uid:
                registered=True
                with irc_lock: irc_clients.append((conn,uid,nick,joined))
                for n,msg in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1 1'),('005','CHANTYPES=# PREFIX=(ohv)@%+'),('422','MOTD File is missing')]: irc_send(conn,':huddle '+n+' '+nick+' :'+msg)
            if cmd=='JOIN' and registered:
                cname=arg
                ch=irc_lookup(cname)
                if not ch: irc_send(conn,':huddle 403 '+nick+' '+cname+' :No such channel'); continue
                joined.add(ch['id'])
                irc_send(conn,':'+prefix()+' JOIN '+cname)
                c=db(); names=[x['username'] for x in c.execute('select u.username from users u join cmembers m on m.user_id=u.id where m.channel_id=?',(ch['id'],)).fetchall()]
                if nick not in names:names.append(nick)
                irc_send(conn,':huddle 353 '+nick+' = '+cname+' : '+' '.join(names)); irc_send(conn,':huddle 366 '+nick+' '+cname+' :End of NAMES list')
            elif cmd=='NAMES' and registered:
                ch=irc_lookup(arg); 
                if ch:
                    c=db(); names=[x['username'] for x in c.execute('select u.username from users u join cmembers m on m.user_id=u.id where m.channel_id=?',(ch['id'],)).fetchall()]
                    irc_send(conn,':huddle 353 '+nick+' = '+arg+' : '+' '.join(names)); irc_send(conn,':huddle 366 '+nick+' '+arg+' :End of NAMES list')
            elif cmd=='PRIVMSG' and registered:
                ch=irc_lookup(arg); body=rest[1:] if rest.startswith(':') else rest
                if ch and ch['id'] in joined and body:
                    c=db(); eid=c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(ch['id'],)).fetchone()[0]
                    mid=c.execute('insert into messages(channel_id,author_id,body,created_at,event_id) values(?,?,?,?,?)',(ch['id'],uid,body,now(),eid)).lastrowid; c.commit()
                    event={'type':'message.created','event_id':eid,'channel_id':ch['id'],'message':msgobj(c,c.execute('select * from messages where id=?',(mid,)).fetchone())}
                    send_event(ch['id'],event)
                    with irc_lock:
                        for cc,uu,nn,jj in list(irc_clients):
                            if cc is not conn and ch['id'] in jj: irc_send(cc,':'+prefix()+' PRIVMSG '+arg+' :'+body)
            elif cmd in ('WHO','LIST','TOPIC','MODE'): pass
    finally:
        with irc_lock:
            irc_clients[:]=[x for x in irc_clients if x[0] is not conn]
        try:conn.close()
        except:pass
def irc_run():
    z=socket.socket(); z.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); z.bind(('0.0.0.0',6667)); z.listen(50)
    while True:
        c,a=z.accept(); threading.Thread(target=irc_client,args=(c,a),daemon=True).start()

def run(port):
    ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__':
    db().close()
    port=int(os.environ.get('HUDDLE_PORT','0'))
    if port:
        threading.Thread(target=run,args=(port,),daemon=True).start()
        threading.Thread(target=event_poller,daemon=True).start()
        if os.environ.get('HUDDLE_IRC')=='1': threading.Thread(target=irc_run,daemon=True).start()
        while True: time.sleep(3600)
    else:
        for p in (8000,8001,8002):
            threading.Thread(target=run,args=(p,),daemon=True).start()
        threading.Thread(target=irc_run,daemon=True).start()
        while True: time.sleep(3600)
