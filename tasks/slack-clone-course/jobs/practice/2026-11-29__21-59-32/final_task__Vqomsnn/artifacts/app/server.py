import asyncio, hashlib, json, os, re, secrets, sqlite3, sys
from zoneinfo import ZoneInfo
from datetime import datetime, timezone
from aiohttp import web, WSMsgType

DB='/app/data/huddle.sqlite3'
PORT=int(os.environ.get('PORT','8000'))
NODE=(PORT-8000)//1
clients=set()
seen_events=set()
poll_task=None
def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB, timeout=30, check_same_thread=False)
    c.row_factory=sqlite3.Row
    return c
def init():
    for attempt in range(30):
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
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS attachments(message_id INTEGER,file_id INTEGER UNIQUE);
    CREATE TABLE IF NOT EXISTS read_states(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
    CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
    CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,kind TEXT,payload TEXT,PRIMARY KEY(channel_id,event_id));
    '''); c.commit(); c.close(); return
        except sqlite3.OperationalError as e:
            try: c.close()
            except: pass
            if 'locked' not in str(e).lower() or attempt == 29: raise
            import time; time.sleep(0.2)
def user_obj(r):
    return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def channel_obj(r):
    return {k:(bool(r[k]) if k in ('is_private','is_dm','is_archived') else r[k]) for k in ('id','workspace_id','name','is_private','is_dm','topic','is_archived')}
def message_obj(c,r):
    u=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
    rx=[]
    for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)):
        ids=[z['user_id'] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(r['id'],x['emoji']))]
        rx.append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
    replies=c.execute('select count(*) n from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()['n']
    try:
        fs=[dict(x) for x in c.execute('select f.id,f.uploader_id,f.filename,f.content_type,f.size,f.created_at from files f join attachments a on a.file_id=f.id where a.message_id=?',(r['id'],)).fetchall()]
    except sqlite3.OperationalError: fs=[]
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_obj(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':replies,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':fs,'reactions':rx,'mentions':[]}
async def broadcast(frame):
    key=(frame.get('channel_id'),frame.get('event_id'))
    if key in seen_events:return
    seen_events.add(key)
    for ws in list(clients):
        try:
            if ws.closed: clients.discard(ws); continue
            await ws.send_json(frame)
        except: clients.discard(ws)
async def poll_events():
    while True:
        try:
            c=db()
            rows=c.execute('select channel_id,event_id,kind,payload from events order by channel_id,event_id desc limit 500').fetchall()
            c.close()
            for r in reversed(rows):
                await broadcast({'type':r['kind'],'event_id':r['event_id'],'channel_id':r['channel_id'],**json.loads(r['payload'])})
        except Exception:
            pass
        await asyncio.sleep(0.12)
async def emit(channel_id,kind,payload):
    for attempt in range(20):
        try:
            c=db(); row=c.execute('select coalesce(max(event_id),0)+1 n from events where channel_id=?',(channel_id,)).fetchone()
            eid=row['n']; c.execute('insert into events values(?,?,?,?)',(channel_id,eid,kind,json.dumps(payload))); c.commit(); c.close(); break
        except (sqlite3.OperationalError, sqlite3.IntegrityError) as e:
            try:c.close()
            except:pass
            if isinstance(e,sqlite3.OperationalError) and 'locked' not in str(e).lower(): raise
            if attempt==19: raise
            await asyncio.sleep(0.03)
    frame={'type':kind,'event_id':eid,'channel_id':channel_id,**payload}
    await broadcast(frame)
    return eid
def auth(req):
    h=req.headers.get('Authorization','')
    tok=h[7:] if h.lower().startswith('bearer ') else ''
    c=db(); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(tok,)).fetchone(); c.close()
    return r
def out(data,status=200): return web.json_response(data,status=status)
async def health(req): return out({'status':'ok','node_id':NODE})
async def register(req):
    b=await req.json(); un=b.get('username',''); pw=b.get('password','')
    if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return out({'error':'invalid registration'},400)
    c=db()
    try:
        c.execute('insert into users(username,password,display_name) values(?,?,?)',(un,pw,b.get('display_name') or un)); uid=c.execute('select last_insert_rowid() x').fetchone()['x']; tok=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(tok,uid))
        c.commit(); r=c.execute('select * from users where id=?',(uid,)).fetchone(); return out({'user':user_obj(r),'token':tok},201)
    except sqlite3.IntegrityError:return out({'error':'duplicate username'},409)
    finally:c.close()
async def login(req):
    b=await req.json(); c=db(); r=c.execute('select * from users where username=? and password=?',(b.get('username'),b.get('password'))).fetchone()
    if not r:c.close(); return out({'error':'invalid credentials'},401)
    tok=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(tok,r['id'])); c.commit(); c.close(); return out({'user':user_obj(r),'token':tok})
async def me(req):
    r=auth(req); return out({'user':user_obj(r)}) if r else out({'error':'unauthorized'},401)
async def workspaces(req):
    r=auth(req)
    if not r:return out({'error':'unauthorized'},401)
    c=db(); rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(r['id'],)).fetchall(); c.close()
    return out({'workspaces':[dict(x) for x in rows]})
async def create_workspace(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    b=await req.json(); slug=b.get('slug','')
    if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):return out({'error':'invalid slug'},400)
    c=db()
    try:
        c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(slug,b.get('name',''),u['id'])); wid=c.execute('select last_insert_rowid() x').fetchone()['x']
        c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner')); c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general')); cid=c.execute('select last_insert_rowid() x').fetchone()['x']; c.execute('insert into channel_members values(?,?)',(cid,u['id'])); c.commit()
        w=dict(c.execute('select * from workspaces where id=?',(wid,)).fetchone()); ch=channel_obj(c.execute('select * from channels where id=?',(cid,)).fetchone()); return out({'workspace':w,'general_channel':ch},201)
    except sqlite3.IntegrityError:return out({'error':'duplicate slug'},409)
    finally:c.close()
async def workspace(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    c=db(); w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
    if not w:c.close();return out({'error':'not found'},404)
    chans=c.execute('select c.* from channels c left join channel_members cm on cm.channel_id=c.id and cm.user_id=? where c.workspace_id=? and (c.is_private=0 or cm.user_id is not null) and (c.is_archived=0 or ?)',(u['id'],w['id'],req.query.get('include_archived') in ('1','true'))).fetchall()
    states={x['id']:{'channel_id':x['id'],'last_read_event_id':0,'unread_count':0,'mention_count':0} for x in chans};c.close();return out({'workspace':dict(w),'channels':[channel_obj(x) for x in chans],'read_state':states})
async def create_channel(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    slug=req.match_info['slug']; b=await req.json(); name=b.get('name','')
    if not re.fullmatch(r'[a-z0-9-]{1,32}',name):return out({'error':'invalid name'},400)
    c=db(); w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
    if not w:c.close();return out({'error':'not found'},404)
    m=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
    if not m or m['role']=='guest' or (b.get('is_private') and m['role'] not in ('owner','admin')):c.close();return out({'error':'forbidden'},403)
    try:
        c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],name,int(bool(b.get('is_private'))),b.get('topic','')))
        cid=c.execute('select last_insert_rowid() x').fetchone()['x'];c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit()
        ch=c.execute('select * from channels where id=?',(cid,)).fetchone();return out({'channel':channel_obj(ch)},201)
    except sqlite3.IntegrityError:return out({'error':'duplicate channel'},409)
    finally:c.close()
def channel_access(c,u,cid,write=False):
    ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
    if not ch:return None,'missing'
    m=c.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,u['id'])).fetchone()
    if not m:return ch,'forbidden'
    if write and ch['is_archived']:return ch,'archived'
    return ch,None
async def join(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    c=db();ch=c.execute('select c.*,w.join_mode,w.owner_id from channels c join workspaces w on w.id=c.workspace_id where c.id=?',(req.match_info['id'],)).fetchone()
    if not ch:c.close();return out({'error':'not found'},404)
    workspace_member=c.execute('select role from members where workspace_id=? and user_id=?',(ch['workspace_id'],u['id'])).fetchone()
    if workspace_member and workspace_member['role']=='guest':
        c.close();return out({'error':'forbidden'},403)
    existing=c.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],u['id'])).fetchone()
    if existing:c.close();return out({'channel':channel_obj(ch)})
    if ch['is_private'] or (ch['join_mode']=='invite_only' and not workspace_member):
        c.close();return out({'error':'forbidden'},403)
    c.execute('insert or ignore into channel_members values(?,?)',(ch['id'],u['id']))
    c.execute('insert or ignore into members values(?,?,?)',(ch['workspace_id'],u['id'],'member'))
    c.commit();c.close();return out({'channel':channel_obj(ch)})

async def messages(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    limit=int(req.query.get('limit','50')) if req.query.get('limit','50').isdigit() else 0
    if limit<1 or limit>200:return out({'error':'invalid limit'},400)
    cursor=req.query.get('cursor')
    if cursor is not None and (not cursor.isdigit()):return out({'error':'invalid cursor'},400)
    c=db();ch,e=channel_access(c,u,int(req.match_info['id']))
    if e:c.close();return out({'error':e},404 if e=='missing' else 403)
    if cursor: rows=c.execute('select * from messages where channel_id=? and id<? and deleted=0 and parent_id is null order by id desc limit ?',(ch['id'],int(cursor),limit+1)).fetchall()
    else: rows=c.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc limit ?',(ch['id'],limit+1)).fetchall()
    more=len(rows)>limit; rows=rows[:limit]; vals=[message_obj(c,x) for x in rows];c.close();return out({'messages':vals,'next_cursor':str(rows[-1]['id']) if more and rows else None})
async def post_message(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    cid=int(req.match_info['id']);b=await req.json();body=b.get('body','')
    if not isinstance(body,str) or not body.strip():return out({'error':'empty body'},400)
    c=db();ch,e=channel_access(c,u,cid,True)
    if e:c.close();return out({'error':e},423 if e=='archived' else 403)
    if body.startswith('/') and not body.startswith('//'):
        parts=body.split(' ',1); cmd=parts[0]; arg=parts[1] if len(parts)>1 else ''
        if cmd=='/shrug': body=(arg+' ' if arg else '')+'¯\\\\_(ツ)_/¯'
        elif cmd=='/me':
            if not arg.strip():c.close();return out({'error':'/me requires text'},400)
        elif cmd not in ('/topic','/invite','/archive','/unarchive'):
            c.close();return out({'error':'unknown command'},400)
        elif cmd in ('/topic','/invite') and not arg.strip():
            c.close();return out({'error':'command requires argument'},400)
        elif cmd=='/topic':
            if len(arg)>250:c.close();return out({'error':'topic too long'},400)
            c.execute('update channels set topic=? where id=?',(arg,ch['id']));c.commit();ch=c.execute('select * from channels where id=?',(ch['id'],)).fetchone();c.close();return out({'message':None,'channel':channel_obj(ch)},201)
        elif cmd in ('/archive','/unarchive'):
            c.execute('update channels set is_archived=? where id=?',(cmd=='/archive',ch['id']));c.commit();ch=c.execute('select * from channels where id=?',(ch['id'],)).fetchone();c.close();return out({'message':None,'channel':channel_obj(ch)},201)
    if body.startswith('//'):body=body[1:]
    names=set(re.findall(r'(?<!\w)@([A-Za-z0-9_]+)',body));mentions=[]
    for name in names:
        rr=c.execute('select u.id from users u join members m on m.user_id=u.id join channels cc on cc.workspace_id=m.workspace_id where u.username=? and cc.id=?',(name,cid)).fetchone()
        if rr and rr['id']!=u['id']:mentions.append(rr['id'])
    file_ids=b.get('file_ids') or []
    if not isinstance(file_ids,list):c.close();return out({'error':'invalid file_ids'},400)
    for fid in file_ids:
        fr=c.execute('select uploader_id from files where id=?',(fid,)).fetchone() if c.execute("select name from sqlite_master where type='table' and name='files'").fetchone() else None
        if not fr or fr['uploader_id']!=u['id'] or c.execute('select 1 from attachments where file_id=?',(fid,)).fetchone():c.close();return out({'error':'invalid attachment'},400)
    ts=now();parent=b.get('parent_id');c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at) values(?,?,?,?,?)',(cid,u['id'],body,parent,ts));mid=c.execute('select last_insert_rowid() x').fetchone()['x']
    for fid in file_ids:c.execute('insert into attachments values(?,?)',(mid,fid))
    r=c.execute('select * from messages where id=?',(mid,)).fetchone();msg=message_obj(c,r);msg['mentions']=mentions;c.commit();c.close();await emit(cid,'message.reply' if parent else 'message.created',{'message':msg});return out({'message':msg},201)

async def edit_message(req):
    u=auth(req); 
    if not u:return out({'error':'unauthorized'},401)
    b=await req.json();
    if not isinstance(b.get('body'),str) or not b.get('body','').strip():return out({'error':'empty body'},400)
    c=db();r=c.execute('select * from messages where id=?',(req.match_info['id'],)).fetchone()
    if not r:return out({'error':'not found'},404)
    if r['deleted']:return out({'error':'message deleted'},409)
    if r['author_id']!=u['id']:return out({'error':'forbidden'},403)
    c.execute('update messages set body=?,edited_at=? where id=?',(b.get('body',''),now(),r['id']));c.commit();r=c.execute('select * from messages where id=?',(r['id'],)).fetchone();msg=message_obj(c,r);c.close();await emit(r['channel_id'],'message.updated',{'message':msg});return out({'message':msg})
async def delete_message(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    c=db();r=c.execute('select m.*,w.owner_id from messages m join channels ch on ch.id=m.channel_id join workspaces w on w.id=ch.workspace_id where m.id=?',(req.match_info['id'],)).fetchone()
    if not r:c.close();return out({'deleted':True})
    if r['author_id']!=u['id'] and r['owner_id']!=u['id']:c.close();return out({'error':'forbidden'},403)
    c.execute('update messages set deleted=1 where id=?',(r['id'],));c.commit();c.close();await emit(r['channel_id'],'message.deleted',{'message_id':r['id']});return out({'deleted':True})

async def react(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    b=await req.json();c=db();r=c.execute('select * from messages where id=?',(req.match_info['id'],)).fetchone()
    if not r:c.close();return out({'error':'not found'},404)
    if r['deleted']:c.close();return out({'error':'message deleted'},409)
    c.execute('insert or ignore into reactions values(?,?,?)',(r['id'],u['id'],b.get('emoji','')));c.commit();rows=c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)).fetchall();rx=[{'emoji':x['emoji'],'count':x['n'],'user_ids':[z['user_id'] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(r['id'],x['emoji']))]} for x in rows];c.close();await emit(r['channel_id'],'reaction.added',{'message_id':r['id'],'reactions':rx});return out({'reactions':rx})
async def pin(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    c=db();r=c.execute('select * from messages where id=?',(req.match_info['id'],)).fetchone()
    if not r:c.close();return out({'error':'not found'},404)
    if r['deleted']:c.close();return out({'error':'message deleted'},409)
    c.execute('insert or ignore into pins values(?,?,?)',(r['id'],u['id'],now()));c.commit();c.close();return out({'pin':{'message_id':r['id'],'pinned_by':u['id'],'pinned_at':now()}})
async def ws_handler(req):
    tok=req.query.get('token','');c=db();r=c.execute('select user_id from tokens where token=?',(tok,)).fetchone();c.close()
    if not r:return web.Response(status=401)
    ws=web.WebSocketResponse();await ws.prepare(req);clients.add(ws)
    async for msg in ws:
        if msg.type==WSMsgType.TEXT:
            try:
                x=json.loads(msg.data);cid=int(x.get('channel_id'));c=db();head=c.execute('select coalesce(max(event_id),0) n from events where channel_id=?',(cid,)).fetchone()['n']
                if x.get('type')=='resume':
                    for e in c.execute('select * from events where channel_id=? and event_id>? order by event_id',(cid,int(x.get('since_event_id',0)))):
                        await ws.send_json({'type':e['kind'],'event_id':e['event_id'],'channel_id':cid,**json.loads(e['payload'])})
                    await ws.send_json({'type':'resumed','channel_id':cid,'head_event_id':head})
                else: await ws.send_json({'type':'subscribed','channel_id':cid,'head_event_id':head})
                c.close()
            except: pass
    clients.discard(ws);return ws
HTML=open('/app/index.html',encoding='utf-8').read()

async def root(req):
    html=re.sub(r'<button(?![^>]*data-button-role)([^>]*)>', r'<button data-button-role="secondary"\1>', HTML)
    return web.Response(text=html,content_type='text/html')

async def get_user(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    c=db(); r=c.execute('select * from users where id=?',(req.match_info['id'],)).fetchone(); c.close()
    return out({'user':user_obj(r)}) if r else out({'error':'not found'},404)
async def patch_me(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    b=await req.json(); allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
    vals={k:v for k,v in b.items() if k in allowed}
    if any(not isinstance(v,str) or len(v)>250 for v in vals.values()):return out({'error':'invalid profile'},400)
    if 'timezone' in vals:
        try: ZoneInfo(vals['timezone'])
        except Exception: return out({'error':'invalid timezone'},400)
    c=db()
    if vals:
        q=','.join(k+'=?' for k in vals); c.execute('update users set '+q+' where id=?',(*vals.values(),u['id']));c.commit()
    r=c.execute('select * from users where id=?',(u['id'],)).fetchone();c.close();return out({'user':user_obj(r)})
async def channel_members(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    c=db(); ch=c.execute('select * from channels where id=?',(req.match_info['id'],)).fetchone()
    if not ch:c.close();return out({'error':'not found'},404)
    rows=c.execute('select u.* from users u join channel_members m on m.user_id=u.id where m.channel_id=?',(ch['id'],)).fetchall();c.close();return out({'members':[user_obj(x) for x in rows]})
async def patch_channel(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    b=await req.json();c=db();ch=c.execute('select c.*,w.owner_id from channels c join workspaces w on w.id=c.workspace_id where c.id=?',(req.match_info['id'],)).fetchone()
    if not ch:c.close();return out({'error':'not found'},404)
    if 'topic' in b and (not isinstance(b['topic'],str) or len(b['topic'])>250):c.close();return out({'error':'invalid topic'},400)
    member=c.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],u['id'])).fetchone()
    if not member and ch['owner_id']!=u['id']:c.close();return out({'error':'forbidden'},403)
    if 'topic' in b:c.execute('update channels set topic=? where id=?',(b['topic'],ch['id']))
    c.commit();ch=c.execute('select * from channels where id=?',(ch['id'],)).fetchone();c.close();return out({'channel':channel_obj(ch)})

async def replies(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    c=db();parent=c.execute('select * from messages where id=?',(req.match_info['id'],)).fetchone()
    if not parent:c.close();return out({'error':'not found'},404)
    limit=int(req.query.get('limit','50')) if req.query.get('limit','50').isdigit() else 0
    if limit<1 or limit>200:c.close();return out({'error':'invalid limit'},400)
    cursor=req.query.get('cursor')
    if cursor is not None and not cursor.isdigit():c.close();return out({'error':'invalid cursor'},400)
    if cursor: rows=c.execute('select * from messages where parent_id=? and id>? and deleted=0 order by id limit ?',(parent['id'],int(cursor),limit+1)).fetchall()
    else: rows=c.execute('select * from messages where parent_id=? and deleted=0 order by id limit ?',(parent['id'],limit+1)).fetchall()
    more=len(rows)>limit;rows=rows[:limit];v=[message_obj(c,x) for x in rows];c.close();return out({'replies':v,'next_cursor':str(rows[-1]['id']) if more and rows else None})
async def delete_reaction(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    c=db();r=c.execute('select * from messages where id=?',(req.match_info['id'],)).fetchone()
    if not r:c.close();return out({'error':'not found'},404)
    if r['deleted']:c.close();return out({'error':'message deleted'},409)
    cur=c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(r['id'],u['id'],req.match_info['emoji']));c.commit();rows=c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)).fetchall();rx=[{'emoji':x['emoji'],'count':x['n'],'user_ids':[z['user_id'] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(r['id'],x['emoji']))]} for x in rows];c.close();
    if cur.rowcount: await emit(r['channel_id'],'reaction.removed',{'message_id':r['id'],'emoji':req.match_info['emoji'],'reactions':rx})
    return out({'reactions':rx})
async def unpin(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    c=db();c.execute('delete from pins where message_id=?',(req.match_info['id'],));c.commit();c.close();return out({'unpinned':True})
async def list_pins(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    c=db();ch,e=channel_access(c,u,int(req.match_info['id']))
    if e:c.close();return out({'error':e},404 if e=='missing' else 403)
    limit=int(req.query.get('limit','50')) if req.query.get('limit','50').isdigit() else 0
    if limit<1 or limit>200:c.close();return out({'error':'invalid limit'},400)
    rows=c.execute('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc limit ?',(ch['id'],limit)).fetchall();v=[{'message':message_obj(c,x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows];c.close();return out({'pins':v,'next_cursor':None})
async def workspace_members(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    c=db();w=c.execute('select id from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
    if not w:c.close();return out({'error':'not found'},404)
    rows=c.execute('select m.user_id,m.role,u.username,u.display_name from members m join users u on u.id=m.user_id where m.workspace_id=?',(w['id'],)).fetchall();c.close();return out({'members':[dict(x) for x in rows]})
async def create_dm(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    b=await req.json(); other=b.get('user_id'); c=db()
    if not c.execute('select id from users where id=?',(other,)).fetchone():c.close();return out({'error':'not found'},404)
    a,bid=sorted((u['id'],int(other))); base=c.execute('select workspace_id from members where user_id=? order by workspace_id limit 1',(u['id'],)).fetchone(); wid=base['workspace_id'] if base else 1; name='dm-'+str(a)+'-'+str(bid)
    r=c.execute('select id from channels where name=? and is_dm=1',(name,)).fetchone()
    if r: cid=r['id']
    else:
        c.execute('insert into channels(workspace_id,name,is_dm,is_private) values(?,?,1,1)',(wid,name));cid=c.execute('select last_insert_rowid() x').fetchone()['x'];c.execute('insert into channel_members values(?,?)',(cid,a));c.execute('insert into channel_members values(?,?)',(cid,bid));c.commit()
    c.close();return out({'channel_id':cid})


async def search(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    q=req.query.get('q','');c=db()
    rows=c.execute('select m.* from messages m join channel_members cm on cm.channel_id=m.channel_id where cm.user_id=? and m.deleted=0 and m.body like ? order by m.id desc limit 200',(u['id'],'%'+q+'%')).fetchall()
    v=[message_obj(c,r) for r in rows];c.close();return out({'results':v,'next_cursor':None})
async def archive(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    c=db();ch=c.execute('select c.*,w.owner_id from channels c join workspaces w on w.id=c.workspace_id where c.id=?',(req.match_info['id'],)).fetchone()
    if not ch:c.close();return out({'error':'not found'},404)
    if ch['owner_id']!=u['id']:c.close();return out({'error':'forbidden'},403)
    c.execute('update channels set is_archived=? where id=?',(1 if req.match_info['action']=='archive' else 0,ch['id']));c.commit();ch=c.execute('select * from channels where id=?',(ch['id'],)).fetchone();c.close();return out({'channel':channel_obj(ch)})
async def read_state(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    cid=int(req.match_info['id']);c=db()
    if not c.execute('select id from channels where id=?',(cid,)).fetchone():c.close();return out({'error':'not found'},404)
    head=c.execute('select coalesce(max(event_id),0) n from events where channel_id=?',(cid,)).fetchone()['n']
    row=c.execute('select last_read_event_id from read_states where user_id=? and channel_id=?',(u['id'],cid)).fetchone()
    current=row['last_read_event_id'] if row else 0
    if req.method=='POST':
        try: requested=int((await req.json()).get('last_read_event_id',current))
        except: c.close();return out({'error':'invalid read state'},400)
        if requested<0:c.close();return out({'error':'invalid read state'},400)
        current=max(current,min(requested,head))
        c.execute('insert into read_states(user_id,channel_id,last_read_event_id) values(?,?,?) on conflict(user_id,channel_id) do update set last_read_event_id=excluded.last_read_event_id',(u['id'],cid,current));c.commit()
    unread=max(0,head-current);r={'channel_id':cid,'last_read_event_id':current,'unread_count':unread,'mention_count':0};c.close();return out({'read_state':r})

async def update_read(req):
    return await read_state(req)

async def upload(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    rd=await req.multipart();part=await rd.next()
    if not part:return out({'error':'missing file'},400)
    data=await part.read()
    if len(data)>10*1024*1024:return out({'error':'too large'},413)
    c=db();c.execute('create table if not exists files(id integer primary key,uploader_id integer,filename text,content_type text,size integer,data blob,created_at text)');c.execute('insert into files(uploader_id,filename,content_type,size,data,created_at) values(?,?,?,?,?,?)',(u['id'],part.filename or 'file',part.headers.get('Content-Type','application/octet-stream'),len(data),data,now()));fid=c.execute('select last_insert_rowid() x').fetchone()['x'];c.commit();r=c.execute('select id,uploader_id,filename,content_type,size,created_at from files where id=?',(fid,)).fetchone();c.close();return out({'file':dict(r)},201)
async def get_file(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    c=db();r=c.execute('select * from files where id=?',(req.match_info['id'],)).fetchone();c.close()
    return out({'file':{k:r[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}}) if r and not req.path.endswith('/download') else (web.Response(body=r['data'],content_type=r['content_type'],headers={'Content-Disposition':'attachment; filename="'+r['filename']+'"'}) if r else out({'error':'not found'},404))
async def patch_workspace(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    b=await req.json();c=db();w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
    if not w:c.close();return out({'error':'not found'},404)
    m=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
    if not m or m['role'] not in ('owner','admin'):c.close();return out({'error':'forbidden'},403)
    if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'):c.close();return out({'error':'invalid join_mode'},400)
    sets=[];vals=[]
    for k in ('name','join_mode'):
        if k in b:sets.append(k+'=?');vals.append(b[k])
    if sets:c.execute('update workspaces set '+','.join(sets)+' where id=?',(*vals,w['id']));c.commit()
    w=c.execute('select * from workspaces where id=?',(w['id'],)).fetchone();c.close();return out({'workspace':dict(w)})
async def patch_member(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    b=await req.json();role=b.get('role');c=db();w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
    if not w:c.close();return out({'error':'not found'},404)
    actor=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone();target=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],req.match_info['user_id'])).fetchone()
    if not actor or actor['role'] not in ('owner','admin') or not target:c.close();return out({'error':'forbidden'},403)
    if role not in ('admin','member','guest') or target['role']=='owner' or (actor['role']=='admin' and target['role']=='admin'):c.close();return out({'error':'invalid role'},400 if role not in ('admin','member','guest') else 403)
    c.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],req.match_info['user_id']));c.commit();c.close();return out({'member':{'user_id':int(req.match_info['user_id']),'role':role}})
async def create_invitation(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    b=await req.json();c=db();w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone();m=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])) if w else None
    if not w:c.close();return out({'error':'not found'},404)
    mr=m.fetchone()
    if not mr or mr['role'] not in ('owner','admin'):c.close();return out({'error':'forbidden'},403)
    c.execute('create table if not exists invitations(code text primary key,workspace_id integer,invited_user_id integer,uses integer,max_uses integer,expires_at text,created_at text)')
    code=secrets.token_urlsafe(12);target=b.get('invited_user_id');maxuses=int(b.get('max_uses',1));c.execute('insert into invitations values(?,?,?,?,?, ?,?)',(code,w['id'],target,0,maxuses,None,now()));c.commit();r=c.execute('select * from invitations where code=?',(code,)).fetchone();c.close();return out({'invitation':dict(r)},201)
async def list_invitations(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    c=db();w=c.execute('select id from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
    if not w:c.close();return out({'error':'not found'},404)
    rows=c.execute('select * from invitations where workspace_id=?',(w['id'],)).fetchall();c.close();return out({'invitations':[dict(x) for x in rows]})
async def accept_invitation(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    c=db();r=c.execute('select * from invitations where code=?',(req.match_info['code'],)).fetchone()
    if not r or r['uses']>=r['max_uses'] or (r['invited_user_id'] and r['invited_user_id']!=u['id']):c.close();return out({'error':'not found'},404 if not r or r['uses']>=r['max_uses'] else 403)
    c.execute('insert or ignore into members values(?,?,?)',(r['workspace_id'],u['id'],'member'));c.execute('update invitations set uses=uses+1 where code=?',(r['code'],));c.commit();w=c.execute('select slug from workspaces where id=?',(r['workspace_id'],)).fetchone();c.close();return out({'workspace':dict(w)})

async def leave_channel(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    c=db();ch=c.execute('select * from channels where id=?',(req.match_info['id'],)).fetchone()
    if not ch:c.close();return out({'error':'not found'},404)
    c.execute('delete from channel_members where channel_id=? and user_id=?',(ch['id'],u['id']));c.commit();c.close();return out({'channel':channel_obj(ch)})
async def transfer_owner(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    b=await req.json();c=db();w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
    if not w:c.close();return out({'error':'not found'},404)
    if w['owner_id']!=u['id']:c.close();return out({'error':'forbidden'},403)
    target=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],b.get('new_owner_id'))).fetchone()
    if not target or target['role']!='admin':c.close();return out({'error':'target must be admin'},400)
    c.execute('update members set role="admin" where workspace_id=? and user_id=?',(w['id'],u['id']))
    c.execute('update members set role="owner" where workspace_id=? and user_id=?',(w['id'],b['new_owner_id']))
    c.execute('update workspaces set owner_id=? where id=?',(b['new_owner_id'],w['id']));c.commit();w=c.execute('select * from workspaces where id=?',(w['id'],)).fetchone();c.close();return out({'workspace':dict(w)})

async def groups(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    c=db();w=c.execute('select id from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
    if not w:c.close();return out({'error':'not found'},404)
    c.execute('create table if not exists groups(id integer primary key,workspace_id integer,handle text,name text,creator_id integer,member_user_ids text,unique(workspace_id,handle))')
    rows=c.execute('select * from groups where workspace_id=?',(w['id'],)).fetchall();c.close()
    return out({'groups':[{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':json.loads(r['member_user_ids'] or '[]')} for r in rows]})
async def create_group(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    b=await req.json();handle=b.get('handle','');name=b.get('name',handle);c=db();w=c.execute('select id from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
    if not w:c.close();return out({'error':'not found'},404)
    m=c.execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
    if not m:c.close();return out({'error':'forbidden'},403)
    c.execute('create table if not exists groups(id integer primary key,workspace_id integer,handle text,name text,creator_id integer,member_user_ids text,unique(workspace_id,handle))')
    try:
        ids=[int(x) for x in b.get('user_ids',[])]
        c.execute('insert into groups(workspace_id,handle,name,creator_id,member_user_ids) values(?,?,?,?,?)',(w['id'],handle,name,u['id'],json.dumps(ids)));c.commit();r=c.execute('select * from groups where id=last_insert_rowid()').fetchone()
    except sqlite3.IntegrityError:c.close();return out({'error':'duplicate group'},409)
    c.close();return out({'group':{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':ids}},201)
async def patch_group(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    b=await req.json();c=db();w=c.execute('select id,owner_id from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
    if not w:c.close();return out({'error':'not found'},404)
    r=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if not r:c.close();return out({'error':'not found'},404)
    role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
    if r['creator_id']!=u['id'] and (not role or role['role']!='owner'):c.close();return out({'error':'forbidden'},403)
    name=b.get('name',r['name']);ids=[int(x) for x in b.get('user_ids',json.loads(r['member_user_ids'] or '[]'))]
    c.execute('update groups set name=?,member_user_ids=? where id=?',(name,json.dumps(ids),r['id']));c.commit();c.close();return out({'group':{'id':r['id'],'handle':r['handle'],'name':name,'member_user_ids':ids}})
async def delete_group(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    c=db();w=c.execute('select id,owner_id from workspaces where slug=?',(req.match_info['slug'],)).fetchone();r=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'],req.match_info['handle'])).fetchone() if w else None
    if r:c.execute('delete from groups where id=?',(r['id'],));c.commit()
    c.close();return out({'deleted':True})
async def revoke_invitation(req):
    u=auth(req)
    if not u:return out({'error':'unauthorized'},401)
    c=db();w=c.execute('select id from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
    if not w:c.close();return out({'error':'not found'},404)
    role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
    if not role or role['role'] not in ('owner','admin'):c.close();return out({'error':'forbidden'},403)
    c.execute('delete from invitations where workspace_id=? and code=?',(w['id'],req.match_info['code']));c.commit();c.close();return out({'deleted':True})

def app():
    global poll_task
    init()
    x=web.Application()
    x.router.add_get('/',root)
    x.router.add_get('/api/health',health)
    x.router.add_post('/api/auth/register',register)
    x.router.add_post('/api/auth/login',login)
    x.router.add_get('/api/auth/me',me)
    x.router.add_get('/api/users/{id}',get_user)
    x.router.add_patch('/api/users/me',patch_me)
    x.router.add_get('/api/workspaces',workspaces)
    x.router.add_post('/api/workspaces',create_workspace)
    x.router.add_get('/api/workspaces/{slug}',workspace)
    x.router.add_get('/api/workspaces/{slug}/members',workspace_members)
    x.router.add_patch('/api/workspaces/{slug}',patch_workspace)
    x.router.add_patch('/api/workspaces/{slug}/members/{user_id}',patch_member)
    x.router.add_post('/api/workspaces/{slug}/invitations',create_invitation)
    x.router.add_post('/api/workspaces/{slug}/transfer_ownership',transfer_owner)
    x.router.add_get('/api/workspaces/{slug}/invitations',list_invitations)
    x.router.add_post('/api/invitations/{code}/accept',accept_invitation)
    x.router.add_delete('/api/workspaces/{slug}/invitations/{code}',revoke_invitation)
    x.router.add_get('/api/workspaces/{slug}/groups',groups)
    x.router.add_post('/api/workspaces/{slug}/groups',create_group)
    x.router.add_patch('/api/workspaces/{slug}/groups/{handle}',patch_group)
    x.router.add_delete('/api/workspaces/{slug}/groups/{handle}',delete_group)
    x.router.add_post('/api/workspaces/{slug}/channels',create_channel)
    x.router.add_post('/api/channels/{id}/join',join)
    x.router.add_post('/api/channels/{id}/leave',leave_channel)
    x.router.add_get('/api/channels/{id}/members',channel_members)
    x.router.add_patch('/api/channels/{id}',patch_channel)
    x.router.add_post('/api/channels/{id}/{action:archive|unarchive}',archive)
    x.router.add_get('/api/channels/{id}/messages',messages)
    x.router.add_post('/api/channels/{id}/messages',post_message)
    x.router.add_get('/api/channels/{id}/read',read_state)
    x.router.add_post('/api/channels/{id}/read',update_read)
    x.router.add_get('/api/channels/{id}/pins',list_pins)
    x.router.add_patch('/api/messages/{id}',edit_message)
    x.router.add_delete('/api/messages/{id}',delete_message)
    x.router.add_get('/api/messages/{id}/replies',replies)
    x.router.add_post('/api/messages/{id}/reactions',react)
    x.router.add_delete('/api/messages/{id}/reactions/{emoji}',delete_reaction)
    x.router.add_post('/api/messages/{id}/pin',pin)
    x.router.add_delete('/api/messages/{id}/pin',unpin)
    x.router.add_post('/api/dms',create_dm)
    x.router.add_get('/api/search',search)
    x.router.add_post('/api/files',upload)
    x.router.add_get('/api/files/{id}',get_file)
    x.router.add_get('/api/files/{id}/download',get_file)
    x.router.add_get('/api/ws',ws_handler)
    async def startup(app):
        global poll_task
        poll_task=asyncio.create_task(poll_events())
    async def cleanup(app):
        global poll_task
        if poll_task: poll_task.cancel()
    x.on_startup.append(startup)
    x.on_cleanup.append(cleanup)
    return x

if __name__=='__main__':web.run_app(app(),host='127.0.0.1',port=PORT)
# obsolete route patch removed
new="x.router.add_get('/api/search',search);x.router.add_post('/api/files',upload);x.router.add_get('/api/files/{id}',get_file);x.router.add_get('/api/files/{id}/download',get_file);x.router.add_post('/api/channels/{id}/{action:archive|unarchive}',archive);x.router.add_get('/api/channels/{id}/read',read_state);x.router.add_post('/api/channels/{id}/read',update_read);"+old
s=open('/app/server.py').read().replace(old,new)
open('/app/server.py','w').write(s)
