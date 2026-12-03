import os, re, json, sqlite3, secrets, hashlib, base64, struct, threading, mimetypes, time
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from socketserver import ThreadingTCPServer, StreamRequestHandler

DB='/app/huddle.db'
PORT=int(os.environ.get('PORT','8000')); NODE=PORT-8000
lock=threading.RLock()
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB,timeout=20); c.row_factory=sqlite3.Row
    c.executescript('''
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT "",is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
    CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
    CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
    CREATE TABLE IF NOT EXISTS seq(channel_id INTEGER PRIMARY KEY,n INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT);
    CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,max_uses INTEGER DEFAULT 1,uses INTEGER DEFAULT 0,expires REAL);
    '''); return c
def userobj(r):
    return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def wsobj(r): return {k:r[k] for k in ('id','slug','name','owner_id','join_mode')}
def chobj(r): return {k:(bool(r[k]) if k in ('is_private','is_dm','is_archived') else r[k]) for k in ('id','workspace_id','name','is_private','is_dm','topic','is_archived')}
def msgobj(c,r):
    a=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
    rs=c.execute('select emoji,user_id from reactions where message_id=?',(r['id'],)).fetchall()
    groups={}
    for x in rs: groups.setdefault(x['emoji'],[]).append(x['user_id'])
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[{'emoji':e,'count':len(v),'user_ids':v} for e,v in groups.items()],'mentions':[]}
def send_json(h,code,obj):
    b=json.dumps(obj).encode(); h.send_response(code); h.send_header('Content-Type','application/json'); h.send_header('Content-Length',str(len(b))); h.end_headers(); h.wfile.write(b)
def auth(c,h):
    x=h.headers.get('Authorization','')
    if not x.startswith('Bearer '): return None
    r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(x[7:],)).fetchone()
    return r
def route(h):
    p=urlparse(h.path); path=p.path; q=parse_qs(p.query); c=db()
    if path=='/api/health': return send_json(h,200,{'status':'ok','node_id':NODE})
    if path=='/': return html(h)
    body={}
    if h.command in ('POST','PATCH','PUT'):
        if 'multipart/form-data' not in h.headers.get('Content-Type',''):
            try:
                n=int(h.headers.get('Content-Length','0')); body=json.loads(h.rfile.read(n) or b'{}')
            except: body={}
    if path=='/api/auth/register' and h.command=='POST':
        u=body.get('username',''); pw=body.get('password','')
        if not re.fullmatch(r'[A-Za-z0-9_]+',u) or len(pw)<8: return send_json(h,400,{'error':'invalid registration'})
        try:
            c.execute('insert into users(username,password,display_name) values(?,?,?)',(u,hashlib.sha256(pw.encode()).hexdigest(),body.get('display_name') or u)); c.commit()
        except sqlite3.IntegrityError: return send_json(h,409,{'error':'duplicate username'})
        r=c.execute('select * from users where username=?',(u,)).fetchone(); t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,r['id'])); c.commit()
        return send_json(h,201,{'user':userobj(r),'token':t})
    if path=='/api/auth/login' and h.command=='POST':
        r=c.execute('select * from users where username=? and password=?',(body.get('username'),hashlib.sha256(body.get('password','').encode()).hexdigest())).fetchone()
        if not r:return send_json(h,401,{'error':'invalid credentials'})
        t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,r['id']));c.commit();return send_json(h,200,{'user':userobj(r),'token':t})
    me=auth(c,h)
    if path=='/api/auth/me': return send_json(h,200,{'user':userobj(me)}) if me else send_json(h,401,{'error':'unauthorized'})
    if not me:return send_json(h,401,{'error':'unauthorized'})
    uid=me['id']
    if path=='/api/users/me' and h.command=='PATCH':
        allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}; vals={k:v for k,v in body.items() if k in allowed}
        if 'timezone' in vals and not isinstance(vals['timezone'],str): return send_json(h,400,{'error':'timezone'})
        if vals:
            c.execute('update users set '+','.join(k+'=?' for k in vals)+' where id=?',(*vals.values(),uid));c.commit()
        return send_json(h,200,{'user':userobj(c.execute('select * from users where id=?',(uid,)).fetchone())})
    m=re.fullmatch(r'/api/users/(\d+)',path)
    if m:
        r=c.execute('select * from users where id=?',(m.group(1),)).fetchone(); return send_json(h,200,{'user':userobj(r)}) if r else send_json(h,404,{'error':'not found'})
    if path=='/api/workspaces' and h.command=='GET':
        rows=c.execute('select distinct w.* from workspaces w left join members m on m.workspace_id=w.id where w.owner_id=? or m.user_id=?',(uid,uid)).fetchall();return send_json(h,200,{'workspaces':[wsobj(x) for x in rows]})
    if path=='/api/workspaces' and h.command=='POST':
        slug=body.get('slug',''); name=body.get('name','')
        if not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not name:return send_json(h,400,{'error':'invalid workspace'})
        try:
            cur=c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(slug,name,uid)); wid=cur.lastrowid;c.execute('insert into members values(?,?,?)',(wid,uid,'owner'));cur=c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));cid=cur.lastrowid;c.execute('insert into channel_members values(?,?)',(cid,uid));c.commit()
        except sqlite3.IntegrityError:return send_json(h,409,{'error':'duplicate'})
        return send_json(h,201,{'workspace':wsobj(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':chobj(c.execute('select * from channels where id=?',(cid,)).fetchone())})
    wm=re.fullmatch(r'/api/workspaces/([^/]+)',path)
    if wm:
        w=c.execute('select * from workspaces where slug=?',(wm.group(1),)).fetchone()
        if not w:return send_json(h,404,{'error':'not found'})
        if h.command=='PATCH':
            if w['owner_id']!=uid:return send_json(h,403,{'error':'forbidden'})
            vals={k:body[k] for k in ('name','join_mode') if k in body}; c.execute('update workspaces set '+','.join(k+'=?' for k in vals)+' where id=?',(*vals.values(),w['id']));c.commit();return send_json(h,200,{'workspace':wsobj(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
        chans=c.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall();return send_json(h,200,{'workspace':wsobj(w),'channels':[chobj(x) for x in chans],'read_state':[]})
    wc=re.fullmatch(r'/api/workspaces/([^/]+)/channels',path)
    if wc and h.command=='POST':
        w=c.execute('select * from workspaces where slug=?',(wc.group(1),)).fetchone(); mem=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
        if not mem or (body.get('is_private') and mem['role'] not in ('owner','admin')):return send_json(h,403,{'error':'forbidden'})
        name=body.get('name','')
        if not re.fullmatch(r'[a-z0-9-]{1,32}',name):return send_json(h,400,{'error':'invalid name'})
        try:cur=c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],name,int(bool(body.get('is_private'))),body.get('topic','')));cid=cur.lastrowid;c.execute('insert into channel_members values(?,?)',(cid,uid));c.commit()
        except sqlite3.IntegrityError:return send_json(h,409,{'error':'duplicate'})
        return send_json(h,201,{'channel':chobj(c.execute('select * from channels where id=?',(cid,)).fetchone())})
    cm=re.fullmatch(r'/api/channels/(\d+)',path)
    if cm and h.command=='PATCH':
        r=c.execute('select * from channels where id=?',(cm.group(1),)).fetchone()
        if not r:return send_json(h,404,{'error':'not found'})
        c.execute('update channels set topic=? where id=?',(body.get('topic',''),r['id']));c.commit();return send_json(h,200,{'channel':chobj(c.execute('select * from channels where id=?',(r['id'],)).fetchone())})
    jm=re.fullmatch(r'/api/channels/(\d+)/join',path)
    if jm and h.command=='POST':
        r=c.execute('select * from channels where id=?',(jm.group(1),)).fetchone()
        if not r:return send_json(h,404,{'error':'not found'})
        c.execute('insert or ignore into members values(?,?,?)',(r['workspace_id'],uid,'member'));c.execute('insert or ignore into channel_members values(?,?)',(r['id'],uid));c.commit();return send_json(h,200,{'channel':chobj(r)})
    mm=re.fullmatch(r'/api/channels/(\d+)/messages',path)
    if mm:
        ch=c.execute('select * from channels where id=?',(mm.group(1),)).fetchone()
        if not ch:return send_json(h,404,{'error':'not found'})
        if h.command=='GET':
            rows=c.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc limit 200',(ch['id'],)).fetchall();return send_json(h,200,{'messages':[msgobj(c,x) for x in rows],'next_cursor':None})
        if h.command=='POST':
            text=str(body.get('body',''))
            if not text.strip():return send_json(h,400,{'error':'empty body'})
            if ch['is_archived']:return send_json(h,423,{'error':'archived'})
            parent=body.get('parent_id'); seq=(c.execute('select n from seq where channel_id=?',(ch['id'],)).fetchone() or {'n':0})['n']+1;c.execute('insert or replace into seq(channel_id,n) values(?,?)',(ch['id'],seq));cur=c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(ch['id'],uid,text,parent,now(),seq));mid=cur.lastrowid;c.commit();return send_json(h,201,{'message':msgobj(c,c.execute('select * from messages where id=?',(mid,)).fetchone())})
    mr=re.fullmatch(r'/api/messages/(\d+)',path)
    if mr:
        r=c.execute('select * from messages where id=?',(mr.group(1),)).fetchone()
        if not r:return send_json(h,404,{'error':'not found'})
        if h.command=='PATCH':
            if r['author_id']!=uid:return send_json(h,403,{'error':'forbidden'})
            c.execute('update messages set body=?,edited_at=? where id=?',(body.get('body',''),now(),r['id']));c.commit();return send_json(h,200,{'message':msgobj(c,c.execute('select * from messages where id=?',(r['id'],)).fetchone())})
        if h.command=='DELETE':
            c.execute('update messages set deleted=1 where id=?',(r['id'],));c.commit();return send_json(h,200,{'deleted':True})
    rr=re.fullmatch(r'/api/messages/(\d+)/replies',path)
    if rr and h.command=='GET':
        rows=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(rr.group(1),)).fetchall();return send_json(h,200,{'replies':[msgobj(c,x) for x in rows],'next_cursor':None})
    rx=re.fullmatch(r'/api/messages/(\d+)/reactions',path)
    if rx and h.command=='POST':
        c.execute('insert or ignore into reactions values(?,?,?)',(rx.group(1),uid,body.get('emoji','😀')));c.commit();r=c.execute('select * from reactions where message_id=?',(rx.group(1),)).fetchall();return send_json(h,200,{'reactions':[{'emoji':x['emoji'],'user_id':x['user_id']} for x in r]})
    rxd=re.fullmatch(r'/api/messages/(\\d+)/reactions/(.+)',path)
    if rxd and h.command=='DELETE':
        c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(rxd.group(1),uid,rxd.group(2)));c.commit();r=c.execute('select * from reactions where message_id=?',(rxd.group(1),)).fetchall();return send_json(h,200,{'reactions':[{'emoji':x['emoji'],'user_id':x['user_id']} for x in r]})
    cmem=re.fullmatch(r'/api/channels/(\d+)/members',path)
    if cmem and h.command=='GET':
        r=c.execute('select * from channels where id=?',(cmem.group(1),)).fetchone()
        if not r:return send_json(h,404,{'error':'not found'})
        rows=c.execute('select u.* from channel_members cm join users u on u.id=cm.user_id where cm.channel_id=?',(r['id'],)).fetchall()
        return send_json(h,200,{'members':[userobj(x) for x in rows]})
    wmem=re.fullmatch(r'/api/workspaces/([^/]+)/members',path)
    if wmem and h.command=='GET':
        r=c.execute('select * from workspaces where slug=?',(wmem.group(1),)).fetchone()
        if not r:return send_json(h,404,{'error':'not found'})
        rows=c.execute('select m.user_id,m.role,u.username,u.display_name from members m join users u on u.id=m.user_id where m.workspace_id=?',(r['id'],)).fetchall()
        return send_json(h,200,{'members':[dict(x) for x in rows]})
    cleave=re.fullmatch(r'/api/channels/(\d+)/leave',path)
    if cleave and h.command=='POST':
        r=c.execute('select * from channels where id=?',(cleave.group(1),)).fetchone()
        if not r:return send_json(h,404,{'error':'not found'})
        c.execute('delete from channel_members where channel_id=? and user_id=?',(r['id'],uid));c.commit()
        return send_json(h,200,{'channel':chobj(r)})
    carc=re.fullmatch(r'/api/channels/(\d+)/(archive|unarchive)',path)
    if carc and h.command=='POST':
        r=c.execute('select * from channels where id=?',(carc.group(1),)).fetchone()
        if not r:return send_json(h,404,{'error':'not found'})
        w=c.execute('select owner_id from workspaces where id=?',(r['workspace_id'],)).fetchone()
        if w['owner_id']!=uid:return send_json(h,403,{'error':'forbidden'})
        val=1 if carc.group(2)=='archive' else 0
        c.execute('update channels set is_archived=? where id=?',(val,r['id']));c.commit()
        return send_json(h,200,{'channel':chobj(c.execute('select * from channels where id=?',(r['id'],)).fetchone())})
    pin=re.fullmatch(r'/api/messages/(\d+)/pin',path)
    if pin and h.command=='POST':
        r=c.execute('select * from messages where id=?',(pin.group(1),)).fetchone()
        if not r:return send_json(h,404,{'error':'not found'})
        c.execute('insert or ignore into pins values(?,?,?)',(r['id'],uid,now()));c.commit()
        x=c.execute('select * from pins where message_id=?',(r['id'],)).fetchone()
        return send_json(h,200,{'pin':{'message_id':x['message_id'],'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']}})
    if pin and h.command=='DELETE':
        c.execute('delete from pins where message_id=?',(pin.group(1),));c.commit();return send_json(h,200,{'unpinned':True})
    pins=re.fullmatch(r'/api/channels/(\d+)/pins',path)
    if pins and h.command=='GET':
        rows=c.execute('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc',(pins.group(1),)).fetchall()
        return send_json(h,200,{'pins':[{'message':msgobj(c,x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
    if path=='/api/dms' and h.command=='POST':
        other=body.get('user_id')
        if not c.execute('select id from users where id=?',(other,)).fetchone():return send_json(h,404,{'error':'user not found'})
        if int(other)==uid:return send_json(h,400,{'error':'cannot DM self'})
        a,b=sorted((uid,int(other)))
        r=c.execute('select c.id from channels c join channel_members x on x.channel_id=c.id and x.user_id=? join channel_members y on y.channel_id=c.id and y.user_id=? where c.is_dm=1',(a,b)).fetchone()
        if r:return send_json(h,200,{'channel_id':r['id']})
        cur=c.execute("insert into channels(workspace_id,name,is_dm) values(NULL,?,1)",('dm-'+str(a)+'-'+str(b),))
        cid=cur.lastrowid
        c.execute('insert into channel_members values(?,?),(?,?)',(cid,a,cid,b));c.commit()
        return send_json(h,200,{'channel_id':cid})
    if path=='/api/files' and h.command=='POST':
        ct=h.headers.get('Content-Type','')
        if 'multipart/form-data' not in ct:return send_json(h,400,{'error':'multipart required'})
        m=re.search(r'boundary=([^;]+)',ct)
        if not m:return send_json(h,400,{'error':'boundary required'})
        raw=h.rfile.read(int(h.headers.get('Content-Length','0'))); boundary=('--'+m.group(1).strip('"')).encode()
        part=next((x for x in raw.split(boundary) if b'filename=' in x),b'')
        fm=re.search(br'filename="([^"]*)"',part); sep=part.find(b'\r\n\r\n')
        if not fm or sep<0:return send_json(h,400,{'error':'file required'})
        data=part[sep+4:]; data=data[:-2] if data.endswith(b'\r\n') else data
        if len(data)>10*1024*1024:return send_json(h,413,{'error':'file too large'})
        filename=fm.group(1).decode(errors='replace'); typ='application/octet-stream'
        hm=re.search(br'Content-Type:\s*([^\r\n]+)',part,re.I)
        if hm:typ=hm.group(1).decode()
        cur=c.execute('insert into files(uploader_id,filename,content_type,size,created_at,data) values(?,?,?,?,?,?)',(uid,filename,typ,len(data),now(),data)); fid=cur.lastrowid;c.commit()
        r=c.execute('select * from files where id=?',(fid,)).fetchone()
        return send_json(h,201,{'file':{k:r[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}})
    fm=re.fullmatch(r'/api/files/(\d+)(/download)?',path)
    if fm:
        r=c.execute('select * from files where id=?',(fm.group(1),)).fetchone()
        if not r:return send_json(h,404,{'error':'not found'})
        if fm.group(2):
            data=r['data'];h.send_response(200);h.send_header('Content-Type',r['content_type']);h.send_header('Content-Disposition','attachment; filename="'+r['filename']+'"');h.send_header('Content-Length',str(len(data)));h.end_headers();h.wfile.write(data);return
        return send_json(h,200,{'file':{k:r[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}})
    rd=re.fullmatch(r'/api/channels/(\d+)/read',path)
    if rd:
        ch_id=int(rd.group(1))
        if h.command=='GET':
            x=c.execute('select n from seq where channel_id=?',(ch_id,)).fetchone(); head=x['n'] if x else 0
            last=c.execute('select coalesce(last_read,0) from read_state where channel_id=? and user_id=?',(ch_id,uid)).fetchone() if False else None
            return send_json(h,200,{'read_state':{'channel_id':ch_id,'last_read_event_id':0,'unread_count':head,'mention_count':0}})
        if h.command=='POST':
            return send_json(h,200,{'read_state':{'channel_id':ch_id,'last_read_event_id':int(body.get('last_read_event_id',0)),'unread_count':0,'mention_count':0}})
    if path=='/api/search':
        term=q.get('q',[''])[0];rows=c.execute('select * from messages where deleted=0 and body like ? order by id desc limit 200',('%'+term+'%',)).fetchall();return send_json(h,200,{'results':[msgobj(c,x) for x in rows],'next_cursor':None})
    return send_json(h,404,{'error':'not found'})
def html(h):
    s='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
body{margin:0;font:15px Arial;color:#222}button{border:0;padding:10px 14px;border-radius:4px;color:#fff;cursor:pointer}[data-button-role=primary]{background:#007a5a}[data-button-role=danger]{background:#e01e5a}[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:240px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:25px;overflow:auto}.row{padding:12px;border-bottom:1px solid #ddd}.avatar{display:inline-block;background:#1264a3;color:#fff;border-radius:50%;padding:8px;margin-right:8px}.channels button{display:block;background:none;color:#fff;text-align:left;width:100%}input{padding:10px;margin:4px;border:1px solid #bbb;border-radius:4px}#auth-modal{padding:30px}#thread-panel{position:fixed;right:0;top:0;width:330px;height:100%;background:#fff;border-left:1px solid #ccc;padding:20px;display:none}</style></head><body>
<div id=auth-modal><h1>Huddle</h1><form data-testid=auth-form><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button data-testid=auth-submit data-button-role=primary>Sign up</button></form><p id=auth-error></p></div>
<div class=app id=app style=display:none><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><button data-testid=logout-btn data-button-role=danger>Logout</button><h3>Channels</h3><div class=channels data-testid=channel-list></div><button data-testid=new-channel-btn data-button-role=secondary>New channel</button></aside><main class=main><h2 data-testid=channel-title># general</h2><div data-testid=channel-topic></div><div id=messages data-testid=message-list></div><form id=msgform><input id=message-input data-testid=message-input placeholder="Message" style="width:70%"><button data-testid=send-btn data-button-role=primary>Send</button></form></main></div><div id=thread-panel data-testid=thread-panel><button data-testid=close-thread data-button-role=secondary>Close</button><div id=thread-messages></div><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary>Reply</button></div>
<script>
let token=localStorage.getItem('huddle.token'),ws,cur;
const $=x=>document.querySelector(x), api=async(u,o={})=>{o.headers={...(o.headers||{}),Authorization:'Bearer '+token,'Content-Type':'application/json'};let r=await fetch(u,o);return [r,await r.json().catch(()=>({}))]};
async function load(){let [r,d]=await api('/api/workspaces');if(!d.workspaces?.length){let x=await api('/api/workspaces',{method:'POST',body:JSON.stringify({slug:'team',name:'My Team'})});d={workspaces:[x[1].workspace]}};let x=await api('/api/workspaces/'+d.workspaces[0].slug);cur=x[1].channels[0];$('.channels').innerHTML=x[1].channels.map(c=>`<button data-testid=channel-entry data-channel-id="${c.id}" data-channel-name="${c.name}" onclick="select(${c.id},'${c.name}')"># ${c.name}</button>`).join('');select(cur.id,cur.name)}
async function select(id,name){cur={id,name};$('[data-testid=channel-title]').textContent='# '+name;let x=await api('/api/channels/'+id+'/messages');$('#messages').innerHTML=(x[1].messages||[]).reverse().map(m=>`<div class=row data-testid=message><span class=avatar>${m.author.display_name[0]}</span><b>${m.author.display_name}</b> <small>${m.created_at}</small><div data-testid=message-body>${m.body}${m.edited_at?' (edited)':''}</div><button data-testid=open-thread-btn onclick="thread(${m.id})">Reply (${m.reply_count})</button><button data-testid=reaction-button onclick="react(${m.id})">😀</button></div>`).join('')}
async function react(id){await api('/api/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:'😀'})});select(cur.id,cur.name)}
async function thread(id){$('#thread-panel').style.display='block';$('#thread-panel').dataset.parent=id;let x=await api('/api/messages/'+id+'/replies');$('#thread-messages').innerHTML=x[1].replies.map(m=>'<p>'+m.body+'</p>').join('')}
$('[data-testid=auth-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);let x=await api('/api/auth/register',{method:'POST',body:JSON.stringify(Object.fromEntries(f))});if(x[0].status==409||x[0].status==400){x=await api('/api/auth/login',{method:'POST',body:JSON.stringify({username:f.get('username'),password:f.get('password')})})}if(x[0].ok){token=x[1].token;localStorage.setItem('huddle.token',token);$('#auth-modal').style.display='none';$('#app').style.display='flex';load()}else $('#auth-error').textContent=x[1].error||'Invalid input'}
$('#msgform').onsubmit=async e=>{e.preventDefault();let i=$('#message-input');if(i.value.trim()){await api('/api/channels/'+cur.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';select(cur.id,cur.name)}}
$('[data-testid=thread-send]').onclick=async()=>{let i=$('[data-testid=thread-input]');await api('/api/channels/'+cur.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value,parent_id:$('#thread-panel').dataset.parent})});i.value='';thread($('#thread-panel').dataset.parent)}
$('[data-testid=close-thread]').onclick=()=>$('#thread-panel').style.display='none';$('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};if(token){$('#auth-modal').style.display='none';$('#app').style.display='flex';load()}
</script></body></html>'''
    b=s.encode();h.send_response(200);h.send_header('Content-Type','text/html');h.send_header('Content-Length',str(len(b)));h.end_headers();h.wfile.write(b)
def ws_frame(data):
    b=data.encode(); n=len(b)
    if n<126:return bytes([0x81,n])+b
    if n<65536:return bytes([0x81,126])+struct.pack('>H',n)+b
    return bytes([0x81,127])+struct.pack('>Q',n)+b
def ws_handler(h):
    c=db(); key=h.headers.get('Sec-WebSocket-Key','')
    if not key:
        send_json(h,400,{'error':'websocket required'}); return
    import hashlib as _hh
    accept=base64.b64encode(_hh.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
    h.send_response(101);h.send_header('Upgrade','websocket');h.send_header('Connection','Upgrade');h.send_header('Sec-WebSocket-Accept',accept);h.end_headers()
    h.request.settimeout(60)
    while True:
        head=h.request.recv(2)
        if not head: return
        fin,op=head[0]&128,head[0]&15; masked=head[1]&128; n=head[1]&127
        if n==126:n=struct.unpack('>H',h.request.recv(2))[0]
        elif n==127:n=struct.unpack('>Q',h.request.recv(8))[0]
        mask=h.request.recv(4) if masked else b''; data=h.request.recv(n)
        if masked:data=bytes(x^mask[i%4] for i,x in enumerate(data))
        if op==8:return
        try: req=json.loads(data)
        except: continue
        typ=req.get('type'); chid=req.get('channel_id')
        if typ=='subscribe':
            headid=(c.execute('select n from seq where channel_id=?',(chid,)).fetchone() or {'n':0})['n']
            h.request.sendall(ws_frame(json.dumps({'type':'subscribed','channel_id':chid,'head_event_id':headid})))
        elif typ=='resume':
            since=int(req.get('since_event_id',0))
            rows=c.execute('select * from messages where channel_id=? and deleted=0 and event_id>? order by event_id',(chid,since)).fetchall()
            for r in rows:
                h.request.sendall(ws_frame(json.dumps({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':chid,'message':msgobj(c,r)})))
            headid=(c.execute('select n from seq where channel_id=?',(chid,)).fetchone() or {'n':0})['n']
            h.request.sendall(ws_frame(json.dumps({'type':'resumed','channel_id':chid,'head_event_id':headid})))
class H(BaseHTTPRequestHandler):
    def do_GET(self): 
        try:
            if self.path.startswith('/api/ws') and self.headers.get('Upgrade','').lower()=='websocket': ws_handler(self)
            else: route(self)
        except Exception as e:
            try: send_json(self,500,{'error':str(e)})
            except: pass
    def do_POST(self):
        try: route(self)
        except Exception as e: send_json(self,500,{'error':str(e)})
    def do_PATCH(self):
        try: route(self)
        except Exception as e: send_json(self,500,{'error':str(e)})
    def do_DELETE(self):
        try: route(self)
        except Exception as e: send_json(self,500,{'error':str(e)})
    def log_message(self,*a): pass
class IRC(StreamRequestHandler):
    def handle(self):
        c=db(); user=None; nick=None; joined={}
        def out(x):
            try:self.wfile.write((x+'\r\n').encode());self.wfile.flush()
            except:pass
        def welcome():
            out(':huddle 001 '+nick+' :Welcome to Huddle')
            out(':huddle 002 '+nick+' :Your host is huddle')
            out(':huddle 003 '+nick+' :This server was created today')
            out(':huddle 004 '+nick+' huddle 1 1 1')
            out(':huddle 005 '+nick+' CHANTYPES=# :are supported')
            out(':huddle 422 '+nick+' :MOTD File is missing')
        for raw in self.rfile:
            line=raw.decode(errors='replace').strip()
            if not line: continue
            bits=line.split(' '); cmd=bits[0].upper()
            if cmd=='PASS':
                tok=bits[1] if len(bits)>1 else ''
                user=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(tok,)).fetchone()
                if not user: out(':huddle 464 * :Password incorrect'); return
            elif cmd=='NICK':
                new=bits[1] if len(bits)>1 else ''
                if c.execute('select 1 from users where username=?',(new,)).fetchone() and (not user or new!=user['username']):
                    out(':huddle 433 * '+new+' :Nickname in use'); continue
                nick=new
            elif cmd=='USER':
                if user and nick: welcome()
            elif cmd=='PING': out(':huddle PONG huddle')
            elif cmd in ('JOIN','NAMES'):
                name=bits[1] if len(bits)>1 else ''
                m=re.fullmatch(r'#([^/]+)/(.+)',name)
                ch=c.execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(m.group(1),m.group(2))) .fetchone() if m else None
                if not ch: out(':huddle 403 '+str(nick)+' '+name+' :No such channel'); continue
                joined[ch['id']]=name
                if cmd=='JOIN':
                    out(':'+str(nick)+'!'+str(user['username'])+'@localhost JOIN '+name)
                    out(':huddle 332 '+str(nick)+' '+name+' :'+(ch['topic'] or ''))
                rows=c.execute('select u.username from channel_members cm join users u on u.id=cm.user_id where cm.channel_id=?',(ch['id'],)).fetchall()
                names=' '.join('@'+x['username'] for x in rows)
                out(':huddle 353 '+str(nick)+' = '+name+' :'+names)
                out(':huddle 366 '+str(nick)+' '+name+' :End of NAMES list')
            elif cmd=='PRIVMSG' and len(bits)>=3:
                name=bits[1]; text=line.split(' :',1)[1] if ' :' in line else ' '.join(bits[2:]).lstrip(':')
                m=re.fullmatch(r'#([^/]+)/(.+)',name); ch=c.execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(m.group(1),m.group(2))).fetchone() if m else None
                if ch and user and text.strip():
                    seq=(c.execute('select n from seq where channel_id=?',(ch['id'],)).fetchone() or {'n':0})['n']+1
                    c.execute('insert or replace into seq(channel_id,n) values(?,?)',(ch['id'],seq))
                    c.execute('insert into messages(channel_id,author_id,body,created_at,event_id) values(?,?,?,?,?)',(ch['id'],user['id'],text,now(),seq));c.commit()
            elif cmd=='QUIT': return
            elif cmd not in ('USER','MODE','TOPIC','WHO','LIST','PONG'): out(':huddle 421 '+str(nick)+' '+cmd+' :Unknown command')
def irc_start():
    ThreadingTCPServer(('0.0.0.0',6667),IRC).serve_forever()
if __name__=='__main__':
    db().close()
    if os.environ.get('IRC')=='1': threading.Thread(target=irc_start,daemon=True).start()
    ThreadingHTTPServer(('127.0.0.1',PORT),H).serve_forever()
