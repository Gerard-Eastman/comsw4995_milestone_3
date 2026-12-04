from aiohttp import web
from core import db,tx,now,parse_body,fail,as_id,file_obj,user_obj,emit_global
routes=web.RouteTableDef()
@routes.post('/api/dms')
async def create_dm(req):
    b=await parse_body(req); target=as_id(b.get('user_id'))
    if target is None: fail(400,'invalid user_id')
    uid=int(req['user']['id'])
    if target==uid: fail(400,'cannot dm self')
    other=db().execute('SELECT id FROM users WHERE id=?',(target,)).fetchone()
    if not other: fail(404,'user not found')
    low,high=sorted((uid,target)); name=f'dm:{low}:{high}'
    with tx() as c:
        found=c.execute('SELECT id FROM channels WHERE is_dm=1 AND name=?',(name,)).fetchone()
        if found: cid=int(found['id'])
        else:
            shared=c.execute('SELECT MIN(a.workspace_id) wid FROM members a JOIN members b ON a.workspace_id=b.workspace_id WHERE a.user_id=? AND b.user_id=?',(uid,target)).fetchone()
            wid=int(shared['wid']) if shared['wid'] is not None else 0
            t=now()
            c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(wid,name,1,1,'',0,uid,t))
            cid=int(c.execute('SELECT last_insert_rowid()').fetchone()[0])
            c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?,?)',(cid,uid,t))
            c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?,?)',(cid,target,t))
    return web.json_response({'channel_id':cid})

@routes.post('/api/files')
async def upload_file(req):
    if not req.content_type.startswith('multipart/form-data'): fail(400,'multipart required')
    try: form=await req.post()
    except Exception: fail(400,'invalid multipart')
    f=form.get('file')
    if not hasattr(f,'filename') or not getattr(f,'filename',None) or not hasattr(f,'file'): fail(400,'file required')
    data=f.file.read()
    if len(data)>10485760: fail(413,'file too large')
    import os
    ctype=f.content_type or 'application/octet-stream'; created=now()
    with tx() as c:
        c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at) VALUES(?,?,?,?,?)',(req['user']['id'],f.filename,ctype,len(data),created))
        fid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
        os.makedirs('/app/data/files',exist_ok=True)
        open('/app/data/files/'+str(fid),'wb').write(data)
        r=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
    return web.json_response({'file':file_obj(r)},status=201)
@routes.get('/api/files/{id:[0-9]+}')
async def get_file(req):
    r=db().execute('SELECT * FROM files WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not r: fail(404,'file not found')
    return web.json_response({'file':file_obj(r)})
@routes.get('/api/files/{id:[0-9]+}/download')
async def download_file(req):
    r=db().execute('SELECT * FROM files WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not r: fail(404,'file not found')
    import re
    name=''.join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else '_' for ch in r['filename'])
    return web.Response(body=open('/app/data/files/'+str(r['id']),'rb').read(),headers={'Content-Type':r['content_type'],'Content-Disposition':'attachment; filename="'+name+'"'})

@routes.patch('/api/users/me')
async def patch_me(req):
    b=await parse_body(req)
    allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
    vals={}
    import zoneinfo
    for k in allowed:
        if k in b:
            v=b[k]
            if not isinstance(v,str): fail(400,'invalid profile')
            if k=='display_name' and (len(v)<1 or len(v)>80 or not v.strip()): fail(400,'invalid display_name')
            if k=='status_text' and len(v)>100: fail(400,'invalid status_text')
            if k=='status_emoji' and len(v)>64: fail(400,'invalid status_emoji')
            if k=='avatar_url' and len(v)>500: fail(400,'invalid avatar_url')
            if k=='timezone' and (len(v)<1 or len(v)>64):
                fail(400,'invalid timezone')
            if k=='timezone':
                try: zoneinfo.ZoneInfo(v)
                except Exception: fail(400,'invalid timezone')
            vals[k]=v
    with tx() as c:
        if vals:
            c.execute('UPDATE users SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',tuple(vals.values())+(req['user']['id'],))
        r=c.execute('SELECT * FROM users WHERE id=?',(req['user']['id'],)).fetchone()
        emit_global(c,{'type':'user.updated','user':user_obj(r)})
    return web.json_response({'user':user_obj(r)})

import re
def group_obj(r):
    return {'id':int(r['id']),'handle':r['handle'],'name':r['name'],'member_user_ids':[int(x['user_id']) for x in db().execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(r['id'],))]}
def ws_for(slug):
    r=db().execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not r: fail(404,'workspace not found')
    return r
def ensure_ws_member(w,uid):
    if not db().execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone(): fail(403,'forbidden')
def valid_group_inputs(b,w):
    h=b.get('handle')
    if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here'): fail(400,'invalid handle')
    n=b.get('name',h)
    if n is None: n=h
    if not isinstance(n,str) or not n.strip() or len(n)>80: fail(400,'invalid name')
    ids=b.get('user_ids',[])
    if ids is None: ids=[]
    if not isinstance(ids,list): fail(400,'invalid user_ids')
    out=[]
    for x in ids:
        i=as_id(x)
        if i is None and isinstance(x,str):
            u=db().execute('SELECT id FROM users WHERE username=?',(x,)).fetchone()
            i=int(u['id']) if u else None
        if i is None or i in out: fail(400,'invalid user_ids')
        out.append(i)
    return h,n,out
@routes.get('/api/workspaces/{slug}/groups')
async def list_groups(req):
    w=ws_for(req.match_info['slug']); ensure_ws_member(w,req['user']['id'])
    return web.json_response({'groups':[group_obj(x) for x in db().execute('SELECT * FROM groups WHERE workspace_id=? ORDER BY id',(w['id'],))]})
@routes.post('/api/workspaces/{slug}/groups')
async def create_group(req):
    w=ws_for(req.match_info['slug']); ensure_ws_member(w,req['user']['id']); b=await parse_body(req)
    h=b.get('handle')
    if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here'): fail(400,'invalid handle')
    n=b.get('name',h)
    if n is None: n=h
    if not isinstance(n,str) or not n.strip() or len(n)>80: fail(400,'invalid name')
    ids=b.get('user_ids',[])
    if ids is None: ids=[]
    if not isinstance(ids,list): fail(400,'invalid user_ids')
    out=[]
    for x in ids:
        i=as_id(x)
        valid=i is not None and i not in out and db().execute('SELECT 1 FROM users WHERE id=?',(i,)).fetchone() and (db().execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],i)).fetchone() or db().execute('SELECT 1 FROM channel_members cm JOIN channels c ON c.id=cm.channel_id WHERE c.workspace_id=? AND cm.user_id=?',(w['id'],i)).fetchone())
        if not valid: fail(400,'invalid user_ids')
        out.append(int(i))
    with tx() as c:
        try: c.execute('INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)',(w['id'],h,n,req['user']['id'],now()))
        except Exception as e:
            if 'UNIQUE' in str(e): fail(409,'group exists')
            raise
        gid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
        for i in out: c.execute('INSERT INTO group_members VALUES(?,?)',(gid,i))
        r=c.execute('SELECT * FROM groups WHERE id=?',(gid,)).fetchone()
    return web.json_response({'group':group_obj(r)},status=201)
@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(req):
    w=ws_for(req.match_info['slug']); r=db().execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if not r: fail(404,'group not found')
    if r['created_by']!=req['user']['id'] and w['owner_id']!=req['user']['id']: fail(403,'forbidden')
    b=await parse_body(req)
    if 'name' in b:
        n=b['name']
        if n is None or not isinstance(n,str) or not n.strip() or len(n)>80: fail(400,'invalid name')
    else: n=r['name']
    ids=b.get('user_ids',None)
    if ids is not None:
        if not isinstance(ids,list): fail(400,'invalid user_ids')
        out=[]
        for x in ids:
            i=as_id(x)
            if i is None or i in out or not db().execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],i)).fetchone(): fail(400,'invalid user_ids')
            out.append(int(i))
    with tx() as c:
        c.execute('UPDATE groups SET name=? WHERE id=?',(n,r['id']))
        if ids is not None:
            c.execute('DELETE FROM group_members WHERE group_id=?',(r['id'],))
            for i in out: c.execute('INSERT INTO group_members VALUES(?,?)',(r['id'],i))
        r=c.execute('SELECT * FROM groups WHERE id=?',(r['id'],)).fetchone()
    return web.json_response({'group':group_obj(r)})
@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(req):
    w=ws_for(req.match_info['slug']); r=db().execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if r and r['created_by']!=req['user']['id'] and w['owner_id']!=req['user']['id']: fail(403,'forbidden')
    if r:
        with tx() as c:
            c.execute('DELETE FROM group_members WHERE group_id=?',(r['id'],)); c.execute('DELETE FROM groups WHERE id=?',(r['id'],))
    return web.json_response({'deleted':True})
