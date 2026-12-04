import re, sqlite3
from aiohttp import web
from core import db,tx,now,parse_body,channel_obj,role_of,fail,as_id,emit,user_by_id,user_obj
routes=web.RouteTableDef()
def access(c,x,u):
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(x['workspace_id'],)).fetchone()
    r=role_of(c,w['id'],u)
    cm=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(x['id'],u)).fetchone()
    if not cm and (x['is_private'] or r not in ('owner','admin','member')): fail(403,'forbidden')
def getc(c,i):
    r=c.execute('SELECT * FROM channels WHERE id=?',(i,)).fetchone()
    if not r: fail(404,'channel not found')
    return r
@routes.post('/api/workspaces/{slug}/channels')
async def create(req):
    b=await parse_body(req); name=b.get('name'); priv=b.get('is_private',False); topic=b.get('topic','')
    if priv is None: priv=False
    if topic is None: topic=''
    c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: c.close(); fail(404,'workspace not found')
    role=role_of(c,w['id'],req['user']['id'])
    if not role or role=='guest' or (priv is True and role not in ('owner','admin')): c.close(); fail(403,'forbidden')
    if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name) or not isinstance(priv,bool) or not isinstance(topic,str) or len(topic)>250: c.close(); fail(400,'invalid channel')
    try:
        with tx(c):
            t=now(); x=c.execute('INSERT INTO channels(workspace_id,name,is_private,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?)',(w['id'],name,int(priv),topic,0,req['user']['id'],t)); cid=x.lastrowid
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,req['user']['id'],t))
    except sqlite3.IntegrityError: c.close(); fail(409,'channel exists')
    x=getc(c,cid); c.close(); return web.json_response({'channel':channel_obj(x)},status=201)
@routes.post('/api/channels/{id:[0-9]+}/join')
async def join(req):
    i=int(req.match_info['id']); c=db(); ch=getc(c,i)
    if ch['is_archived']: c.close(); fail(423,'channel archived')
    if ch['is_dm']:
        cm=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(i,req['user']['id'])).fetchone()
        if not cm: c.close(); fail(403,'forbidden')
        c.close(); return web.json_response({'channel':channel_obj(ch)})
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); r=role_of(c,w['id'],req['user']['id'])
    cm=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(i,req['user']['id'])).fetchone()
    if ch['is_private']:
        if not cm: c.close(); fail(403,'forbidden')
        c.close(); return web.json_response({'channel':channel_obj(ch)})
    if not r and w['join_mode']!='open': c.close(); fail(403,'forbidden')
    if r=='guest': c.close(); fail(403,'forbidden')
    with tx(c):
        if not r: c.execute('INSERT INTO members VALUES(?,?,?,?)',(w['id'],req['user']['id'],'member',now()))
        cur=c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?,?)',(i,req['user']['id'],now()))
        if cur.rowcount:
            u=user_by_id(c,req['user']['id']); emit(c,i,'member.joined',{'user_id':req['user']['id'],'user':user_obj(u)})
    c.close(); return web.json_response({'channel':channel_obj(ch)})

@routes.patch('/api/channels/{id:[0-9]+}')
async def patch_channel(req):
    b=await parse_body(req); c=db(); ch=getc(c,int(req.match_info['id']))
    if ch['is_archived']: c.close(); fail(423,'channel archived')
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); r=role_of(c,w['id'],req['user']['id'])
    cm=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],req['user']['id'])).fetchone()
    if not cm and not (r=='owner'): c.close(); fail(403,'forbidden')
    if 'topic' in b and (not isinstance(b['topic'],str) or len(b['topic'])>250): c.close(); fail(400,'invalid topic')
    if 'topic' in b:
        with tx(c):
            c.execute('UPDATE channels SET topic=? WHERE id=?',(b['topic'],ch['id']))
            out=getc(c,ch['id']); emit(c,ch['id'],'channel.updated',{'channel':channel_obj(out)})
    out=getc(c,ch['id']); c.close(); return web.json_response({'channel':channel_obj(out)})
@routes.post('/api/channels/{id:[0-9]+}/leave')
async def leave(req):
    c=db(); ch=getc(c,int(req.match_info['id']))
    with tx(c):
        cur=c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],req['user']['id']))
        if cur.rowcount:
            u=user_by_id(c,req['user']['id']); emit(c,ch['id'],'member.left',{'user_id':req['user']['id'],'user':user_obj(u)})
    c.close(); return web.json_response({'channel':channel_obj(ch)})
@routes.get('/api/channels/{id:[0-9]+}/members')
async def channel_members(req):
    c=db(); ch=getc(c,int(req.match_info['id'])); w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    role=role_of(c,w['id'],req['user']['id'])
    cm=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],req['user']['id'])).fetchone()
    if not cm and (ch['is_private'] or role not in ('owner','admin','member')): c.close(); fail(403,'forbidden')
    rows=c.execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=? ORDER BY u.id',(ch['id'],)).fetchall(); out=[__import__('core').user_obj(x) for x in rows]; c.close(); return web.json_response({'members':out})
async def archive_common(req,flag):
    c=db(); ch=getc(c,int(req.match_info['id'])); w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    if w['owner_id']!=req['user']['id']: c.close(); fail(403,'forbidden')
    changed=bool(ch['is_archived']) != bool(flag)
    with tx(c):
        c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(flag),ch['id']))
        if changed:
            out=getc(c,ch['id']); emit(c,ch['id'],'channel.archived' if flag else 'channel.unarchived',{'channel':channel_obj(out)})
    out=getc(c,ch['id']); c.close(); return web.json_response({'channel':channel_obj(out)})
@routes.post('/api/channels/{id:[0-9]+}/archive')
async def archive(req): return await archive_common(req,True)
@routes.post('/api/channels/{id:[0-9]+}/unarchive')
async def unarchive(req): return await archive_common(req,False)

@routes.get('/api/channels/{id:[0-9]+}/read')
async def get_read(req):
    c=db(); x=getc(c,int(req.match_info['id'])); access(c,x,req['user']['id']); from core import read_state
    out=read_state(c,req['user']['id'],x['id']); c.close(); return web.json_response({'read_state':out})
@routes.post('/api/channels/{id:[0-9]+}/read')
async def post_read(req):
    c=db(); x=getc(c,int(req.match_info['id'])); access(c,x,req['user']['id']); b=await parse_body(req); n=b.get('last_read_event_id')
    if not isinstance(n,int) or isinstance(n,bool) or n<0: c.close(); fail(400,'invalid read state')
    old=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(req['user']['id'],x['id'])).fetchone()
    if not old or n>old['last_read_event_id']:
        with tx(c):
            c.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id',(req['user']['id'],x['id'],n))
    from core import read_state
    out=read_state(c,req['user']['id'],x['id']); c.close(); return web.json_response({'read_state':out})
