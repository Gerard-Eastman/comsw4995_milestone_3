import sqlite3
from aiohttp import web
import os, re
from core import db, tx, now, parse_body, as_id, user_by_id, user_obj, fail
routes=web.RouteTableDef()
@routes.post('/api/dms')
async def create_dm(req):
    b=await parse_body(req)
    if 'user_id' not in b or as_id(b.get('user_id')) is None: fail(400,'invalid user_id')
    target=as_id(b['user_id']); uid=req['user']['id']
    if target==uid: fail(400,'cannot dm self')
    c=db(); other=user_by_id(c,target)
    if not other: c.close(); fail(404,'user not found')
    low,high=sorted((uid,target)); name=f'dm:{low}:{high}'
    existing=c.execute('SELECT id FROM channels WHERE is_dm=1 AND name=?',(name,)).fetchone()
    if existing:
        cid=int(existing['id']); c.close(); return web.json_response({'channel_id':cid})
    shared=c.execute('''SELECT MIN(w.id) wid FROM workspaces w
        JOIN members m1 ON m1.workspace_id=w.id AND m1.user_id=?
        JOIN members m2 ON m2.workspace_id=w.id AND m2.user_id=?''',(uid,target)).fetchone()['wid']
    wid=int(shared) if shared is not None else 0
    try:
        with tx(c):
            t=now()
            row=c.execute('''INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at)
                VALUES(?,?,?,?,?,?,?,?)''',(wid,name,1,1,'',0,uid,t))
            cid=row.lastrowid
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,uid,t))
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,target,t))
    except Exception:
        existing=c.execute('SELECT id FROM channels WHERE is_dm=1 AND name=?',(name,)).fetchone()
        if not existing: c.close(); raise
        cid=int(existing['id'])
    c.close(); return web.json_response({'channel_id':int(cid)})

@routes.post('/api/files')
async def upload_file(req):
    if not req.content_type.startswith('multipart/'):
        fail(400,'multipart required')
    try: form=await req.post()
    except web.HTTPRequestEntityTooLarge: fail(413,'file too large')
    f=form.get('file')
    if not isinstance(f,web.FileField) or not f.filename: fail(400,'file required')
    data=f.file.read()
    if len(data)>10485760: fail(413,'file too large')
    c=db(); t=now()
    with tx(c):
        r=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,data,message_id,pos,created_at) VALUES(?,?,?,?,?,?,?,?)',(req['user']['id'],f.filename,f.content_type or 'application/octet-stream',len(data),data,None,None,t)).lastrowid
    os.makedirs('/app/data/files',exist_ok=True)
    with open('/app/data/files/'+str(r),'wb') as out: out.write(data)
    row=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(r,)).fetchone(); c.close()
    return web.json_response({'file':{'id':int(row['id']),'uploader_id':int(row['uploader_id']),'filename':row['filename'],'content_type':row['content_type'],'size':int(row['size']),'created_at':row['created_at']}},status=201)
def file_row(c,i):
    r=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(i,)).fetchone()
    if not r: fail(404,'file not found')
    return r
def file_json(r):
    return {'id':int(r['id']),'uploader_id':int(r['uploader_id']),'filename':r['filename'],'content_type':r['content_type'],'size':int(r['size']),'created_at':r['created_at']}
@routes.get('/api/files/{id:[0-9]+}')
async def get_file(req):
    c=db(); r=file_row(c,int(req.match_info['id'])); out=file_json(r); c.close(); return web.json_response({'file':out})
@routes.get('/api/files/{id:[0-9]+}/download')
async def download_file(req):
    c=db(); r=file_row(c,int(req.match_info['id'])); c.close()
    path='/app/data/files/'+str(r['id'])
    try: data=open(path,'rb').read()
    except OSError: data=b''
    name=''.join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else '_' for ch in r['filename'])
    return web.Response(body=data,headers={'Content-Type':r['content_type'],'Content-Disposition':'attachment; filename="'+name+'"'})

def ensure_groups(c):
    c.execute('CREATE TABLE IF NOT EXISTS presence (conn_id TEXT PRIMARY KEY, user_id INTEGER, node_id INTEGER)')
    c.execute('CREATE TABLE IF NOT EXISTS groups (id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id INTEGER NOT NULL, handle TEXT NOT NULL, name TEXT NOT NULL, created_by INTEGER NOT NULL, created_at TEXT NOT NULL, UNIQUE(workspace_id,handle))')
    c.execute('CREATE TABLE IF NOT EXISTS group_members (group_id INTEGER NOT NULL, user_id INTEGER NOT NULL, PRIMARY KEY(group_id,user_id))')
def group_obj(c,r):
    ids=[int(x['user_id']) for x in c.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(r['id'],)).fetchall()]
    return {'id':int(r['id']),'handle':r['handle'],'name':r['name'],'member_user_ids':ids}
def group_ws(c,slug):
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not w: fail(404,'workspace not found')
    if not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],_uid)).fetchone(): fail(403,'forbidden')
    return w
def valid_group(c,w,b,patch=False):
    import re
    if not patch or 'name' in b:
        name=b.get('name')
        if name is None and patch: name=None
        elif name is None: name=''
        elif not isinstance(name,str) or not name.strip() or len(name)>80: fail(400,'invalid name')
    ids=b.get('user_ids') if 'user_ids' in b else None
    if ids is not None:
        if not isinstance(ids,list): fail(400,'invalid user_ids')
        seen=set()
        for z in ids:
            i=as_id(z)
            if i is None or i in seen or not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],i)).fetchone(): fail(400,'invalid user_ids')
            seen.add(i)
    return name,ids
async def group_request(req):
    global _uid
    _uid=req['user']['id']
    c=db(); ensure_groups(c); w=group_ws(c,req.match_info['slug']); return c,w
@routes.get('/api/workspaces/{slug}/groups')
async def list_groups(req):
    c,w=await group_request(req); rows=c.execute('SELECT * FROM groups WHERE workspace_id=? ORDER BY id',(w['id'],)).fetchall(); out=[group_obj(c,r) for r in rows]; c.close(); return web.json_response({'groups':out})
@routes.post('/api/workspaces/{slug}/groups')
async def create_group(req):
    c,w=await group_request(req); b=await parse_body(req)
    import re
    h=b.get('handle')
    if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here'): c.close(); fail(400,'invalid handle')
    nm=b.get('name')
    if nm is None: nm=h
    if not isinstance(nm,str) or not nm.strip() or len(nm)>80: c.close(); fail(400,'invalid name')
    ids=b.get('user_ids')
    if ids is None: ids=[]
    if not isinstance(ids,list): c.close(); fail(400,'invalid user_ids')
    seen=set()
    normalized=[]
    for z in ids:
        i=as_id(z)
        if i is None or not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],i)).fetchone(): c.close(); fail(400,'invalid user_ids')
        if i in seen: continue
        seen.add(i); normalized.append(i)
    ids=normalized
    try:
        with tx(c):
            t=now(); gid=c.execute('INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)',(w['id'],h,nm,req['user']['id'],t)).lastrowid
            for i in ids: c.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(gid,i))
    except sqlite3.IntegrityError: c.close(); fail(409,'group exists')
    r=c.execute('SELECT * FROM groups WHERE id=?',(gid,)).fetchone(); out=group_obj(c,r); c.close(); return web.json_response({'group':out},status=201)
@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(req):
    c= db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: c.close(); fail(404,'workspace not found')
    r=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if not r: c.close(); fail(404,'group not found')
    if req['user']['id']!=r['created_by'] and req['user']['id']!=w['owner_id']: c.close(); fail(403,'forbidden')
    b=await parse_body(req); nm=b.get('name',r['name']); ids=b.get('user_ids')
    if not isinstance(nm,str) or not nm.strip() or len(nm)>80: c.close(); fail(400,'invalid name')
    if ids is not None:
        if not isinstance(ids,list): c.close(); fail(400,'invalid user_ids')
        seen=set()
        for z in ids:
            i=as_id(z)
            if i is None or i in seen or not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],i)).fetchone(): c.close(); fail(400,'invalid user_ids')
            seen.add(i)
    with tx(c):
        c.execute('UPDATE groups SET name=? WHERE id=?',(nm,r['id']))
        if ids is not None:
            c.execute('DELETE FROM group_members WHERE group_id=?',(r['id'],))
            for i in ids: c.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(r['id'],i))
    r=c.execute('SELECT * FROM groups WHERE id=?',(r['id'],)).fetchone(); out=group_obj(c,r); c.close(); return web.json_response({'group':out})
@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(req):
    c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: c.close(); fail(404,'workspace not found')
    r=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if r and req['user']['id'] not in (r['created_by'],w['owner_id']): c.close(); fail(403,'forbidden')
    if r:
        with tx(c): c.execute('DELETE FROM group_members WHERE group_id=?',(r['id'],)); c.execute('DELETE FROM groups WHERE id=?',(r['id'],))
    c.close(); return web.json_response({'deleted':True})

@routes.patch('/api/users/me')
async def patch_me(req):
    b=await parse_body(req)
    allowed=('display_name','timezone','avatar_url','status_text','status_emoji')
    for k in allowed:
        if k in b and not isinstance(b[k],str): fail(400,'invalid profile')
    if 'display_name' in b and (not b['display_name'].strip() or not 1<=len(b['display_name'])<=80): fail(400,'invalid display_name')
    if 'status_text' in b and len(b['status_text'])>100: fail(400,'invalid status_text')
    if 'status_emoji' in b and len(b['status_emoji'])>64: fail(400,'invalid status_emoji')
    if 'avatar_url' in b and len(b['avatar_url'])>500: fail(400,'invalid avatar_url')
    if 'timezone' in b:
        if not 1<=len(b['timezone'])<=64: fail(400,'invalid timezone')
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo(b['timezone'])
        except Exception: fail(400,'invalid timezone')
    c=db()
    from core import emit_global
    with tx(c):
        vals=[]; args=[]
        for k in allowed:
            if k in b: vals.append(k+'=?'); args.append(b[k])
        if vals: c.execute('UPDATE users SET '+','.join(vals)+' WHERE id=?',args+[req['user']['id']])
        r=c.execute('SELECT * FROM users WHERE id=?',(req['user']['id'],)).fetchone()
        emit_global(c,{'type':'user.updated','user':user_obj(r)})
    r=c.execute('SELECT * FROM users WHERE id=?',(req['user']['id'],)).fetchone(); out=user_obj(r); c.close()
    return web.json_response({'user':out})
