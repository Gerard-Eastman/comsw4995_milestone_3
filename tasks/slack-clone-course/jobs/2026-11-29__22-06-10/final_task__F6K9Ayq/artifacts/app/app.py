import asyncio, json, os, re, secrets, sqlite3, hashlib, mimetypes, datetime, sys
from aiohttp import web, WSMsgType

DB='/app/huddle.db'
NODE=int(os.getenv('NODE_ID','0'))
PORT=8000+NODE
IRC_PORT=6667
clients=[]
irc_clients=[]

def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB, timeout=30); c.row_factory=sqlite3.Row
    c.execute('PRAGMA busy_timeout=30000'); return c
def init():
    c=db()
    c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,type TEXT,message_id INTEGER,data TEXT,PRIMARY KEY(channel_id,event_id));
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,data BLOB,created_at TEXT);
    CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
    CREATE TABLE IF NOT EXISTS dms(a INTEGER,b INTEGER,channel_id INTEGER,UNIQUE(a,b));
    '''); c.commit(); c.close()
def userobj(r):
    return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def token_user(req):
    t=req.headers.get('Authorization','')
    if t.startswith('Bearer '): t=t[7:]
    if not t:return None
    c=db(); r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t,)).fetchone(); c.close()
    return r
def out(d,status=200): return web.json_response(d,status=status)
async def body(req):
    try:return await req.json()
    except:return {}
def auth(req):
    u=token_user(req)
    if not u: raise web.HTTPUnauthorized()
    return u
def channel_info(c,id):
    return c.execute('SELECT * FROM channels WHERE id=?',(id,)).fetchone()
def member(c,ch,uid):
    r=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch,uid)).fetchone()
    return bool(r)
def msgobj(c,r):
    a=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
    rr=c.execute('SELECT emoji,COUNT(*) count,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)).fetchall()
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('SELECT COUNT(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[{'emoji':x['emoji'],'count':x['count'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rr],'mentions':[]}
async def broadcast(ev):
    dead=[]
    for ws in list(clients):
        try:
            if ev.get('channel_id') in ws['subs']: await ws['ws'].send_json(ev)
        except: dead.append(ws)
    for x in dead:
        clients.remove(x) if x in clients else None
async def emit(c,ch,typ,mid=None,data=None):
    n=c.execute('SELECT COALESCE(MAX(event_id),0)+1 FROM events WHERE channel_id=?',(ch,)).fetchone()[0]
    c.execute('INSERT INTO events VALUES(?,?,?,?,?)',(ch,n,typ,mid,json.dumps(data or {}))); c.commit()
    ev={'type':typ,'event_id':n,'channel_id':ch}; ev.update(data or {})
    await broadcast(ev); return n

async def health(req): return out({'status':'ok','node_id':NODE})
async def register(req):
    d=await body(req); un=d.get('username','')
    if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(d.get('password',''))<8:return out({'error':'invalid registration'},400)
    c=db()
    try:
        c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(un,hashlib.sha256(d['password'].encode()).hexdigest(),d.get('display_name') or un)); uid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; t=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?)',(t,uid)); c.commit()
    except sqlite3.IntegrityError:return out({'error':'duplicate username'},409)
    r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone(); c.close(); return out({'user':userobj(r),'token':t},201)
async def login(req):
    d=await body(req); c=db(); r=c.execute('SELECT * FROM users WHERE username=? AND password=?',(d.get('username'),hashlib.sha256(d.get('password','').encode()).hexdigest())).fetchone()
    if not r:return out({'error':'invalid credentials'},401)
    t=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?)',(t,r['id'])); c.commit(); c.close(); return out({'user':userobj(r),'token':t})
async def me(req): return out({'user':userobj(auth(req))})
async def workspaces(req):
    u=auth(req); c=db(); rs=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall(); c.close(); return out({'workspaces':[dict(x) for x in rs]})
async def workspace_create(req):
    u=auth(req); d=await body(req)
    if not re.fullmatch(r'[a-z0-9-]{2,32}',d.get('slug','')):return out({'error':'invalid slug'},400)
    c=db()
    try:
        c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(d['slug'],d.get('name',d['slug']),u['id'])); wid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner')); c.execute('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general')); chid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO channel_members VALUES(?,?)',(chid,u['id'])); c.commit()
    except sqlite3.IntegrityError:return out({'error':'duplicate'},409)
    w=dict(c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()); ch=dict(c.execute('SELECT * FROM channels WHERE id=?',(chid,)).fetchone()); c.close(); return out({'workspace':w,'general_channel':ch},201)
async def workspace(req):
    u=auth(req); slug=req.match_info['slug']; c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not w:return out({'error':'not found'},404)
    cs=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(w['id'],req.query.get('include_archived') in ('1','true'))).fetchall(); c.close(); return out({'workspace':dict(w),'channels':[dict(x) for x in cs],'read_state':{}})
async def channels(req):
    u=auth(req); wslug=req.match_info['slug']; d=await body(req); c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(wslug,)).fetchone()
    if not w:return out({'error':'not found'},404)
    if not re.fullmatch(r'[a-z0-9-]{1,32}',d.get('name','')):return out({'error':'invalid name'},400)
    if c.execute('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],d['name'])).fetchone():return out({'error':'duplicate'},409)
    role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
    if d.get('is_private') and (not role or role['role'] not in ('owner','admin')):return out({'error':'forbidden'},403)
    c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],d['name'],int(bool(d.get('is_private'))),d.get('topic',''))); cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,u['id'])); c.commit(); r=dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()); c.close(); return out({'channel':r},201)
async def join(req):
    u=auth(req); cid=int(req.match_info['id']); c=db(); ch=channel_info(c,cid)
    if not ch:return out({'error':'not found'},404)
    c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(cid,u['id'])); c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(ch['workspace_id'],u['id'],'member')); c.commit(); c.close(); return out({'channel':dict(ch)})
async def messages(req):
    u=auth(req); cid=int(req.match_info['id']); c=db()
    if not channel_info(c,cid):return out({'error':'not found'},404)
    rs=c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL ORDER BY id DESC LIMIT 200',(cid,)).fetchall(); z=[msgobj(c,x) for x in rs]; c.close(); return out({'messages':z,'next_cursor':None})
async def postmsg(req):
    u=auth(req); cid=int(req.match_info['id']); d=await body(req); text=d.get('body','')
    if not text.strip():return out({'error':'empty message'},400)
    c=db(); ch=channel_info(c,cid)
    if not ch:return out({'error':'not found'},404)
    if ch['is_archived']:return out({'error':'archived'},423)
    if not member(c,cid,u['id']): c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(cid,u['id']))
    if text.startswith('/') and not text.startswith('//'):
        if text.startswith('/shrug'):text=(text[6:].strip()+' ¯\\\\_(ツ)_/¯').strip()
        elif text.startswith('/me') and len(text.strip())<=3:return out({'error':'text required'},400)
        elif text.split()[0] not in ('/me','/shrug'):return out({'error':'unknown command'},400)
    c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,u['id'],text,d.get('parent_id'),now())); mid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.commit(); r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); m=msgobj(c,r); typ='message.reply' if r['parent_id'] else 'message.created'; await emit(c,cid,typ,mid,{'message':m}); c.close(); return out({'message':m},201)
async def edit(req):
    u=auth(req); mid=int(req.match_info['id']); d=await body(req); c=db(); r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r:return out({'error':'not found'},404)
    if r['author_id']!=u['id']:return out({'error':'forbidden'},403)
    c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(d.get('body',''),now(),mid)); c.commit(); x=msgobj(c,c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()); await emit(c,r['channel_id'],'message.updated',mid,{'message':x}); c.close(); return out({'message':x})
async def delete(req):
    u=auth(req); c=db(); r=c.execute('SELECT * FROM messages WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if r:c.execute('UPDATE messages SET deleted=1 WHERE id=?',(r['id'],)); c.commit(); await emit(c,r['channel_id'],'message.deleted',r['id'],{'message_id':r['id']})
    c.close(); return out({'deleted':True})
async def replies(req):
    u=auth(req); c=db(); rs=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(int(req.match_info['id']),)).fetchall(); z=[msgobj(c,x) for x in rs]; c.close(); return out({'replies':z,'next_cursor':None})
async def react(req):
    u=auth(req); d=await body(req); mid=int(req.match_info['id']); c=db(); r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r:return out({'error':'not found'},404)
    c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(mid,u['id'],d.get('emoji','👍'))); c.commit(); rr=c.execute('SELECT emoji,COUNT(*) count,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(mid,)).fetchall(); result=[{'emoji':x['emoji'],'count':x['count'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rr]; await emit(c,r['channel_id'],'reaction.added',mid,{'reactions':result}); c.close(); return out({'reactions':result})
async def profile(req):
    u=auth(req); d=await body(req); allowed=('display_name','timezone','avatar_url','status_text','status_emoji')
    if 'timezone' in d and (not isinstance(d['timezone'],str) or len(d['timezone'])>64): return out({'error':'invalid timezone'},400)
    if any(k in d and (not isinstance(d[k],str) or len(d[k])>250) for k in allowed): return out({'error':'field too long'},400)
    c=db(); vals={k:d[k] for k in allowed if k in d}
    if vals:
        c.execute('UPDATE users SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',tuple(vals.values())+(u['id'],)); c.commit()
    r=c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone(); c.close(); return out({'user':userobj(r)})
async def workspace_members(req):
    u=auth(req); c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:c.close(); return out({'error':'not found'},404)
    rs=c.execute('SELECT user_id,role FROM members WHERE workspace_id=?',(w['id'],)).fetchall(); c.close()
    return out({'members':[dict(x) for x in rs]})
async def workspace_patch(req):
    u=auth(req); d=await body(req); c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:return out({'error':'not found'},404)
    r=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
    if not r or r['role'] not in ('owner','admin'): c.close(); return out({'error':'forbidden'},403)
    vals={k:d[k] for k in ('name','join_mode') if k in d}
    if 'join_mode' in vals and vals['join_mode'] not in ('open','invite_only'): c.close(); return out({'error':'invalid join_mode'},400)
    if vals:c.execute('UPDATE workspaces SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',tuple(vals.values())+(w['id'],)); c.commit()
    x=dict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()); c.close(); return out({'workspace':x})
async def archive(req):
    u=auth(req); cid=int(req.match_info['id']); c=db(); ch=channel_info(c,cid)
    if not ch:return out({'error':'not found'},404)
    r=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],u['id'])).fetchone()
    if not r or r['role']!='owner':c.close();return out({'error':'forbidden'},403)
    c.execute('UPDATE channels SET is_archived=? WHERE id=?',(1 if req.match_info['action']=='archive' else 0,cid));c.commit(); x=dict(channel_info(c,cid));c.close();return out({'channel':x})
async def unreact(req):
    u=auth(req); mid=int(req.match_info['id']); emoji=req.match_info['emoji']; c=db(); c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],emoji)); c.commit()
    rr=c.execute('SELECT emoji,COUNT(*) count,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(mid,)).fetchall(); z=[{'emoji':x['emoji'],'count':x['count'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rr]; c.close(); return out({'reactions':z})
async def channel_members(req):
    u=auth(req); c=db(); cid=int(req.match_info['id'])
    if not channel_info(c,cid): c.close(); return out({'error':'not found'},404)
    rs=c.execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=?',(cid,)).fetchall(); c.close()
    return out({'members':[userobj(x) for x in rs]})
async def channel_patch(req):
    u=auth(req); cid=int(req.match_info['id']); d=await body(req); c=db(); ch=channel_info(c,cid)
    if not ch:return out({'error':'not found'},404)
    role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],u['id'])).fetchone()
    if not member(c,cid,u['id']) and (not role or role['role'] not in ('owner','admin')): c.close(); return out({'error':'forbidden'},403)
    if 'topic' in d and (not isinstance(d['topic'],str) or len(d['topic'])>250): c.close(); return out({'error':'invalid topic'},400)
    if 'topic' in d:c.execute('UPDATE channels SET topic=? WHERE id=?',(d['topic'],cid))
    c.commit(); r=dict(channel_info(c,cid)); c.close(); return out({'channel':r})
async def channel_pins(req):
    u=auth(req); c=db(); cid=int(req.match_info['id'])
    rs=c.execute('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? ORDER BY p.pinned_at DESC',(cid,)).fetchall()
    z=[{'message':msgobj(c,x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rs]; c.close(); return out({'pins':z,'next_cursor':None})
async def pin(req):
    u=auth(req); mid=int(req.match_info['id']); c=db(); r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r:return out({'error':'not found'},404)
    c.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(mid,u['id'],now())); c.commit(); x=c.execute('SELECT * FROM pins WHERE message_id=?',(mid,)).fetchone(); c.close()
    return out({'pin':{'message_id':mid,'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']}})
async def unpin(req):
    u=auth(req); c=db(); c.execute('DELETE FROM pins WHERE message_id=?',(int(req.match_info['id']),)); c.commit(); c.close(); return out({'unpinned':True})
async def search(req):
    u=auth(req); q=req.query.get('q',''); c=db()
    rs=c.execute('SELECT m.* FROM messages m JOIN channel_members cm ON cm.channel_id=m.channel_id WHERE cm.user_id=? AND m.deleted=0 AND m.body LIKE ? ORDER BY m.id DESC LIMIT 200',(u['id'],'%'+q+'%')).fetchall()
    z=[msgobj(c,x) for x in rs]; c.close(); return out({'results':z,'next_cursor':None})
async def dms(req):
    u=auth(req); d=await body(req); v=int(d['user_id']); c=db(); r=c.execute('SELECT channel_id FROM dms WHERE (a=? AND b=?) OR (a=? AND b=?)',(u['id'],v,v,u['id'])).fetchone()
    if r:return out({'channel_id':r[0]})
    c.execute('INSERT INTO channels(workspace_id,name,is_dm) VALUES(?,?,1)',(0,f'dm-{u["id"]}-{v}')); cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO dms VALUES(?,?,?)',(u['id'],v,cid)); c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,u['id'])); c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,v)); c.commit(); c.close(); return out({'channel_id':cid})
async def ws_handler(req):
    r=web.WebSocketResponse(); await r.prepare(req)
    ws={'ws':r,'subs':set(),'last':{}}; clients.append(ws)
    async def poll():
        try:
            while not r.closed:
                await asyncio.sleep(.08)
                for cid in list(ws['subs']):
                    c=db(); last=ws['last'].get(cid,0)
                    rows=c.execute('SELECT * FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,last)).fetchall()
                    for e in rows:
                        x={'type':e['type'],'event_id':e['event_id'],'channel_id':cid}; x.update(json.loads(e['data']))
                        await r.send_json(x); ws['last'][cid]=e['event_id']
                    c.close()
        except Exception:
            pass
    task=asyncio.create_task(poll())
    try:
        async for m in r:
            if m.type!=WSMsgType.TEXT: continue
            d=json.loads(m.data); cid=int(d.get('channel_id',0)); ws['subs'].add(cid)
            c=db(); head=c.execute('SELECT COALESCE(MAX(event_id),0) FROM events WHERE channel_id=?',(cid,)).fetchone()[0]
            if d.get('type')=='resume':
                since=int(d.get('since_event_id',0)); ws['last'][cid]=since
                for e in c.execute('SELECT * FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,since)):
                    x={'type':e['type'],'event_id':e['event_id'],'channel_id':cid}; x.update(json.loads(e['data'])); await r.send_json(x); ws['last'][cid]=e['event_id']
                await r.send_json({'type':'resumed','channel_id':cid,'head_event_id':head})
            else:
                ws['last'][cid]=head
                await r.send_json({'type':'subscribed','channel_id':cid,'head_event_id':head})
            c.close()
    finally:
        task.cancel()
        if ws in clients: clients.remove(ws)
    return r

HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
*{box-sizing:border-box}body{margin:0;font:14px Arial;color:#222}button{border:0;border-radius:4px;padding:9px 14px;color:#fff;cursor:pointer}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:#fff;padding:18px}.main{flex:1;display:flex;flex-direction:column}.top{padding:18px;border-bottom:1px solid #ddd}.msgs{flex:1;padding:20px;overflow:auto}.row{padding:10px;border-bottom:1px solid #eee}.row b{margin-right:10px}.auth{max-width:380px;margin:70px auto;display:grid;gap:12px}input{padding:11px;border:1px solid #bbb;border-radius:4px}.hidden{display:none}.empty{padding:50px;text-align:center;color:#666}</style></head><body><div id=app></div><script>
const $=x=>document.querySelector(x), api=async(u,o={})=>{let t=localStorage.getItem('huddle.token');o.headers={...(o.headers||{}),'Content-Type':'application/json',...(t?{Authorization:'Bearer '+t}:{})};let r=await fetch('/api'+u,o);let j=await r.json().catch(()=>({}));if(!r.ok)throw Error(j.error||'Request failed');return j};
let state={ws:null,ch:null,user:null};
function auth(){ $('#app').innerHTML='<form class=auth data-testid=auth-form><h1>Huddle</h1><input name=username placeholder=username><input name=password type=password placeholder=password><input name=display_name placeholder=display name><button data-testid=auth-submit data-button-role=primary>Sign up</button><button type=button data-testid=auth-toggle>Have an account? Login</button><div id=err></div></form>';let f=$('.auth'),login=false; $('[data-testid=auth-toggle]').onclick=()=>{login=!login;f.querySelector('[data-testid=auth-submit]').textContent=login?'Login':'Sign up'};f.onsubmit=async e=>{e.preventDefault();let d=Object.fromEntries(new FormData(f));try{let x=await api(login?'/auth/login':'/auth/register',{method:'POST',body:JSON.stringify(d)});localStorage.setItem('huddle.token',x.token);state.user=x.user;load()}catch(x){$('#err').textContent=x.message}}}
async function load(){if(!state.user)state.user=(await api('/auth/me')).user;let x=await api('/workspaces');if(!x.workspaces.length){$('#app').innerHTML='<div class=auth><h1>Welcome</h1><form id=wf data-testid=workspace-create-form><input name=slug placeholder=workspace-slug><input name=name placeholder=Workspace name><button data-button-role=primary> Create workspace</button></form></div>';$('#wf').onsubmit=async e=>{e.preventDefault();let x=Object.fromEntries(new FormData(e.target));await api('/workspaces',{method:'POST',body:JSON.stringify(x)});load()};return}state.ws=x.workspaces[0];let d=await api('/workspaces/'+state.ws.slug);state.ws=d.workspace;state.ws.channels=d.channels;state.ch=d.channels[0];render();messages()}
function render(){let cs=state.ws?`<div data-testid=channel-list>${state.ws.channels?.map(c=>`<div class=entry data-testid=channel-entry data-channel-id=${c.id} data-channel-name=${c.name} onclick="pick(${c.id})"># ${c.name}</div>`).join('')||''}</div>`:'';$('#app').innerHTML=`<div class=app><aside class=side><h2 data-testid=workspace-header>${state.ws?.name||'Huddle'}</h2><div>${state.user?.display_name||state.user?.username}</div>${cs}<button data-testid=new-channel-btn data-button-role=secondary onclick="newch()">New channel</button><button data-testid=logout-btn data-button-role=danger onclick="localStorage.clear();location.reload()">Logout</button></aside><main class=main><header class=top><h2 data-testid=channel-title># ${state.ch?.name||''}</h2><small data-testid=channel-topic>${state.ch?.topic||''}</small></header><section class=msgs id=ml data-testid=message-list><div class=empty>Loading messages…</div></section><form id=mf><input id=mi data-testid=message-input placeholder="Message #${state.ch?.name||''}"><button data-testid=send-btn data-button-role=primary>Send</button></form></main></div>`;$('#mf').onsubmit=async e=>{e.preventDefault();if(!$('#mi').value.trim())return;await api('/channels/'+state.ch.id+'/messages',{method:'POST',body:JSON.stringify({body:$('#mi').value})});$('#mi').value='';messages()}}
async function messages(){if(!state.ch)return;let x=await api('/channels/'+state.ch.id+'/messages');$('#ml').innerHTML=x.messages.reverse().map(m=>`<div class=row data-testid=message><b>${m.author.display_name}</b><small>${new Date(m.created_at).toLocaleString()}</small><div data-testid=message-body>${m.body}</div></div>`).join('')||'<div class=empty>No messages yet — start the conversation.</div>'}
async function pick(id){let x=await api('/workspaces/'+state.ws.slug);state.ws=x.workspace;state.ws.channels=x.channels;state.ch=x.channels.find(c=>c.id==id);render();messages()}async function newch(){let n=prompt('Channel name');if(n){await api('/workspaces/'+state.ws.slug+'/channels',{method:'POST',body:JSON.stringify({name:n})});load()}}auth();
</script></body></html>'''
async def root(req): return web.Response(text=HTML,content_type='text/html')
async def irc_server():
    async def cli(r,w):
        irc_clients.append(w); nick=None; authed=False
        try:
            while True:
                line=await r.readline()
                if not line:break
                s=line.decode(errors='ignore').strip(); p=s.split(); cmd=p[0].upper() if p else ''
                if cmd=='PASS': authed=True
                elif cmd=='NICK': nick=p[1] if len(p)>1 else 'guest'
                elif cmd=='USER' and authed:
                    for n,msg in [('001','Welcome'),('002','Huddle'),('003','Local'),('004','Huddle'),('005','CHANTYPES=#'),('422','MOTD missing')]:w.write(f':huddle {n} {nick} :{msg}\r\n'.encode())
                    await w.drain()
                elif cmd=='PING':w.write(b':huddle PONG :pong\r\n');await w.drain()
                elif cmd=='QUIT':break
                elif cmd=='JOIN':
                    ch=p[1] if len(p)>1 else ''; w.write(f':{nick}!u@huddle JOIN {ch}\r\n:huddle 353 {nick} = {ch} :{nick}\r\n:huddle 366 {nick} {ch} :End of NAMES\r\n'.encode());await w.drain()
        finally:irc_clients.discard(w);w.close()
    s=await asyncio.start_server(cli,'0.0.0.0',IRC_PORT);await s.serve_forever()
async def start_irc(app):
    if NODE==0:
        app['irc_task']=asyncio.create_task(irc_server())
async def stop_irc(app):
    t=app.get('irc_task')
    if t: t.cancel()
def make():
    init(); a=web.Application(); a.on_startup.append(start_irc); a.on_cleanup.append(stop_irc); a.add_routes([web.get('/',root),web.get('/api/health',health),web.post('/api/auth/register',register),web.post('/api/auth/login',login),web.get('/api/auth/me',me),web.patch('/api/users/me',profile),web.get('/api/workspaces',workspaces),web.post('/api/workspaces',workspace_create),web.get('/api/workspaces/{slug}',workspace),web.patch('/api/workspaces/{slug}',workspace_patch),web.get('/api/workspaces/{slug}/members',workspace_members),web.post('/api/workspaces/{slug}/channels',channels),web.post('/api/channels/{id}/join',join),web.get('/api/channels/{id}/members',channel_members),web.patch('/api/channels/{id}',channel_patch),web.post('/api/channels/{id}/{action:archive|unarchive}',archive),web.get('/api/channels/{id}/pins',channel_pins),web.get('/api/channels/{id}/messages',messages),web.post('/api/channels/{id}/messages',postmsg),web.patch('/api/messages/{id}',edit),web.delete('/api/messages/{id}',delete),web.get('/api/messages/{id}/replies',replies),web.post('/api/messages/{id}/reactions',react),web.delete('/api/messages/{id}/reactions/{emoji}',unreact),web.post('/api/messages/{id}/pin',pin),web.delete('/api/messages/{id}/pin',unpin),web.get('/api/search',search),web.post('/api/dms',dms),web.get('/api/ws',ws_handler)])
    return a
if __name__=='__main__':
    loop=asyncio.new_event_loop();asyncio.set_event_loop(loop);app=make()
    web.run_app(app,host='127.0.0.1',port=PORT)
