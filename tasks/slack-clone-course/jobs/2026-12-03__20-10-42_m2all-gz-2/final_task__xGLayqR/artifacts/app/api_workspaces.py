import re, sqlite3, secrets
from aiohttp import web
from core import db, tx, now, parse_body, user_obj, ws_obj, channel_obj, user_by_id, role_of, as_id, fail
routes=web.RouteTableDef()
def getws(c,slug):
    r=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not r: fail(404,'workspace not found')
    return r
def member(c,w,u):
    r=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w,u)).fetchone()
    return r
def ment(r,c):
    u=user_by_id(c,r['user_id'])
    return {'user_id':int(r['user_id']),'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':user_obj(u)}
@routes.post('/api/workspaces')
async def create(req):
    b=await parse_body(req); slug=b.get('slug'); name=b.get('name'); jm=b.get('join_mode') or 'open'
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not isinstance(name,str) or not name.strip() or jm not in ('open','invite_only'): fail(400,'invalid workspace')
    c=db()
    try:
        with tx(c):
            t=now(); x=c.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)',(slug,name,req['user']['id'],jm,t)); wid=x.lastrowid
            c.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(wid,req['user']['id'],'owner',t))
            x=c.execute('INSERT INTO channels(workspace_id,name,is_private,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?)',(wid,'general',0,'',0,req['user']['id'],t)); ch=x.lastrowid
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch,req['user']['id'],t))
    except sqlite3.IntegrityError: c.close(); fail(409,'workspace exists')
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone(); q=c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone(); c.close()
    return web.json_response({'workspace':ws_obj(w),'general_channel':channel_obj(q)},status=201)
@routes.get('/api/workspaces')
async def listing(req):
    c=db(); rows=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id',(req['user']['id'],)).fetchall(); c.close()
    return web.json_response({'workspaces':[ws_obj(x) for x in rows]})
@routes.get('/api/workspaces/{slug}/members')
async def members(req):
    c=db(); w=getws(c,req.match_info['slug']); m=member(c,w['id'],req['user']['id'])
    if not m: c.close(); fail(403,'not a member')
    rows=c.execute('SELECT * FROM members WHERE workspace_id=? ORDER BY user_id',(w['id'],)).fetchall(); out=[ment(x,c) for x in rows]; c.close()
    return web.json_response({'members':out})
@routes.patch('/api/workspaces/{slug}')
async def patch(req):
    b=await parse_body(req); c=db(); w=getws(c,req.match_info['slug']); r=member(c,w['id'],req['user']['id'])
    if not r or r['role'] not in ('owner','admin'): c.close(); fail(403,'forbidden')
    vals=[]; args=[]
    if 'name' in b:
        if not isinstance(b['name'],str) or not b['name'].strip(): c.close(); fail(400,'invalid name')
        vals.append('name=?'); args.append(b['name'])
    if 'join_mode' in b:
        if b['join_mode'] not in ('open','invite_only'): c.close(); fail(400,'invalid join mode')
        vals.append('join_mode=?'); args.append(b['join_mode'])
    if vals:
        with tx(c): c.execute('UPDATE workspaces SET '+','.join(vals)+' WHERE id=?',args+[w['id']])
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone(); c.close(); return web.json_response({'workspace':ws_obj(w)})
@routes.patch('/api/workspaces/{slug}/members/{user_id}')
async def patch_member(req):
    b=await parse_body(req); role=b.get('role'); tid=as_id(req.match_info['user_id']); c=db(); w=getws(c,req.match_info['slug'])
    caller=member(c,w['id'],req['user']['id'])
    if not caller or caller['role'] not in ('owner','admin'): c.close(); fail(403,'forbidden')
    if role not in ('admin','member','guest'): c.close(); fail(400,'invalid role')
    target=member(c,w['id'],tid)
    if not target: c.close(); fail(404,'member not found')
    if tid==w['owner_id']: c.close(); fail(403,'forbidden')
    if caller['role']=='admin' and target['role']=='admin' and tid != req['user']['id']: c.close(); fail(403,'forbidden')
    with tx(c): c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],tid))
    x=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],tid)).fetchone(); out=ment(x,c); c.close(); return web.json_response({'member':out})

def inv_obj(r):
    return {'code':r['code'],'workspace_id':int(r['workspace_id']),'max_uses':int(r['max_uses']),'uses':int(r['uses']),'expires_at':r['expires_at'],'invited_user_id':int(r['invited_user_id']) if r['invited_user_id'] is not None else None,'created_by':int(r['created_by']),'created_at':r['created_at']}
@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer(req):
    b=await parse_body(req); c=db(); w=getws(c,req.match_info['slug']); caller=member(c,w['id'],req['user']['id'])
    if not caller or caller['role']!='owner': c.close(); fail(403,'forbidden')
    nid=as_id(b.get('new_owner_id'))
    target=member(c,w['id'],nid) if nid is not None else None
    if not target or target['role']!='admin': c.close(); fail(400,'target must be admin')
    with tx(c):
        c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],w['owner_id']))
        c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],nid))
        c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(nid,w['id']))
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone(); x=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],nid)).fetchone(); out=ment(x,c); c.close()
    return web.json_response({'workspace':ws_obj(w),'member':out})
@routes.post('/api/workspaces/{slug}/invitations')
async def create_inv(req):
    b=await parse_body(req); c=db(); w=getws(c,req.match_info['slug']); caller=member(c,w['id'],req['user']['id'])
    if not caller or caller['role'] not in ('owner','admin'): c.close(); fail(403,'forbidden')
    if 'max_uses' in b and b['max_uses'] is not None and (not isinstance(b['max_uses'],int) or isinstance(b['max_uses'],bool) or b['max_uses']<1): c.close(); fail(400,'invalid max_uses')
    if 'expires_in_seconds' in b and b['expires_in_seconds'] is not None and (not isinstance(b['expires_in_seconds'],int) or isinstance(b['expires_in_seconds'],bool)): c.close(); fail(400,'invalid expiration')
    iid=as_id(b.get('invited_user_id')) if b.get('invited_user_id') is not None else None
    if b.get('invited_user_id') is not None and iid is None: c.close(); fail(400,'invalid user')
    byname=b.get('invited_username') if b.get('invited_username') is not None else None
    if byname is not None and not isinstance(byname,str): c.close(); fail(400,'invalid username')
    ui=c.execute('SELECT id FROM users WHERE id=?',(iid,)).fetchone() if iid is not None else None
    un=c.execute('SELECT id FROM users WHERE username=?',(byname,)).fetchone() if byname is not None else None
    if (iid is not None and not ui) or (byname is not None and not un): c.close(); fail(404,'user not found')
    if ui and un and ui['id']!=un['id']: c.close(); fail(400,'different users')
    target=iid if iid is not None else (un['id'] if un else None)
    t=now(); import time,datetime
    exp=None
    if b.get('expires_in_seconds') is not None:
        exp=(datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=b['expires_in_seconds'])).strftime('%Y-%m-%dT%H:%M:%S.%f')[:23]+'Z'
    code=secrets.token_hex(8); mx=1 if target is not None else (b.get('max_uses') or 1)
    with tx(c): c.execute('INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)',(code,w['id'],req['user']['id'],target,mx,0,exp,t))
    r=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone(); c.close(); return web.json_response({'invitation':inv_obj(r)},status=201)
@routes.get('/api/workspaces/{slug}/invitations')
async def list_inv(req):
    c=db(); w=getws(c,req.match_info['slug']); caller=member(c,w['id'],req['user']['id'])
    if not caller or caller['role'] not in ('owner','admin'): c.close(); fail(403,'forbidden')
    r=c.execute("SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses AND (expires_at IS NULL OR expires_at>?) ORDER BY created_at",(w['id'],now())).fetchall(); out=[inv_obj(x) for x in r]; c.close(); return web.json_response({'invitations':out})
@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke(req):
    c=db(); w=getws(c,req.match_info['slug']); caller=member(c,w['id'],req['user']['id'])
    if not caller or caller['role'] not in ('owner','admin'): c.close(); fail(403,'forbidden')
    found=c.execute('SELECT 1 FROM invitations WHERE code=? AND workspace_id=?',(req.match_info['code'],w['id'])).fetchone()
    if not found: c.close(); fail(404,'invitation not found')
    with tx(c): c.execute('UPDATE invitations SET revoked=1 WHERE code=? AND workspace_id=?',(req.match_info['code'],w['id']))
    c.close(); return web.json_response({'deleted':True})
@routes.post('/api/invitations/{code}/accept')
async def accept(req):
    c=db(); r=c.execute('SELECT * FROM invitations WHERE code=?',(req.match_info['code'],)).fetchone()
    if not r or r['revoked'] or r['uses']>=r['max_uses'] or (r['expires_at'] and r['expires_at']<=now()): c.close(); fail(404,'invitation not found')
    if r['invited_user_id'] is not None and r['invited_user_id']!=req['user']['id']: c.close(); fail(403,'invitation targeted')
    existing=member(c,r['workspace_id'],req['user']['id'])
    if existing:
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone(); out=ment(existing,c); c.close(); return web.json_response({'workspace':ws_obj(w),'member':out})
    with tx(c):
        cur=c.execute('UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses',(r['code'],))
        if cur.rowcount!=1: fail(404,'invitation not found')
        c.execute('INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(r['workspace_id'],req['user']['id'],'member',now()))
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone(); m=member(c,w['id'],req['user']['id']); out=ment(m,c); c.close(); return web.json_response({'workspace':ws_obj(w),'member':out})

@routes.get('/api/workspaces/{slug}')
async def workspace_detail(req):
    c=db(); w=getws(c,req.match_info['slug']); r=member(c,w['id'],req['user']['id'])
    if not r and w['join_mode']=='invite_only': c.close(); fail(403,'forbidden')
    include_arch=req.query.get('include_archived','').lower() in ('1','true')
    include_priv=req.query.get('include_private','').lower() in ('1','true') and r and r['role'] in ('owner','admin')
    from core import channel_obj
    rows=c.execute('SELECT * FROM channels WHERE workspace_id=? AND is_dm=0 ORDER BY id',(w['id'],)).fetchall()
    out=[]
    for x in rows:
        if x['is_archived'] and not include_arch: continue
        if x['is_private'] and not include_priv and not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(x['id'],req['user']['id'])).fetchone(): continue
        out.append(channel_obj(x))
    from core import read_state
    states=[read_state(c,req['user']['id'],x['id']) for x in rows if (not x['is_archived'] or include_arch) and (not x['is_private'] or include_priv or c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(x['id'],req['user']['id'])).fetchone())]
    c.close(); return web.json_response({'workspace':ws_obj(w),'channels':out,'read_state':states})
