from aiohttp import web
from core import db,tx,now,parse_body,fail,as_id,channel_obj,user_obj,role_of,emit
routes=web.RouteTableDef()
def channel(cid):
    r=db().execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not r: fail(404,'channel not found')
    return r
def workspace(wid):
    return db().execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()
def member(uid,cid):
    return db().execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone() is not None
def access(uid,ch):
    if member(uid,ch['id']): return True
    return not ch['is_private'] and not ch['is_dm'] and role_of(uid,ch['workspace_id']) in ('owner','admin','member')
def need(uid,ch):
    if not access(uid,ch): fail(403,'forbidden')
def archived(ch):
    if ch['is_archived']: fail(423,'channel archived')
@routes.get('/api/workspaces/{slug}')
async def detail(req):
    w=db().execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: fail(404,'workspace not found')
    uid=req['user']['id']; role=role_of(uid,w['id'])
    if role is None and w['join_mode']=='invite_only': fail(403,'forbidden')
    show_private=req.query.get('include_private','').lower() in ('1','true') and role in ('owner','admin')
    show_arch=req.query.get('include_archived','').lower() in ('1','true')
    rows=db().execute('SELECT * FROM channels WHERE workspace_id=? ORDER BY id',(w['id'],))
    out=[]
    for c in rows:
        if c['is_archived'] and not show_arch: continue
        if c['is_private'] and not show_private and not member(uid,c['id']): continue
        if c['is_dm']: continue
        out.append(channel_obj(c))
    from core import ws_obj,read_state
    return web.json_response({'workspace':ws_obj(w),'channels':out,'read_state':[read_state(uid,x['id']) for x in out]})
@routes.patch('/api/channels/{id:[0-9]+}')
async def patch(req):
    ch=channel(int(req.match_info['id'])); archived(ch)
    uid=req['user']['id']; role=role_of(uid,ch['workspace_id'])
    if not member(uid,ch['id']) and role!='owner': fail(403,'forbidden')
    b=await parse_body(req)
    if 'topic' not in b: return web.json_response({'channel':channel_obj(ch)})
    topic=b['topic']
    if topic is None: fail(400,'invalid topic')
    if not isinstance(topic,str) or len(topic)>250: fail(400,'invalid topic')
    with tx() as c:
        c.execute('UPDATE channels SET topic=? WHERE id=?',(topic,ch['id']))
        ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
        emit(c,ch['id'],'channel.updated',{'channel':channel_obj(ch)})
    return web.json_response({'channel':channel_obj(ch)})
@routes.post('/api/channels/{id:[0-9]+}/leave')
async def leave(req):
    ch=channel(int(req.match_info['id'])); uid=req['user']['id']
    with tx() as c:
        changed=c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).rowcount
        if changed:
            u=user_obj(req['user'])
            emit(c,ch['id'],'member.left',{'user_id':uid,'user':u})
    return web.json_response({'channel':channel_obj(ch)})
@routes.get('/api/channels/{id:[0-9]+}/members')
async def members(req):
    ch=channel(int(req.match_info['id'])); need(req['user']['id'],ch)
    rows=db().execute('SELECT u.* FROM channel_members cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=? ORDER BY u.id',(ch['id'],))
    return web.json_response({'members':[user_obj(x) for x in rows]})
async def set_archive(req, value):
    ch=channel(int(req.match_info['id']))
    if role_of(req['user']['id'],ch['workspace_id'])!='owner': fail(403,'forbidden')
    with tx() as c:
        changed=int(ch['is_archived'])!=int(value)
        c.execute('UPDATE channels SET is_archived=? WHERE id=?',(value,ch['id']))
        ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
        if changed: emit(c,ch['id'],'channel.archived' if value else 'channel.unarchived',{'channel':channel_obj(ch)})
    return web.json_response({'channel':channel_obj(ch)})
@routes.post('/api/channels/{id:[0-9]+}/archive')
async def archive(req): return await set_archive(req,1)
@routes.post('/api/channels/{id:[0-9]+}/unarchive')
async def unarchive(req): return await set_archive(req,0)

@routes.get('/api/channels/{id:[0-9]+}/read')
async def get_read(req):
    ch=channel(int(req.match_info['id'])); need(req['user']['id'],ch)
    from core import read_state
    return web.json_response({'read_state':read_state(req['user']['id'],ch['id'])})

@routes.post('/api/channels/{id:[0-9]+}/read')
async def post_read(req):
    ch=channel(int(req.match_info['id'])); need(req['user']['id'],ch); b=await parse_body(req); n=b.get('last_read_event_id')
    if not isinstance(n,int) or isinstance(n,bool) or n<0: fail(400,'invalid read state')
    with tx() as c:
        old=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(req['user']['id'],ch['id'])).fetchone()
        if old is None: c.execute('INSERT INTO read_state VALUES(?,?,?)',(req['user']['id'],ch['id'],n))
        elif n>old['last_read_event_id']: c.execute('UPDATE read_state SET last_read_event_id=? WHERE user_id=? AND channel_id=?',(n,req['user']['id'],ch['id']))
    from core import read_state
    return web.json_response({'read_state':read_state(req['user']['id'],ch['id'])})
