import sqlite3,json
from aiohttp import web
from core import db,tx,now,parse_body,as_id,head,emit,message_obj,user_by_id,role_of,fail
routes=web.RouteTableDef()
def ch(c,i):
    r=c.execute('SELECT * FROM channels WHERE id=?',(i,)).fetchone()
    if not r: fail(404,'channel not found')
    return r
def access(c,x,u):
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(x['workspace_id'],)).fetchone()
    r=role_of(c,w['id'],u); cm=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(x['id'],u)).fetchone()
    if not cm and (x['is_private'] or r not in ('owner','admin','member')): fail(403,'forbidden')
def archived(x):
    if x['is_archived']: fail(423,'channel archived')

def command_of(body):
    if not isinstance(body,str) or not body.startswith('/') or body.startswith('//'):
        return (None,None)
    rest=body[1:]
    if not rest or rest.startswith((' ','\t','\r','\n')):
        return ('', '')
    parts=rest.split(None,1)
    cmd=parts[0]
    text=parts[1].strip() if len(parts)>1 else ''
    return (cmd,text)
def command_result(c,x,uid,cmd,text,raw):
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(x['workspace_id'],)).fetchone()
    role=role_of(c,w['id'],uid) if w else None
    cm=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(x['id'],uid)).fetchone()
    if cmd in ('me','shrug'):
        if cmd=='me' and not text: fail(400,'command text required')
        return (text+' ¯\\_(ツ)_/¯') if cmd=='shrug' and text else ('¯\\_(ツ)_/¯' if cmd=='shrug' else raw)
    if cmd not in ('topic','invite','archive','unarchive'): fail(400,'unknown command')
    if cmd=='topic':
        if not cm and (not w or w['owner_id']!=uid): fail(403,'forbidden')
        if len(text)>250: fail(400,'invalid topic')
        with tx(c):
            c.execute('UPDATE channels SET topic=? WHERE id=?',(text,x['id']))
            y=c.execute('SELECT * FROM channels WHERE id=?',(x['id'],)).fetchone()
            emit(c,x['id'],'channel.updated',{'channel':__import__('core').channel_obj(y)})
        y=c.execute('SELECT * FROM channels WHERE id=?',(x['id'],)).fetchone()
        return {'message':None,'channel':__import__('core').channel_obj(y)}
    if cmd=='invite':
        import re
        if not re.fullmatch(r'@[A-Za-z0-9_]+',text): fail(400,'invalid invite')
        u=c.execute('SELECT * FROM users WHERE username=?',(text[1:],)).fetchone()
        if not u or not w or not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone(): fail(400,'invalid invite')
        if not cm: fail(403,'forbidden')
        with tx(c):
            q=c.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(x['id'],u['id'],now()))
            if q.rowcount: emit(c,x['id'],'member.joined',{'user_id':u['id'],'user':__import__('core').user_obj(u)})
        return {'message':None,'invited_user':__import__('core').user_obj(u),'channel':__import__('core').channel_obj(x)}
    if not w or w['owner_id']!=uid: fail(403,'forbidden')
    flag=cmd=='archive'
    if bool(x['is_archived'])!=flag:
        with tx(c):
            c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(flag),x['id']))
            y=c.execute('SELECT * FROM channels WHERE id=?',(x['id'],)).fetchone()
            emit(c,x['id'],'channel.archived' if flag else 'channel.unarchived',{'channel':__import__('core').channel_obj(y)})
        x=c.execute('SELECT * FROM channels WHERE id=?',(x['id'],)).fetchone()
    return {'message':None,'channel':__import__('core').channel_obj(x)}

def lim(req):
    v=req.query.get('limit','50')
    if v=='': v='50'
    if not v.isdigit() or not 1<=int(v)<=200: fail(400,'invalid limit')
    return int(v)
def cur(req,kind,default=None):
    z=req.query.get('cursor')
    if not z:return default
    try:
        import base64
        x=json.loads(base64.urlsafe_b64decode(z+'='*((4-len(z)%4)%4)))
        if not isinstance(x,dict) or x.get('kind')!=kind or not isinstance(x.get('id'),int) or x['id']<=0: raise ValueError()
        return x['id']
    except Exception: fail(400,'invalid cursor')
def cursor(kind,i):
    import base64
    return base64.urlsafe_b64encode(json.dumps({'kind':kind,'id':int(i)},separators=(',',':')).encode()).decode().rstrip('=')
@routes.post('/api/channels/{id:[0-9]+}/messages')
async def post(req):
    c=db(); x=ch(c,int(req.match_info['id'])); b=await parse_body(req)
    body=b.get('body'); cmd,text=command_of(body)
    if isinstance(body,str) and body.startswith('/') and not body.startswith('//') and cmd not in ('me','shrug','topic','invite','archive','unarchive'): c.close(); fail(400,'unknown command')
    if x['is_archived'] and cmd!='unarchive': c.close(); fail(423,'channel archived')
    access(c,x,req['user']['id'])
    if cmd:
        if cmd=='unarchive' and x['is_archived']:
            out=command_result(c,x,req['user']['id'],cmd,text,body); c.close(); return web.json_response(out,status=201)
        if cmd not in ('me','shrug') and cmd not in ('topic','invite','archive','unarchive'): c.close(); fail(400,'unknown command')
        if cmd in ('topic','invite','archive','unarchive'):
            out=command_result(c,x,req['user']['id'],cmd,text,body); c.close(); return web.json_response(out,status=201)
        body=command_result(c,x,req['user']['id'],cmd,text,body)

    if not isinstance(body,str) or not body.strip(): c.close(); fail(400,'invalid body')
    parent=as_id(b.get('parent_id')) if b.get('parent_id') is not None else None
    if b.get('parent_id') is not None and parent is None: c.close(); fail(400,'invalid parent')
    if parent:
        p=c.execute('SELECT * FROM messages WHERE id=?',(parent,)).fetchone()
        if not p or p['deleted']: c.close(); fail(404,'parent not found')
        if p['channel_id']!=x['id']: c.close(); fail(400,'wrong channel')
    fs=b.get('file_ids')
    if fs not in (None,[]) and not isinstance(fs,list): c.close(); fail(400,'invalid files')
    if fs:
        if len(set(str(z) for z in fs)) != len(fs): c.close(); fail(400,'invalid file')
        for fid in fs:
            q=as_id(fid)
            if q is None or not c.execute('SELECT 1 FROM files WHERE id=? AND uploader_id=? AND message_id IS NULL',(q,req['user']['id'])).fetchone(): c.close(); fail(400,'invalid file')
    with tx(c):
        t=now(); r=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,event_id,created_at) VALUES(?,?,?,?,?,?)',(x['id'],req['user']['id'],body,parent,head(c,x['id'])+1,t)).lastrowid
        if fs:
            for pos,fid in enumerate(fs): c.execute('UPDATE files SET message_id=?,pos=? WHERE id=?',(r,pos,as_id(fid)))
        m=c.execute('SELECT * FROM messages WHERE id=?',(r,)).fetchone()
        for uid in __import__('core').resolve_mentions(c,x['id'],req['user']['id'],body): c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(r,uid))
        m=c.execute('SELECT * FROM messages WHERE id=?',(r,)).fetchone(); frame=emit(c,x['id'],'message.reply' if parent else 'message.created',{'message':message_obj(c,m),**({'parent_id':parent} if parent else {})})
        c.execute('UPDATE messages SET event_id=? WHERE id=?',(frame['event_id'],r))
    m=c.execute('SELECT * FROM messages WHERE id=?',(r,)).fetchone(); out=message_obj(c,m); c.close(); return web.json_response({'message':out},status=201)
@routes.get('/api/channels/{id:[0-9]+}/messages')
async def listing(req):
    c=db(); x=ch(c,int(req.match_info['id'])); access(c,x,req['user']['id']); n=lim(req); last=cur(req,'messages')
    q='SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0 '+('AND id<? ' if last else '')+'ORDER BY id DESC LIMIT ?'
    rows=c.execute(q,(x['id'],last,n+1) if last else (x['id'],n+1)).fetchall(); more=len(rows)>n; rows=rows[:n]; out=[message_obj(c,r) for r in rows]; c.close()
    return web.json_response({'messages':out,'next_cursor':cursor('messages',rows[-1]['id']) if more else None})
@routes.get('/api/messages/{id:[0-9]+}/replies')
async def replies(req):
    c=db(); p=c.execute('SELECT * FROM messages WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not p or p['deleted']: c.close(); fail(404,'message not found')
    x=ch(c,p['channel_id']); access(c,x,req['user']['id']); n=lim(req); last=cur(req,'replies')
    q='SELECT * FROM messages WHERE parent_id=? AND deleted=0 '+('AND id>? ' if last else '')+'ORDER BY id ASC LIMIT ?'
    rows=c.execute(q,(p['id'],last,n+1) if last else (p['id'],n+1)).fetchall(); more=len(rows)>n; rows=rows[:n]; out=[message_obj(c,r) for r in rows]; c.close()
    return web.json_response({'replies':out,'next_cursor':cursor('replies',rows[-1]['id']) if more else None})
@routes.patch('/api/messages/{id:[0-9]+}')
async def edit(req):
    c=db(); m=c.execute('SELECT * FROM messages WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not m: c.close(); fail(404,'message not found')
    x=ch(c,m['channel_id']); archived(x)
    if m['deleted']: c.close(); fail(409,'deleted')
    if m['author_id']!=req['user']['id']: c.close(); fail(403,'forbidden')
    b=await parse_body(req)
    if not isinstance(b.get('body'),str) or not b['body'].strip(): c.close(); fail(400,'invalid body')
    with tx(c):
        c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b['body'],now(),m['id']))
        c.execute('DELETE FROM mentions WHERE message_id=?',(m['id'],))
        for uid in __import__('core').resolve_mentions(c,x['id'],m['author_id'],b['body']): c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(m['id'],uid))
        m=c.execute('SELECT * FROM messages WHERE id=?',(m['id'],)).fetchone(); emit(c,x['id'],'message.updated',{'message':message_obj(c,m)})
    out=message_obj(c,m); c.close(); return web.json_response({'message':out})
@routes.delete('/api/messages/{id:[0-9]+}')
async def delete(req):
    c=db(); m=c.execute('SELECT * FROM messages WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not m: c.close(); fail(404,'message not found')
    x=ch(c,m['channel_id']); archived(x); w=c.execute('SELECT * FROM workspaces WHERE id=?',(x['workspace_id'],)).fetchone()
    if m['author_id']!=req['user']['id'] and w['owner_id']!=req['user']['id']: c.close(); fail(403,'forbidden')
    if not m['deleted']:
        with tx(c):
            c.execute('UPDATE messages SET deleted=1 WHERE id=?',(m['id'],)); emit(c,x['id'],'message.deleted',{'message_id':m['id'],'parent_id':m['parent_id'],'message':{'id':m['id'],'channel_id':x['id'],'parent_id':m['parent_id']}})
    c.close(); return web.json_response({'deleted':True})
@routes.post('/api/messages/{id:[0-9]+}/reactions')
async def react(req):
    c=db(); m=c.execute('SELECT * FROM messages WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not m or m['deleted']: c.close(); fail(404,'message not found')
    x=ch(c,m['channel_id']); archived(x); access(c,x,req['user']['id']); b=await parse_body(req); e=b.get('emoji')
    if not isinstance(e,str) or not e: c.close(); fail(400,'invalid emoji')
    old=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m['id'],req['user']['id'],e)).fetchone()
    if not old:
        with tx(c):
            c.execute('INSERT INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(m['id'],req['user']['id'],e)); m=c.execute('SELECT * FROM messages WHERE id=?',(m['id'],)).fetchone(); emit(c,x['id'],'reaction.added',{'message_id':m['id'],'emoji':e,'user_id':req['user']['id'],'reactions':message_obj(c,m)['reactions']})
    m=c.execute('SELECT * FROM messages WHERE id=?',(m['id'],)).fetchone(); out=message_obj(c,m)['reactions']; c.close(); return web.json_response({'reactions':out})
@routes.delete('/api/messages/{id:[0-9]+}/reactions/{emoji}')
async def unreact(req):
    c=db(); m=c.execute('SELECT * FROM messages WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not m or m['deleted']: c.close(); fail(404,'message not found')
    x=ch(c,m['channel_id']); archived(x); access(c,x,req['user']['id']); e=req.match_info['emoji']; old=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m['id'],req['user']['id'],e)).fetchone()
    if old:
        with tx(c):
            c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m['id'],req['user']['id'],e)); m=c.execute('SELECT * FROM messages WHERE id=?',(m['id'],)).fetchone(); emit(c,x['id'],'reaction.removed',{'message_id':m['id'],'emoji':e,'user_id':req['user']['id'],'reactions':message_obj(c,m)['reactions']})
    m=c.execute('SELECT * FROM messages WHERE id=?',(m['id'],)).fetchone(); out=message_obj(c,m)['reactions']; c.close(); return web.json_response({'reactions':out})

@routes.get('/api/search')
async def search(req):
    q=req.query.get('q')
    if not isinstance(q,str) or not q.strip(): fail(400,'invalid query')
    n=lim(req); last=cur(req,'search'); c=db(); args=[]; sql='SELECT m.* FROM messages m JOIN channels x ON x.id=m.channel_id WHERE m.deleted=0 AND lower(m.body) LIKE lower(?) ESCAPE "\\"'
    args.append('%'+q.strip().replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%')
    wid=req.query.get('workspace_id')
    if wid is not None:
        z=as_id(wid)
        if z is None: c.close(); fail(400,'invalid workspace_id')
        if not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(z,req['user']['id'])).fetchone(): c.close(); return web.json_response({'results':[],'next_cursor':None})
        sql+=' AND x.workspace_id=?'; args.append(z)
    sql+=' AND EXISTS (SELECT 1 FROM members wm WHERE wm.workspace_id=x.workspace_id AND wm.user_id=?)'; args.append(req['user']['id'])
    sql+=' AND (EXISTS (SELECT 1 FROM channel_members cm WHERE cm.channel_id=x.id AND cm.user_id=?) OR EXISTS (SELECT 1 FROM members gm WHERE gm.workspace_id=x.workspace_id AND gm.user_id=? AND gm.role IN (\'owner\',\'admin\',\'member\') AND x.is_private=0))'; args.extend([req['user']['id'],req['user']['id']])
    if last: sql+=' AND m.id<?'; args.append(last)
    sql+=' ORDER BY m.id DESC LIMIT ?'; args.append(n+1)
    rows=c.execute(sql,args).fetchall(); more=len(rows)>n; rows=rows[:n]; out=[message_obj(c,r) for r in rows]; c.close()
    return web.json_response({'results':out,'next_cursor':cursor('search',rows[-1]['id']) if more else None})
@routes.post('/api/messages/{id:[0-9]+}/pin')
async def pin(req):
    c=db(); m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(int(req.match_info['id']),)).fetchone()
    if not m: c.close(); fail(404,'message not found')
    x=ch(c,m['channel_id']); archived(x); access(c,x,req['user']['id'])
    r=c.execute('SELECT * FROM pins WHERE message_id=?',(m['id'],)).fetchone()
    if not r:
        with tx(c):
            c.execute('INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)',(m['id'],x['id'],req['user']['id'],now()))
            r=c.execute('SELECT * FROM pins WHERE message_id=?',(m['id'],)).fetchone()
    out={'message_id':int(r['message_id']),'pinned_by':int(r['pinned_by']),'pinned_at':r['pinned_at']}; c.close(); return web.json_response({'pin':out})
@routes.delete('/api/messages/{id:[0-9]+}/pin')
async def unpin(req):
    c=db(); m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(int(req.match_info['id']),)).fetchone()
    if not m: c.close(); fail(404,'message not found')
    x=ch(c,m['channel_id']); archived(x); access(c,x,req['user']['id'])
    with tx(c): c.execute('DELETE FROM pins WHERE message_id=?',(m['id'],))
    c.close(); return web.json_response({'unpinned':True})
@routes.get('/api/channels/{id:[0-9]+}/pins')
async def list_pins(req):
    c=db(); x=ch(c,int(req.match_info['id'])); access(c,x,req['user']['id']); n=lim(req); last=cur(req,'pins')
    sql='SELECT p.id AS pin_id,p.message_id,p.channel_id,p.pinned_by,p.pinned_at FROM pins p JOIN messages m ON m.id=p.message_id WHERE p.channel_id=? AND m.deleted=0'
    args=[x['id']]
    if last: sql+=' AND p.id<?'; args.append(last)
    sql+=' ORDER BY p.id DESC LIMIT ?'; args.append(n+1)
    rows=c.execute(sql,args).fetchall(); more=len(rows)>n; rows=rows[:n]; out=[]
    for r in rows:
        mm=c.execute('SELECT * FROM messages WHERE id=?',(r['message_id'],)).fetchone()
        out.append({'message':message_obj(c,mm),'pinned_by':int(r['pinned_by']),'pinned_at':r['pinned_at'],'message_id':int(r['message_id'])})
    c.close(); return web.json_response({'pins':out,'next_cursor':cursor('pins',rows[-1]['pin_id']) if more else None})
