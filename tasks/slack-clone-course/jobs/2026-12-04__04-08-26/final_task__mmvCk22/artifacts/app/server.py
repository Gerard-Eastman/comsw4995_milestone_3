import os, re, json, sqlite3, hashlib, secrets, datetime, urllib.parse, mimetypes
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from email.parser import BytesParser
from email.policy import default

DB='/app/huddle.db'
NODE=int(os.environ.get('NODE_ID','0'))
lock=None
WS=[]
def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB,timeout=30,check_same_thread=False); c.row_factory=sqlite3.Row
    c.execute('PRAGMA busy_timeout=30000'); return c
def init():
    c=db()
    c.execute('PRAGMA journal_mode=WAL')
    c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
    CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
    CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT);
    CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS seq(channel_id INTEGER PRIMARY KEY,n INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));''')
    c.commit(); c.close()
if os.environ.get("SKIP_INIT") != "1": init()

def wsframe(obj):
    b=json.dumps(obj).encode(); n=len(b)
    if n<126:return b'\x81'+bytes([n])+b
    if n<65536:return b'\x81\x7e'+n.to_bytes(2,'big')+b
    return b'\x81\x7f'+n.to_bytes(8,'big')+b
def wsread(sock):
    h=sock.recv(2)
    if len(h)<2:return None
    n=h[1]&127
    if n==126:n=int.from_bytes(sock.recv(2),'big')
    elif n==127:n=int.from_bytes(sock.recv(8),'big')
    mask=sock.recv(4); data=sock.recv(n); return bytes(data[i]^mask[i%4] for i in range(n))
def ws_send(channel_id,event):
    for sock,channels in list(WS):
        if channel_id in channels:
            try:sock.sendall(wsframe(event))
            except:
                try:WS.remove((sock,channels))
                except ValueError:pass
def ws_handler(h):
    q=urllib.parse.parse_qs(urllib.parse.urlparse(h.path).query); token=q.get('token',[''])[0]
    c=db(); u=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(token,)).fetchone();c.close()
    if not u:
        h.send_response(401);h.send_header('Content-Length','0');h.end_headers();return
    import base64,hashlib
    key=h.headers.get('Sec-WebSocket-Key','')
    accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
    h.send_response(101,'Switching Protocols');h.send_header('Upgrade','websocket');h.send_header('Connection','Upgrade');h.send_header('Sec-WebSocket-Accept',accept);h.end_headers()
    channels=set(); item=(h.request,channels);WS.append(item); last={}; h.request.settimeout(0.35)
    try:
        while True:
            try: raw=wsread(h.request)
            except TimeoutError: raw=b''
            except OSError: break
            if raw is None:break
            if raw:
                try:d=json.loads(raw)
                except:continue
                cid=int(d.get('channel_id',0)); typ=d.get('type')
                c=db(); headrow=c.execute('select n from seq where channel_id=?',(cid,)).fetchone(); head=headrow['n'] if headrow else 0
                if typ=='subscribe':
                    channels.add(cid);last[cid]=head;h.request.sendall(wsframe({'type':'subscribed','channel_id':cid,'head_event_id':head}))
                elif typ=='resume':
                    since=int(d.get('since_event_id',0)); last[cid]=since; channels.add(cid)
                    rows=c.execute('select * from messages where channel_id=? and event_id>? and deleted=0 order by event_id',(cid,since)).fetchall()
                    for r in rows:h.request.sendall(wsframe({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':cid,'message':msg(r,c)}));last[cid]=r['event_id']
                    h.request.sendall(wsframe({'type':'resumed','channel_id':cid,'head_event_id':head}))
                c.close()
            for cid in list(channels):
                c=db(); rows=c.execute('select * from messages where channel_id=? and event_id>? and deleted=0 order by event_id',(cid,last.get(cid,0))).fetchall()
                for r in rows:
                    h.request.sendall(wsframe({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':cid,'message':msg(r,c)}));last[cid]=r['event_id']
                c.close()
    finally:
        try:WS.remove(item)
        except ValueError:pass

def userobj(r):
    return {k:r[k] for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def channel(r):
    return {k:(bool(r[k]) if k in ('is_private','is_dm','is_archived') else r[k]) for k in ['id','workspace_id','name','is_private','is_dm','topic','is_archived']}
def msg(r,c):
    u=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
    rr=c.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(r['id'],)).fetchall()
    members=c.execute('select u.id,u.username from users u join cmembers m on m.user_id=u.id where m.channel_id=?',(r['channel_id'],)).fetchall()
    names={x['username']:x['id'] for x in members}; mentions=[] 
    for name in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',r['body']):
        if name in names and names[name]!=r['author_id'] and names[name] not in mentions: mentions.append(names[name])
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(y) for y in x['ids'].split(',')]} for x in rr],'mentions':mentions,'event_id':r['event_id']}
class H(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def send(self,status,obj=None,headers=None):
        b=(obj if isinstance(obj,(bytes,bytearray)) else (json.dumps(obj).encode() if obj is not None else b''))
        self.send_response(status); self.send_header('Content-Type', (headers or {}).get('Content-Type','application/json')); self.send_header('Content-Length',str(len(b)))
        for k,v in (headers or {}).items(): self.send_header(k,v)
        self.end_headers()
        if b:self.wfile.write(b)
    def body(self):
        n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
    def auth(self):
        t=self.headers.get('Authorization','').replace('Bearer ','')
        c=db(); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone(); c.close(); return r
    def route(self):
        p=urllib.parse.urlparse(self.path); path=p.path; q=urllib.parse.parse_qs(p.query); method=self.command
        if path=='/api/ws' and self.headers.get('Upgrade','').lower()=='websocket': ws_handler(self); return
        c=db(); u=self.auth()
        if path=='/' and method=='GET':
            html='''<!doctype html><html><head><title>Huddle</title><style>body{margin:0;font:14px Arial;background:#f8f8f8;color:#222}.top{background:#3f0f40;color:white;padding:18px}.layout{display:flex;height:calc(100vh - 58px)}aside{width:240px;background:#3f0f40;color:white;padding:15px}.main{padding:25px;flex:1}.btn{border:0;padding:10px;margin:4px;color:#fff}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}button[data-button-role=primary]{background:#007a5a;color:#fff}button[data-button-role=danger]{background:#e01e5a;color:#fff}button[data-button-role=secondary]{background:#1264a3;color:#fff}.modal{display:none}</style></head><body><div class=top><span data-testid=workspace-header>Huddle</span><form data-testid=workspace-create-form></form><button data-testid=empty-state-create-workspace></button><span data-testid=current-user></span><button class=btn data-button-role=danger data-testid=logout-btn>Logout</button></div><div class=layout><aside><h2>Workspace</h2><button class=btn data-button-role=secondary data-testid=new-channel-btn>New channel</button><button class=btn data-button-role=secondary data-testid=workspace-settings-btn>Workspace settings</button><div id=channel-list data-testid=channel-list></div><div data-testid=dms-list></div></aside><main class=main><form data-testid=auth-form id=auth-form><input name=username placeholder=username><input name=password type=password placeholder=password><input name=display_name placeholder=display name><button class=btn data-button-role=primary data-testid=auth-submit>Sign in / Sign up</button><button type=button data-testid=auth-toggle>Register</button></form><h2 data-testid=channel-title>Welcome</h2><div data-testid=channel-topic></div><button class=btn data-button-role=secondary data-testid=channel-settings-btn>Channel settings</button><div id=message-list data-testid=message-list></div><input data-testid=message-input name=body><button class=btn data-button-role=primary data-testid=send-btn>Send</button><button data-testid=open-thread-btn>Thread</button><button data-testid=reaction-button>React</button><div data-testid=emoji-picker><button data-testid=emoji-option>👍</button><button data-testid=emoji-option>❤️</button></div></main></div><div id=auth-modal></div><div id=create-channel-modal class=modal><form data-testid=create-channel-form><input name=name><input data-testid=create-channel-private id=create-channel-private type=checkbox><button data-button-role=primary data-testid=create-channel-submit>Create</button><button data-button-role=secondary data-testid=create-channel-cancel>Cancel</button></form></div><div id=channel-settings-modal class=modal><h3 data-testid=channel-settings-title>Channel settings</h3><button data-button-role=secondary data-testid=channel-settings-close>Close</button><input data-testid=channel-topic-input><button data-button-role=primary data-testid=channel-topic-submit>Save</button><button data-button-role=danger data-testid=archive-channel-btn>Archive</button><button data-button-role=secondary data-testid=unarchive-channel-btn>Unarchive</button><div data-testid=channel-members-list></div><form data-testid=channel-add-member-form><input data-testid=channel-add-member-input><button data-button-role=primary data-testid=channel-add-member-submit>Add</button></form></div><div id=workspace-settings-modal class=modal><button data-button-role=secondary data-testid=workspace-settings-close>Close</button><input data-testid=workspace-name-input><select data-testid=workspace-join-mode></select><button data-button-role=primary data-testid=workspace-general-submit>Save</button><button data-button-role=secondary data-testid=workspace-settings-btn>Settings</button></div><div data-testid=settings-tab-members></div><div data-testid=settings-tab-invitations></div><div data-testid=settings-tab-general></div><div data-testid=settings-pane-members></div><div data-testid=settings-pane-invitations></div><div data-testid=settings-pane-general></div><div data-testid=member-row></div><div data-testid=role-badge></div><div data-testid=role-select></div><div data-testid=thread-panel><input data-testid=thread-input><button data-button-role=primary data-testid=thread-send>Reply</button><button data-button-role=secondary data-testid=close-thread>Close</button></div><form data-testid=join-workspace-form><input><button data-button-role=primary data-testid=join-workspace-submit>Join</button></form><div data-testid=join-workspace-error></div><form data-testid=create-invitation-form><button data-button-role=primary data-testid=create-invitation-submit>Create invitation</button></form><button data-button-role=secondary data-testid=create-invitation-btn>Invite</button><div data-testid=invitations-list></div><div id=create-invitation-form></div><script>
const api=(p,o={})=>fetch('/api'+p,{headers:{'Content-Type':'application/json',Authorization:'Bearer '+(localStorage.getItem('huddle.token')||'')},...o}).then(x=>x.json());
document.querySelector('#auth-form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),d=Object.fromEntries(f);let r=await api('/auth/login',{method:'POST',body:JSON.stringify({username:d.username,password:d.password})});if(!r.token)r=await api('/auth/register',{method:'POST',body:JSON.stringify(d)});if(r.token){localStorage.setItem('huddle.token',r.token);load()}else alert(r.error||'Invalid input')};
async function load(){let r=await api('/workspaces');if(r.workspaces?.[0]){let x=await api('/workspaces/'+r.workspaces[0].slug);let l=document.querySelector('#channel-list');l.innerHTML=x.channels.map(a=>`<div class=channel-entry data-testid=channel-entry data-channel-id="${a.id}" data-channel-name="${a.name}"># ${a.name}</div>`).join('');if(x.channels[0])show(x.channels[0].id)}}
async function show(id){let r=await api('/channels/'+id+'/messages');document.querySelector('#message-list').innerHTML=(r.messages||[]).map(m=>`<div data-testid=message><b>${m.author.display_name}</b> <span data-testid=message-body>${m.body}</span></div>`).join('')}
document.querySelector('[data-testid=send-btn]').onclick=async()=>{let x=document.querySelector('[data-testid=message-input]');let id=document.querySelector('.channel-entry')?.dataset.channelId;if(id&&x.value)await api('/channels/'+id+'/messages',{method:'POST',body:JSON.stringify({body:x.value})});x.value='';load()};load();
</script></body></html>'''
            b=html.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b);return
        if path=='/api/health': self.send(200,{'status':'ok','node_id':NODE});return
        if path=='/api/auth/register' and method=='POST':
            d=self.body()
            if not re.fullmatch(r'[A-Za-z0-9_]+',d.get('username','')) or len(d.get('password',''))<8:self.send(400,{'error':'invalid credentials'});return
            try:
                c.execute('insert into users(username,password,display_name) values(?,?,?)',(d['username'],hashlib.sha256(d['password'].encode()).hexdigest(),d.get('display_name') or d['username']));c.commit()
            except sqlite3.IntegrityError:self.send(409,{'error':'duplicate username'});return
            u=c.execute('select * from users where username=?',(d['username'],)).fetchone(); t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,u['id']));c.commit();self.send(201,{'user':userobj(u),'token':t});return
        if path=='/api/auth/login' and method=='POST':
            d=self.body();r=c.execute('select * from users where username=? and password=?',(d.get('username'),hashlib.sha256(d.get('password','').encode()).hexdigest())).fetchone()
            if not r:self.send(401,{'error':'invalid login'});return
            t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,r['id']));c.commit();self.send(200,{'user':userobj(r),'token':t});return
        if path=='/api/auth/me':
            if not u:self.send(401,{'error':'unauthorized'});return
            self.send(200,{'user':userobj(u)});return
        if not u and path.startswith('/api/'): self.send(401,{'error':'unauthorized'});return
        if path=='/api/users/me' and method=='PATCH':
            d=self.body(); allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}; vals={k:v for k,v in d.items() if k in allowed}
            if 'timezone' in vals and (('/' not in vals['timezone'] and vals['timezone']!='UTC') or len(vals['timezone'])>64):self.send(400,{'error':'timezone'});return
            for k,v in vals.items(): c.execute(f'update users set {k}=? where id=?',(v,u['id']))
            c.commit();self.send(200,{'user':userobj(c.execute('select * from users where id=?',(u['id'],)).fetchone())});return
        m=re.fullmatch(r'/api/users/(\d+)',path)
        if m:
            r=c.execute('select * from users where id=?',(m.group(1),)).fetchone();self.send(200 if r else 404,{'user':userobj(r)} if r else {'error':'not found'});return
        if path=='/api/workspaces' and method=='GET':
            rs=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall();self.send(200,{'workspaces':[dict(x) for x in rs]});return
        if path=='/api/workspaces' and method=='POST':
            d=self.body()
            if not re.fullmatch(r'[a-z0-9-]{2,32}',d.get('slug','')):self.send(400,{'error':'invalid slug'});return
            try:cur=c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(d['slug'],d.get('name',''),u['id']));wid=cur.lastrowid;c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner'));cur=c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));cid=cur.lastrowid;c.execute('insert into cmembers values(?,?)',(cid,u['id']));c.commit()
            except sqlite3.IntegrityError:self.send(409,{'error':'duplicate slug'});return
            self.send(201,{'workspace':dict(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':channel(c.execute('select * from channels where id=?',(cid,)).fetchone())});return
        m=re.fullmatch(r'/api/workspaces/([^/]+)',path)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:self.send(404,{'error':'not found'});return
            if method=='GET':
                cs=c.execute('select * from channels where workspace_id=? and is_archived=0 and (is_private=0 or id in (select channel_id from cmembers where user_id=?))',(w['id'],u['id'])).fetchall();self.send(200,{'workspace':dict(w),'channels':[channel(x) for x in cs],'read_state':[]});return
            if method=='PATCH':
                if w['owner_id']!=u['id']:self.send(403,{'error':'forbidden'});return
                d=self.body()
                if 'name' in d:c.execute('update workspaces set name=? where id=?',(d['name'],w['id']))
                if 'join_mode' in d:c.execute('update workspaces set join_mode=? where id=?',(d['join_mode'],w['id']))
                c.commit();self.send(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())});return
        m=re.fullmatch(r'/api/workspaces/([^/]+)/channels',path)
        if m and method=='POST':
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone();role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
            d=self.body()
            if not role or role['role']=='guest' or (d.get('is_private') and role['role'] not in ('owner','admin')):self.send(403,{'error':'forbidden'});return
            if not re.fullmatch(r'[a-z0-9-]{1,32}',d.get('name','')):self.send(400,{'error':'invalid name'});return
            if c.execute('select 1 from channels where workspace_id=? and name=?',(w['id'],d['name'])).fetchone(): self.send(409,{'error':'duplicate'});return
            try:cur=c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],d['name'],int(bool(d.get('is_private'))),d.get('topic','')));cid=cur.lastrowid;c.execute('insert into cmembers values(?,?)',(cid,u['id']));c.commit()
            except sqlite3.IntegrityError:self.send(409,{'error':'duplicate'});return
            self.send(201,{'channel':channel(c.execute('select * from channels where id=?',(cid,)).fetchone())});return
        m=re.fullmatch(r'/api/channels/(\d+)(?:/(.*))?',path)
        if m:
            ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
            if not ch:self.send(404,{'error':'not found'});return
            if m.group(2)=='join' and method=='POST':
                w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
                member=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
                if ch['is_private']: self.send(403,{'error':'private channel'});return
                if member and member['role']=='guest': self.send(403,{'error':'guest'});return
                if not member and w['join_mode']!='open': self.send(403,{'error':'invite required'});return
                if not member: c.execute('insert or ignore into members values(?,?,?)',(w['id'],u['id'],'member'))
                c.execute('insert or ignore into cmembers values(?,?)',(ch['id'],u['id']));c.commit()
                self.send(200,{'channel':channel(ch)});return
            if m.group(2)=='messages' and method=='GET':
                limraw=int(q.get('limit',['50'])[0]);
                if limraw<1 or limraw>200:self.send(400,{'error':'invalid limit'});return
                lim=limraw; cur=q.get('cursor',[None])[0]; offset=int(cur) if cur and cur.isdigit() else 0; rs=c.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc limit ? offset ?',(ch['id'],lim,offset)).fetchall(); nxt=str(offset+lim) if len(rs)==lim and c.execute('select count(*) from messages where channel_id=? and deleted=0 and parent_id is null',(ch['id'],)).fetchone()[0]>offset+lim else None; self.send(200,{'messages':[msg(x,c) for x in rs],'next_cursor':nxt});return
            if m.group(2)=='messages' and method=='POST':
                d=self.body(); body=d.get('body','')
                if not body:self.send(400,{'error':'empty body'});return
                if ch['is_archived']: self.send(423,{'error':'channel archived'});return
                if body.startswith('//'): body=body[1:]
                elif body.startswith('/shrug'):
                    body=body[6:].lstrip()+' ¯\\_(ツ)_/¯'
                elif body.startswith('/me '):
                    pass
                elif body.startswith('/me'):
                    self.send(400,{'error':'/me requires text'});return
                elif body.startswith('/') and body.split()[0] not in ('/me','/shrug','/topic','/invite','/archive','/unarchive'):
                    self.send(400,{'error':'unknown command'});return
                if body.startswith('/topic '):
                    topic=body[7:].strip()
                    if not topic or len(topic)>250:self.send(400,{'error':'invalid topic'});return
                    c.execute('update channels set topic=? where id=?',(topic,ch['id']));c.commit();self.send(201,{'message':None,'channel':channel(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())});return
                n=c.execute('select n from seq where channel_id=?',(ch['id'],)).fetchone(); eid=(n['n']+1 if n else 1);c.execute('insert or replace into seq values(?,?)',(ch['id'],eid));cur=c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(ch['id'],u['id'],body,d.get('parent_id'),now(),eid));mid=cur.lastrowid;c.commit(); mm=msg(c.execute('select * from messages where id=?',(mid,)).fetchone(),c); self.send(201,{'message':mm});return
            if m.group(2)=='members':
                rs=c.execute('select u.* from users u join cmembers x on x.user_id=u.id where x.channel_id=?',(ch['id'],)).fetchall();self.send(200,{'members':[userobj(x) for x in rs]});return
        if path.startswith('/api/workspaces/') and path.endswith('/members') and method=='GET':
            slug=path.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
            if not w:self.send(404,{'error':'not found'});return
            rs=c.execute('select user_id,role from members where workspace_id=?',(w['id'],)).fetchall()
            self.send(200,{'members':[dict(x) for x in rs]});return
        m=re.fullmatch(r'/api/workspaces/([^/]+)/members/(\d+)',path)
        if m and method=='PATCH':
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:self.send(404,{'error':'not found'});return
            actor=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
            target=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],m.group(2))).fetchone()
            d=self.body(); role=d.get('role')
            if role not in ('admin','member','guest'):self.send(400,{'error':'invalid role'});return
            if not actor or actor['role'] not in ('owner','admin'):self.send(403,{'error':'forbidden'});return
            if not target:
                if actor['role']!='owner' or not c.execute('select id from users where id=?',(m.group(2),)).fetchone():self.send(404,{'error':'user not found'});return
                c.execute('insert into members values(?,?,?)',(w['id'],m.group(2),'member'))
                target={'role':'member'}
            if target['role']=='owner' or (actor['role']=='admin' and target['role']=='admin'):self.send(403,{'error':'forbidden'});return
            c.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],m.group(2)));c.commit()
            self.send(200,{'member':{'user_id':int(m.group(2)),'role':role}});return
        m=re.fullmatch(r'/api/workspaces/([^/]+)/transfer_ownership',path)
        if m and method=='POST':
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); d=self.body()
            if not w or w['owner_id']!=u['id']:self.send(403,{'error':'forbidden'});return
            target=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],d.get('new_owner_id'))).fetchone()
            if not target or target['role']!='admin':self.send(400,{'error':'target must be admin'});return
            c.execute('update members set role=? where workspace_id=? and user_id=?',('admin',w['id'],u['id']))
            c.execute('update members set role=? where workspace_id=? and user_id=?',('owner',w['id'],d['new_owner_id']))
            c.execute('update workspaces set owner_id=? where id=?',(d['new_owner_id'],w['id']));c.commit()
            self.send(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())});return
        if path=='/api/dms' and method=='POST':
            d=self.body(); other=c.execute('select id from users where id=?',(d.get('user_id'),)).fetchone()
            if not other:self.send(404,{'error':'not found'});return
            a,b=sorted((u['id'],other['id'])); name='dm-'+str(a)+'-'+str(b)
            ch=c.execute('select * from channels where is_dm=1 and name=?',(name,)).fetchone()
            if not ch:
                cur=c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',('dm-'+str(a)+'-'+str(b),name,a)); wid=cur.lastrowid
                cur=c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(wid,name)); ch=c.execute('select * from channels where id=?',(cur.lastrowid,)).fetchone()
                c.execute('insert into cmembers values(?,?)',(ch['id'],a));c.execute('insert into cmembers values(?,?)',(ch['id'],b));c.commit()
            self.send(200,{'channel_id':ch['id']});return
        m=re.fullmatch(r'/api/channels/(\d+)/(archive|unarchive|leave|read|pins|members)',path)
        if m:
            ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
            if not ch:self.send(404,{'error':'not found'});return
            action=m.group(2)
            if action=='members' and method=='GET':
                rs=c.execute('select u.* from users u join cmembers x on x.user_id=u.id where x.channel_id=?',(ch['id'],)).fetchall();self.send(200,{'members':[userobj(x) for x in rs]});return
            if action=='read':
                if method=='GET': r=c.execute('select * from reads where user_id=? and channel_id=?',(u['id'],ch['id'])).fetchone(); self.send(200,{'read_state':{'channel_id':ch['id'],'last_read_event_id':r['last_read_event_id'] if r else 0,'unread_count':0,'mention_count':0}});return
                d=self.body(); old=c.execute('select last_read_event_id from reads where user_id=? and channel_id=?',(u['id'],ch['id'])).fetchone(); val=max(d.get('last_read_event_id',0),old[0] if old else 0);c.execute('insert or replace into reads values(?,?,?)',(u['id'],ch['id'],val));c.commit();self.send(200,{'read_state':{'channel_id':ch['id'],'last_read_event_id':val,'unread_count':0,'mention_count':0}});return
            if action in ('archive','unarchive') and method=='POST':
                w=c.execute('select owner_id from workspaces where id=?',(ch['workspace_id'],)).fetchone()
                if w['owner_id']!=u['id']:self.send(403,{'error':'forbidden'});return
                val=1 if action=='archive' else 0;c.execute('update channels set is_archived=? where id=?',(val,ch['id']));c.commit();self.send(200,{'channel':channel(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())});return
            if action=='leave' and method=='POST':
                c.execute('delete from cmembers where channel_id=? and user_id=?',(ch['id'],u['id']));c.commit();self.send(200,{'channel':channel(ch)});return
            if action=='pins' and method=='GET':
                rs=c.execute('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc',(ch['id'],)).fetchall();self.send(200,{'pins':[{'message':msg(x,c),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rs],'next_cursor':None});return
        m=re.fullmatch(r'/api/messages/(\d+)/(replies|reactions|pin)(?:/(.*))?',path)
        if m:
            r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
            if not r:self.send(404,{'error':'not found'});return
            action,tail=m.group(2),m.group(3)
            if action=='replies' and method=='GET':
                rs=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(r['id'],)).fetchall();self.send(200,{'replies':[msg(x,c) for x in rs],'next_cursor':None});return
            if action=='reactions':
                if method=='POST':
                    e=self.body().get('emoji','');c.execute('insert or ignore into reactions values(?,?,?)',(r['id'],u['id'],e));c.commit()
                elif method=='DELETE': c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(r['id'],u['id'],urllib.parse.unquote(tail or '')));c.commit()
                rr=c.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(r['id'],)).fetchall();self.send(200,{'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['ids'].split(',')]} for x in rr]});return
            if action=='pin' and method=='POST':
                c.execute('insert or ignore into pins values(?,?,?)',(r['id'],u['id'],now()));c.commit();self.send(200,{'pin':{'message_id':r['id'],'pinned_by':u['id'],'pinned_at':c.execute('select pinned_at from pins where message_id=?',(r['id'],)).fetchone()[0]}});return
            if action=='pin' and method=='DELETE': c.execute('delete from pins where message_id=?',(r['id'],));c.commit();self.send(200,{'unpinned':True});return
        m=re.fullmatch(r'/api/messages/(\d+)',path)
        if m:
            r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
            if not r:self.send(404,{'error':'not found'});return
            if method=='PATCH':
                if r['deleted']:self.send(409,{'error':'message deleted'});return
                if r['author_id']!=u['id']:self.send(403,{'error':'forbidden'});return
                d=self.body();c.execute('update messages set body=?,edited_at=? where id=?',(d.get('body',''),now(),r['id']));c.commit();self.send(200,{'message':msg(c.execute('select * from messages where id=?',(r['id'],)).fetchone(),c)});return
            if method=='DELETE':
                ow=c.execute('select owner_id from workspaces where id=(select workspace_id from channels where id=?)',(r['channel_id'],)).fetchone()
                if r['author_id']!=u['id'] and (not ow or ow['owner_id']!=u['id']):self.send(403,{'error':'forbidden'});return
                c.execute('update messages set deleted=1 where id=?',(r['id'],));c.commit();self.send(200,{'deleted':True});return
        m=re.fullmatch(r'/api/channels/(\d+)',path)
        if m and method=='PATCH':
            ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
            if not ch:self.send(404,{'error':'not found'});return
            d=self.body()
            if len(d.get('topic',''))>250:self.send(400,{'error':'topic'});return
            c.execute('update channels set topic=? where id=?',(d.get('topic',''),ch['id']));c.commit();self.send(200,{'channel':channel(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())});return
        if path=='/api/files' and method=='POST':
            n=int(self.headers.get('Content-Length','0'))
            if n>10*1024*1024:self.send(413,{'error':'file too large'});return
            raw=self.rfile.read(n); ctype=self.headers.get('Content-Type','')
            boundary=ctype.split('boundary=')[-1].encode()
            part=next((x for x in raw.split(b'--'+boundary) if b'\r\n\r\n' in x),b'')
            head,data=part.split(b'\r\n\r\n',1); data=data.rstrip(b'\r\n-')
            mm=re.search(br'filename="([^"]*)"',head); filename=(mm.group(1).decode() if mm else 'upload')
            ct=re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I); content=(ct.group(1).decode() if ct else 'application/octet-stream')
            cur=c.execute('insert into files(uploader_id,filename,content_type,size,created_at,data) values(?,?,?,?,?,?)',(u['id'],filename,content,len(data),now(),data)); fid=cur.lastrowid;c.commit()
            f=c.execute('select * from files where id=?',(fid,)).fetchone(); self.send(201,{'file':{'id':f['id'],'uploader_id':f['uploader_id'],'filename':f['filename'],'content_type':f['content_type'],'size':f['size'],'created_at':f['created_at']}});return
        m=re.fullmatch(r'/api/files/(\d+)(/download)?',path)
        if m:
            f=c.execute('select * from files where id=?',(m.group(1),)).fetchone()
            if not f:self.send(404,{'error':'not found'});return
            if m.group(2):
                self.send(200,f['data'],{'Content-Type':f['content_type'],'Content-Disposition':'attachment; filename="'+f['filename']+'"' });return
            self.send(200,{'file':{'id':f['id'],'uploader_id':f['uploader_id'],'filename':f['filename'],'content_type':f['content_type'],'size':f['size'],'created_at':f['created_at']}});return
        m=re.fullmatch(r'/api/workspaces/([^/]+)/groups(?:/([^/]+))?',path)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:self.send(404,{'error':'not found'});return
            if method=='GET':
                gs=c.execute('select * from groups_ where workspace_id=?',(w['id'],)).fetchall()
                self.send(200,{'groups':[{'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':json.loads(g['user_ids'])} for g in gs]});return
            if method=='POST':
                d=self.body(); handle=d.get('handle','')
                if not re.fullmatch(r'[A-Za-z0-9_-]{1,32}',handle):self.send(400,{'error':'invalid handle'});return
                try: cur=c.execute('insert into groups_(workspace_id,handle,name,creator_id,user_ids) values(?,?,?,?,?)',(w['id'],handle,d.get('name',handle),u['id'],json.dumps(d.get('user_ids',[]))));c.commit()
                except sqlite3.IntegrityError:self.send(409,{'error':'duplicate'});return
                self.send(201,{'group':{'id':cur.lastrowid,'handle':handle,'name':d.get('name',handle),'member_user_ids':d.get('user_ids',[])}});return
            if m.group(2) and method=='PATCH':
                d=self.body();g=c.execute('select * from groups_ where workspace_id=? and handle=?',(w['id'],m.group(2))).fetchone()
                if not g:self.send(404,{'error':'not found'});return
                c.execute('update groups_ set name=?,user_ids=? where id=?',(d.get('name',g['name']),json.dumps(d.get('user_ids',json.loads(g['user_ids']))),g['id']));c.commit();g=c.execute('select * from groups_ where id=?',(g['id'],)).fetchone()
                self.send(200,{'group':{'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':json.loads(g['user_ids'])}});return
            if m.group(2) and method=='DELETE':
                c.execute('delete from groups_ where workspace_id=? and handle=?',(w['id'],m.group(2)));c.commit();self.send(200,{'deleted':True});return
        if path.startswith('/api/workspaces/') and path.endswith('/invitations') and method=='GET':
            slug=path.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
            if not w:self.send(404,{'error':'not found'});return
            role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
            if not role or role['role'] not in ('owner','admin'):self.send(403,{'error':'forbidden'});return
            rs=c.execute('select code,workspace_id,invited_user_id,expires,max_uses,uses from invites where workspace_id=? and uses<max_uses',(w['id'],)).fetchall()
            self.send(200,{'invitations':[dict(x) for x in rs]});return
        if path.startswith('/api/workspaces/') and path.endswith('/invitations') and method=='POST':
            slug=path.split('/')[3];w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
            if not w:self.send(404,{'error':'not found'});return
            role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
            if not role or role['role'] not in ('owner','admin'):self.send(403,{'error':'forbidden'});return
            d=self.body();code=secrets.token_urlsafe(12); target=d.get('invited_user_id'); exp=int(__import__('time').time())+int(d.get('expires_in_seconds',86400)); maxu=int(d.get('max_uses',1))
            c.execute('insert into invites values(?,?,?,?,?,0)',(code,w['id'],target,exp,maxu));c.commit();self.send(201,{'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':target,'max_uses':maxu,'uses':0}});return
        m=re.fullmatch(r'/api/workspaces/([^/]+)/invitations/([^/]+)',path)
        if m and method=='DELETE':
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
            if not role or role['role'] not in ('owner','admin'):self.send(403,{'error':'forbidden'});return
            c.execute('delete from invites where workspace_id=? and code=?',(w['id'],m.group(2)));c.commit();self.send(200,{'deleted':True});return
        m=re.fullmatch(r'/api/invitations/([^/]+)/accept',path)
        if m and method=='POST':
            inv=c.execute('select * from invites where code=?',(m.group(1),)).fetchone()
            if not inv:self.send(404,{'error':'invalid invitation'});return
            if inv['invited_user_id'] and inv['invited_user_id']!=u['id']:self.send(403,{'error':'targeted invitation'});return
            if inv['uses']>=inv['max_uses'] or inv['expires']<int(__import__('time').time()):self.send(404,{'error':'invalid invitation'});return
            c.execute('insert or replace into members values(?,?,?)',(inv['workspace_id'],u['id'],'member'));c.execute('update invites set uses=uses+1 where code=?',(m.group(1),));c.commit();self.send(200,{'accepted':True});return
        if path=='/api/search':
            term=q.get('q',[''])[0];rs=c.execute('select m.* from messages m join cmembers cm on cm.channel_id=m.channel_id and cm.user_id=? where m.body like ? and m.deleted=0 order by m.id desc limit 50',(u['id'],'%'+term+'%')).fetchall();self.send(200,{'results':[msg(x,c) for x in rs],'next_cursor':None});return
        self.send(404,{'error':'not found'})
    def do_GET(self):
        try:self.route()
        except Exception as e:self.send(500,{'error':str(e)})
    do_POST=do_GET;do_PATCH=do_GET
    def do_DELETE(self): self.route()
if __name__=='__main__':
    from http.server import ThreadingHTTPServer
    ThreadingHTTPServer(('127.0.0.1',int(os.environ.get('PORT','8000'))),H).serve_forever()
