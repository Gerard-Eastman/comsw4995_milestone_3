import re
from aiohttp import web
from core import db,tx,now,parse_body,fail,as_id,user_obj,user_by_id,ws_obj,channel_obj,role_of,emit
routes=web.RouteTableDef()
def getws(slug):
    r=db().execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not r: fail(404,'workspace not found')
    return r
def getch(cid):
    r=db().execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not r: fail(404,'channel not found')
    return r
def member_entry(r):
    u=user_by_id(r['user_id']); o=user_obj(u)
    return {'user_id':int(r['user_id']),'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':o}
def is_member(uid,wid):
    return db().execute('SELECT 1 FROM members WHERE user_id=? AND workspace_id=?',(uid,wid)).fetchone() is not None
@routes.post('/api/workspaces')
async def create_workspace(req):
    b=await parse_body(req); slug=b.get('slug'); name=b.get('name'); mode=b.get('join_mode') or 'open'
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not isinstance(name,str) or not name.strip() or mode not in ('open','invite_only'): fail(400,'invalid workspace')
    uid=req['user']['id']
    with tx() as c:
        try:
            c.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)',(slug,name,uid,mode,now()))
        except Exception as e:
            if 'UNIQUE' in str(e): fail(409,'workspace exists')
            raise
        wid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; t=now()
        c.execute('INSERT INTO members VALUES(?,?,?,?)',(wid,uid,'owner',t))
        c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(wid,'general',0,0,'',0,uid,t))
        cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO channel_members VALUES(?,?,?)',(cid,uid,t))
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone(); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    return web.json_response({'workspace':ws_obj(w),'general_channel':channel_obj(ch)},status=201)
@routes.get('/api/workspaces')
async def list_workspaces(req):
    rows=db().execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id',(req['user']['id'],))
    return web.json_response({'workspaces':[ws_obj(x) for x in rows]})
@routes.get('/api/workspaces/{slug}/members')
async def list_members(req):
    w=getws(req.match_info['slug'])
    if not is_member(req['user']['id'],w['id']): fail(403,'not a member')
    rows=db().execute('SELECT * FROM members WHERE workspace_id=? ORDER BY user_id',(w['id'],))
    return web.json_response({'members':[member_entry(x) for x in rows]})
@routes.patch('/api/workspaces/{slug}')
async def patch_workspace(req):
    w=getws(req.match_info['slug']); uid=req['user']['id']
    if role_of(uid,w['id']) not in ('owner','admin'): fail(403,'forbidden')
    b=await parse_body(req)
    if 'name' in b and (not isinstance(b['name'],str) or not b['name'].strip()): fail(400,'invalid name')
    if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'): fail(400,'invalid join_mode')
    with tx() as c:
        if 'name' in b: c.execute('UPDATE workspaces SET name=? WHERE id=?',(b['name'],w['id']))
        if 'join_mode' in b: c.execute('UPDATE workspaces SET join_mode=? WHERE id=?',(b['join_mode'],w['id']))
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
    return web.json_response({'workspace':ws_obj(w)})
@routes.patch('/api/workspaces/{slug}/members/{user_id}')
async def patch_member(req):
    w=getws(req.match_info['slug']); uid=req['user']['id']; actor=role_of(uid,w['id'])
    if actor not in ('owner','admin'): fail(403,'forbidden')
    b=await parse_body(req); role=b.get('role')
    if role not in ('admin','member','guest'): fail(400,'invalid role')
    target=as_id(req.match_info['user_id'])
    old=role_of(target,w['id']) if target is not None else None
    if old is None: fail(404,'user not found')
    if old=='owner' or (actor=='admin' and old=='admin' and target!=uid): fail(403,'forbidden')
    with tx() as c: c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],target)); r=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
    return web.json_response({'member':member_entry(r)})
@routes.post('/api/workspaces/{slug}/channels')
async def create_channel(req):
    w=getws(req.match_info['slug']); uid=req['user']['id']; role=role_of(uid,w['id'])
    if role not in ('owner','admin','member'): fail(403,'forbidden')
    b=await parse_body(req); name=b.get('name'); private=b.get('is_private',False); topic=b.get('topic','')
    if private is None: private=False
    if topic is None: topic=''
    if private is True and role not in ('owner','admin'): fail(403,'forbidden')
    if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name) or not isinstance(private,bool) or not isinstance(topic,str) or len(topic)>250: fail(400,'invalid channel')
    if private and role not in ('owner','admin'): fail(403,'forbidden')
    with tx() as c:
        try:
            t=now(); c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(w['id'],name,int(private),0,topic,0,uid,t))
        except Exception as e:
            if 'UNIQUE' in str(e): fail(409,'channel exists')
            raise
        cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO channel_members VALUES(?,?,?)',(cid,uid,t)); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    return web.json_response({'channel':channel_obj(ch)},status=201)
@routes.post('/api/channels/{id:[0-9]+}/join')
async def join(req):
    cid=int(req.match_info['id']); ch=getch(cid)
    if ch['is_archived']: fail(423,'channel archived')
    w=db().execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); uid=req['user']['id']
    already=db().execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone()
    if ch['is_private']:
        if already: return web.json_response({'channel':channel_obj(ch)})
        fail(403,'forbidden')
    role=role_of(uid,w['id']) if w else None
    if role is None:
        if w['join_mode']!='open': fail(403,'forbidden')
        with tx() as c:
            c.execute('INSERT INTO members VALUES(?,?,?,?)',(w['id'],uid,'member',now()))
            c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?,?)',(cid,uid,now()))
            emit(c,cid,'member.joined',{'user_id':uid,'user':user_obj(req['user'])})
        return web.json_response({'channel':channel_obj(ch)})
    if role=='guest': fail(403,'forbidden')
    with tx() as c:
        changed=c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?,?)',(cid,uid,now())).rowcount
        if changed: emit(c,cid,'member.joined',{'user_id':uid,'user':user_obj(req['user'])})
    return web.json_response({'channel':channel_obj(ch)})

def invitation_obj(r):
    exp=r['expires_at']
    expires=None
    if exp is not None:
        from datetime import datetime,timezone
        expires=datetime.fromtimestamp(float(exp),timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:23]+'Z'
    return {'code':r['code'],'workspace_id':int(r['workspace_id']),'max_uses':int(r['max_uses']),'uses':int(r['uses']),'expires_at':expires,'invited_user_id':int(r['invited_user_id']) if r['invited_user_id'] is not None else None,'created_by':int(r['created_by']),'created_at':r['created_at']}

@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer_ownership(req):
    w=getws(req.match_info['slug']); uid=req['user']['id']
    if role_of(uid,w['id'])!='owner': fail(403,'forbidden')
    b=await parse_body(req); target=as_id(b.get('new_owner_id'))
    if target is None or role_of(target,w['id'])!='admin': fail(400,'target must be admin')
    with tx() as c:
        c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],uid))
        c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],target))
        c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(target,w['id']))
        nw=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
        mr=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
    return web.json_response({'workspace':ws_obj(nw),'member':member_entry(mr)})

@routes.post('/api/workspaces/{slug}/invitations')
async def create_invitation(req):
    w=getws(req.match_info['slug']); uid=req['user']['id']
    if role_of(uid,w['id']) not in ('owner','admin'): fail(403,'forbidden')
    b=await parse_body(req)
    for k in ('max_uses','expires_in_seconds'):
        if k in b and b[k] is not None and (not isinstance(b[k],int) or isinstance(b[k],bool) or (k=='max_uses' and b[k]<1)): fail(400,'invalid invitation')
    if 'invited_user_id' in b and b['invited_user_id'] is not None and as_id(b['invited_user_id']) is None: fail(400,'invalid invited user')
    if 'invited_username' in b and b['invited_username'] is not None and not isinstance(b['invited_username'],str): fail(400,'invalid invited username')
    target_id=as_id(b.get('invited_user_id')) if b.get('invited_user_id') is not None else None
    target_name=b.get('invited_username')
    if target_id is not None and not user_by_id(target_id): fail(404,'user not found')
    byname=db().execute('SELECT id FROM users WHERE username=?',(target_name,)).fetchone() if target_name is not None else None
    if target_name is not None and not byname: fail(404,'user not found')
    if target_id is not None and target_name is not None and target_id!=byname['id']: fail(400,'different users')
    if target_id is None and byname: target_id=byname['id']
    maxuses=1 if target_id is not None else (b.get('max_uses') if b.get('max_uses') is not None else 1)
    import time,secrets
    created=now(); exp=None
    if b.get('expires_in_seconds') is not None: exp=str(time.time()+b['expires_in_seconds'])
    code=secrets.token_hex(8)
    with tx() as c:
        c.execute('INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)',(code,w['id'],uid,target_id,maxuses,0,exp,created))
        r=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone()
    return web.json_response({'invitation':invitation_obj(r)},status=201)

def active_inv(r):
    import time
    return not r['revoked'] and int(r['uses'])<int(r['max_uses']) and (r['expires_at'] is None or time.time()<float(r['expires_at']))
@routes.get('/api/workspaces/{slug}/invitations')
async def list_invitations(req):
    w=getws(req.match_info['slug']); uid=req['user']['id']
    if role_of(uid,w['id']) not in ('owner','admin'): fail(403,'forbidden')
    rows=db().execute('SELECT * FROM invitations WHERE workspace_id=? ORDER BY created_at',(w['id'],))
    return web.json_response({'invitations':[invitation_obj(x) for x in rows if active_inv(x)]})

@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke_invitation(req):
    w=getws(req.match_info['slug']); uid=req['user']['id']
    if role_of(uid,w['id']) not in ('owner','admin'): fail(403,'forbidden')
    r=db().execute('SELECT * FROM invitations WHERE code=? AND workspace_id=?',(req.match_info['code'],w['id'])).fetchone()
    if not r: fail(404,'invitation not found')
    with tx() as c: c.execute('UPDATE invitations SET revoked=1 WHERE code=?',(r['code'],))
    return web.json_response({'deleted':True})

@routes.post('/api/invitations/{code}/accept')
async def accept_invitation(req):
    code=req.match_info['code']; uid=req['user']['id']
    r=db().execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone()
    if not r or not active_inv(r): fail(404,'invitation not found')
    if r['invited_user_id'] is not None and int(r['invited_user_id'])!=uid: fail(403,'invitation targeted')
    existing=db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(r['workspace_id'],uid)).fetchone()
    if existing:
        return web.json_response({'workspace':ws_obj(db().execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()),'member':member_entry(existing)})
    with tx() as c:
        changed=c.execute('UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses AND revoked=0',(code,)).rowcount
        if not changed: fail(404,'invitation not found')
        c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?,?)',(r['workspace_id'],uid,'member',now()))
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()
        m=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(r['workspace_id'],uid)).fetchone()
    return web.json_response({'workspace':ws_obj(w),'member':member_entry(m)})
