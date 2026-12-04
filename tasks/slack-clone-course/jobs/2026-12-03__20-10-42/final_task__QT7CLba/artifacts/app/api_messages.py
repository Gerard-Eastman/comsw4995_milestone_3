from aiohttp import web
from core import db,tx,now,parse_body,fail,as_id,message_obj,channel_obj,user_obj,emit,enc_cursor,dec_cursor,role_of
from api_channels import channel,need,access,archived
routes=web.RouteTableDef()
def limit(req):
    x=req.query.get('limit')
    if x in (None,''): return 50
    if not x.isdigit() or not 1<=int(x)<=200: fail(400,'invalid limit')
    return int(x)
def reactions(mid):
    out=[]
    for r in db().execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(mid,)):
        x=next((z for z in out if z['emoji']==r['emoji']),None)
        if x is None: x={'emoji':r['emoji'],'count':0,'user_ids':[]}; out.append(x)
        x['user_ids'].append(int(r['user_id'])); x['count']+=1
    return out
def getmsg(mid):
    r=db().execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r or r['deleted']: fail(404,'message not found')
    return r
def frame_message(r): return message_obj(r)
def command_of(body):
    if not isinstance(body,str) or not body.startswith('/') or body.startswith('//'): return None,None
    tail=body[1:]
    if not tail or tail[0].isspace(): fail(400,'unknown command')
    parts=tail.split(None,1); cmd=parts[0] if parts else ''
    text=parts[1].strip() if len(parts)>1 else ''
    if cmd not in ('me','shrug','topic','invite','archive','unarchive'): fail(400,'unknown command')
    return cmd,text

@routes.post('/api/channels/{id:[0-9]+}/messages')
async def post(req):
    ch=channel(int(req.match_info['id'])); b=await parse_body(req); body=b.get('body')
    cmd,text=command_of(body) if isinstance(body,str) else (None,None)
    if ch['is_archived'] and cmd!='unarchive': fail(423,'channel archived')
    need(req['user']['id'],ch)
    if not isinstance(body,str) or not body.strip(): fail(400,'invalid body')
    if cmd in ('topic','invite','archive','unarchive'):
        uid=req['user']['id']; wid=ch['workspace_id']
        if cmd=='topic':
            if role_of(uid,wid)!='owner' and not db().execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone(): fail(403,'forbidden')
            if len(text)>250: fail(400,'invalid topic')
            with tx() as c:
                c.execute('UPDATE channels SET topic=? WHERE id=?',(text,ch['id'])); ch2=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
                emit(c,ch['id'],'channel.updated',{'channel':channel_obj(ch2)})
            return web.json_response({'message':None,'channel':channel_obj(ch2)},status=201)
        if role_of(uid,wid)!='owner': fail(403,'forbidden')
        if cmd in ('archive','unarchive'):
            val=1 if cmd=='archive' else 0
            with tx() as c:
                changed=int(ch['is_archived'])!=val; c.execute('UPDATE channels SET is_archived=? WHERE id=?',(val,ch['id']))
                ch2=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
                if changed: emit(c,ch['id'],'channel.archived' if val else 'channel.unarchived',{'channel':channel_obj(ch2)})
            return web.json_response({'message':None,'channel':channel_obj(ch2)},status=201)
        import re
        if not re.fullmatch(r'@[A-Za-z0-9_]{1,64}',text): fail(400,'invalid invite')
        u=db().execute('SELECT * FROM users WHERE username=?',(text[1:],)).fetchone()
        if not u or not db().execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(wid,u['id'])).fetchone(): fail(400,'invalid invite')
        with tx() as c:
            changed=c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?,?)',(ch['id'],u['id'],now())).rowcount
            if changed: emit(c,ch['id'],'member.joined',{'user_id':u['id'],'user':user_obj(u)})
        return web.json_response({'message':None,'channel':channel_obj(ch),'invited_user':user_obj(u)},status=201)
    if cmd=='me' and not text: fail(400,'empty command')
    if cmd=='shrug': body=(text+' ' if text else '')+'¯\\_(ツ)_/¯'
    parent=b.get('parent_id'); pid=None
    if parent is not None:
        pid=as_id(parent)
        if pid is None: fail(400,'invalid parent')
        p=getmsg(pid)
        if int(p['channel_id'])!=int(ch['id']): fail(400,'parent channel mismatch')
    file_ids=b.get('file_ids')
    if file_ids is not None:
        if not isinstance(file_ids,list): fail(400,'invalid files')
        ids=[as_id(x) for x in file_ids]
        if any(x is None for x in ids) or len(set(ids))!=len(ids): fail(400,'invalid files')
        for fid in ids:
            if not db().execute('SELECT 1 FROM files WHERE id=? AND uploader_id=? AND message_id IS NULL',(fid,req['user']['id'])).fetchone(): fail(400,'invalid files')
    else: ids=[]
    with tx() as c:
        t=now(); c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)',(ch['id'],req['user']['id'],body,pid,t))
        mid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
        for pos,fid in enumerate(ids): c.execute('UPDATE files SET message_id=?,pos=? WHERE id=?',(mid,pos,fid))
        from core import resolve_mentions
        resolve_mentions(c,mid,body,req['user']['id'],ch['id'])
        c.execute('DELETE FROM mentions WHERE message_id=? AND user_id=?',(mid,int(req['user']['id'])))
        r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        kind='message.reply' if pid is not None else 'message.created'; fields={'message':message_obj(r)}
        if pid is not None: fields['parent_id']=pid
        eid,fr=emit(c,ch['id'],kind,fields); c.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,mid))
    return web.json_response({'message':message_obj(r)},status=201)
@routes.get('/api/channels/{id:[0-9]+}/messages')
async def list_messages(req):
    ch=channel(int(req.match_info['id'])); need(req['user']['id'],ch); n=limit(req); cur=dec_cursor(req.query.get('cursor'),'messages')
    q='SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0'; args=[ch['id']]
    if cur is not None: q+=' AND id<?'; args.append(cur)
    q+=' ORDER BY id DESC LIMIT ?'; args.append(n+1)
    rows=list(db().execute(q,args)); more=len(rows)>n; rows=rows[:n]
    return web.json_response({'messages':[message_obj(x) for x in rows],'next_cursor':enc_cursor('messages',rows[-1]['id']) if more else None})
@routes.get('/api/messages/{id:[0-9]+}/replies')
async def replies(req):
    p=getmsg(int(req.match_info['id'])); ch=channel(p['channel_id']); need(req['user']['id'],ch); n=limit(req); cur=dec_cursor(req.query.get('cursor'),'replies')
    q='SELECT * FROM messages WHERE channel_id=? AND parent_id=? AND deleted=0'; args=[ch['id'],p['id']]
    if cur is not None: q+=' AND id>?'; args.append(cur)
    q+=' ORDER BY id ASC LIMIT ?'; args.append(n+1)
    rows=list(db().execute(q,args)); more=len(rows)>n; rows=rows[:n]
    return web.json_response({'replies':[message_obj(x) for x in rows],'next_cursor':enc_cursor('replies',rows[-1]['id']) if more else None})
@routes.patch('/api/messages/{id:[0-9]+}')
async def edit(req):
    raw=db().execute('SELECT * FROM messages WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not raw: fail(404,'message not found')
    if raw['deleted']: fail(409,'message deleted')
    m=raw; ch=channel(m['channel_id']); archived(ch)
    if m['author_id']!=req['user']['id']: fail(403,'forbidden')
    b=await parse_body(req); body=b.get('body')
    if not isinstance(body,str) or not body.strip(): fail(400,'invalid body')
    with tx() as c:
        et=now(); c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(body,et,m['id']))
        c.execute('DELETE FROM mentions WHERE message_id=?',(m['id'],))
        from core import resolve_mentions
        resolve_mentions(c,m['id'],body,req['user']['id'],ch['id'])
        r=c.execute('SELECT * FROM messages WHERE id=?',(m['id'],)).fetchone(); emit(c,ch['id'],'message.updated',{'message':message_obj(r)})
    return web.json_response({'message':message_obj(r)})
@routes.delete('/api/messages/{id:[0-9]+}')
async def delete(req):
    m=db().execute('SELECT * FROM messages WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not m: fail(404,'message not found')
    ch=channel(m['channel_id']); archived(ch)
    if m['author_id']!=req['user']['id'] and role_of(req['user']['id'],ch['workspace_id'])!='owner': fail(403,'forbidden')
    if not m['deleted']:
        with tx() as c:
            c.execute('UPDATE messages SET deleted=1 WHERE id=?',(m['id'],))
            emit(c,ch['id'],'message.deleted',{'message_id':m['id'],'parent_id':m['parent_id'],'message':{'id':m['id'],'channel_id':m['channel_id'],'parent_id':m['parent_id']}})
    return web.json_response({'deleted':True})
@routes.post('/api/messages/{id:[0-9]+}/reactions')
async def add_reaction(req):
    m=getmsg(int(req.match_info['id'])); ch=channel(m['channel_id']); archived(ch); need(req['user']['id'],ch)
    b=await parse_body(req); emoji=b.get('emoji')
    if not isinstance(emoji,str) or not emoji: fail(400,'invalid emoji')
    with tx() as c:
        exists=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m['id'],req['user']['id'],emoji)).fetchone()
        if not exists:
            c.execute('INSERT INTO reactions VALUES(?,?,?)',(m['id'],req['user']['id'],emoji))
            rr=reactions(m['id']); emit(c,ch['id'],'reaction.added',{'message_id':m['id'],'emoji':emoji,'user_id':req['user']['id'],'reactions':rr})
    return web.json_response({'reactions':reactions(m['id'])})
@routes.delete('/api/messages/{id:[0-9]+}/reactions/{emoji}')
async def remove_reaction(req):
    m=getmsg(int(req.match_info['id'])); ch=channel(m['channel_id']); archived(ch); need(req['user']['id'],ch)
    emoji=req.match_info['emoji']
    with tx() as c:
        exists=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m['id'],req['user']['id'],emoji)).fetchone()
        if exists:
            c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m['id'],req['user']['id'],emoji))
            emit(c,ch['id'],'reaction.removed',{'message_id':m['id'],'emoji':emoji,'user_id':req['user']['id'],'reactions':reactions(m['id'])})
    return web.json_response({'reactions':reactions(m['id'])})

@routes.get('/api/search')
async def search(req):
    q=req.query.get('q','').strip()
    if not q: fail(400,'invalid query')
    n=limit(req); cur=dec_cursor(req.query.get('cursor'),'search')
    wid=req.query.get('workspace_id')
    if wid is not None:
        if not wid.isdigit(): fail(400,'invalid workspace_id')
        wid=int(wid)
        if not db().execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(wid,req['user']['id'])).fetchone():
            return web.json_response({'results':[],'next_cursor':None})
    rows=[]
    sql='SELECT m.* FROM messages m JOIN channels c ON c.id=m.channel_id WHERE m.deleted=0 AND lower(m.body) LIKE lower(?) ESCAPE "\\"'
    args=['%'+q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%']
    if wid is not None: sql+=' AND c.workspace_id=?'; args.append(wid)
    sql+=' ORDER BY m.id DESC'
    for r in db().execute(sql,args):
        ch=channel(r['channel_id'])
        if access(req['user']['id'],ch) and (cur is None or r['id']<cur): rows.append(r)
        if len(rows)>n: break
    more=len(rows)>n; rows=rows[:n]
    return web.json_response({'results':[message_obj(x) for x in rows],'next_cursor':enc_cursor('search',rows[-1]['id']) if more else None})

@routes.post('/api/messages/{id:[0-9]+}/pin')
async def pin(req):
    m=getmsg(int(req.match_info['id'])); ch=channel(m['channel_id']); archived(ch); need(req['user']['id'],ch)
    r=db().execute('SELECT * FROM pins WHERE message_id=?',(m['id'],)).fetchone()
    if r: return web.json_response({'pin':{'message_id':int(r['message_id']),'pinned_by':int(r['pinned_by']),'pinned_at':r['pinned_at']}})
    with tx() as c:
        t=now(); c.execute('INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)',(m['id'],ch['id'],req['user']['id'],t))
    return web.json_response({'pin':{'message_id':m['id'],'pinned_by':req['user']['id'],'pinned_at':t}})

@routes.delete('/api/messages/{id:[0-9]+}/pin')
async def unpin(req):
    m=getmsg(int(req.match_info['id'])); ch=channel(m['channel_id']); archived(ch); need(req['user']['id'],ch)
    with tx() as c: c.execute('DELETE FROM pins WHERE message_id=?',(m['id'],))
    return web.json_response({'unpinned':True})

@routes.get('/api/channels/{id:[0-9]+}/pins')
async def list_pins(req):
    ch=channel(int(req.match_info['id'])); need(req['user']['id'],ch); n=limit(req); cur=dec_cursor(req.query.get('cursor'),'pins')
    sql='SELECT m.*,p.id AS pin_id,p.message_id AS pin_message_id,p.pinned_by AS pin_pinned_by,p.pinned_at AS pin_pinned_at FROM pins p JOIN messages m ON m.id=p.message_id WHERE p.channel_id=? AND m.deleted=0'; args=[ch['id']]
    if cur is not None: sql+=' AND p.id<?'; args.append(cur)
    sql+=' ORDER BY p.id DESC LIMIT ?'; args.append(n+1)
    rows=list(db().execute(sql,args)); more=len(rows)>n; rows=rows[:n]; out=[]
    for r in rows: out.append({'message':message_obj(r),'pinned_by':int(r['pin_pinned_by']),'pinned_at':r['pin_pinned_at'],'message_id':int(r['pin_message_id'])})
    return web.json_response({'pins':out,'next_cursor':enc_cursor('pins',rows[-1]['pin_id']) if more else None})
