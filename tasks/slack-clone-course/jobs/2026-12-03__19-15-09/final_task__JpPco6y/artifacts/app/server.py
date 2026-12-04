import argparse,asyncio,json,re,secrets,sqlite3
from aiohttp import web,WSMsgType
import db
P=argparse.ArgumentParser(); P.add_argument('--port',type=int); P.add_argument('--node-id',type=int); A=P.parse_args()
C=db.connect()
def js(r): return dict(r) if r else None
def user(r): return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def auth(req):
 t=req.headers.get('Authorization','').replace('Bearer ','') or req.query.get('token','').replace('Bearer ','')
 r=C.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone()
 if not r: raise web.HTTPUnauthorized()
 return r
async def body(req):
 try:return await req.json()
 except: raise web.HTTPBadRequest()
def ch(r): return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived']),'created_at':r['created_at'] if 'created_at' in r.keys() else ''}
def workspace_json(r): return {'id':r['id'],'slug':r['slug'],'name':r['name'],'owner_id':r['owner_id'],'join_mode':r['join_mode']}
def resolve_mentions(r):
 body=r['body']; ids=[]
 c=C.execute('select * from channels where id=?',(r['channel_id'],)).fetchone()
 if not c: return ids
 members=C.execute('select u.* from users u join channel_members cm on cm.user_id=u.id where cm.channel_id=?',(c['id'],)).fetchall()
 byname={x['username']:x['id'] for x in members}
 if c['workspace_id']:
  for x in C.execute('select u.* from users u join members m on m.user_id=u.id where m.workspace_id=?',(c['workspace_id'],)).fetchall():
   byname.setdefault(x['username'],x['id'])
 import re
 for name in re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)',body):
  if name=='channel':
   for x in members:
    if x['id']!=r['author_id'] and x['id'] not in ids: ids.append(x['id'])
  elif name=='here':
   cutoff=(__import__('datetime').datetime.now(__import__('datetime').timezone.utc)-__import__('datetime').timedelta(seconds=5)).isoformat()
   for x in members:
    live=C.execute('select 1 from presence where user_id=? and last_seen>?',(x['id'],cutoff)).fetchone()
    if live and x['id']!=r['author_id'] and x['id'] not in ids: ids.append(x['id'])
  else:
   g=C.execute('select user_ids from groups_tbl where workspace_id=? and handle=?',(c['workspace_id'],name)).fetchone()
   if g:
    for gid in json.loads(g['user_ids'] or '[]'):
     if gid!=r['author_id'] and gid not in ids and C.execute('select 1 from channel_members where channel_id=? and user_id=?',(c['id'],gid)).fetchone(): ids.append(gid)
   elif name in byname and byname[name]!=r['author_id'] and byname[name] not in ids:
    ids.append(byname[name])
 return ids
def reaction_list(mid):
 rows=C.execute('select emoji,user_id from reactions where message_id=? order by emoji,user_id',(mid,)).fetchall()
 out={}
 for r in rows: out.setdefault(r['emoji'],[]).append(r['user_id'])
 return [{'emoji':e,'count':len(ids),'user_ids':ids} for e,ids in out.items()]
def file_json(r):
 return {'id':r['id'],'uploader_id':r['uploader_id'],'filename':r['filename'],'content_type':r['content_type'],'size':r['size'],'created_at':r['created_at']}
def message_files(mid):
 return [file_json(x) for x in C.execute('select f.* from files f join attachments a on a.file_id=f.id where a.message_id=?',(mid,)).fetchall()]
def msg(r):
 a=C.execute('select * from users where id=?',(r['author_id'],)).fetchone()
 replies=C.execute('select count(*) n from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()['n']
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':replies,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':message_files(r['id']),'reactions':reaction_list(r['id']),'mentions':resolve_mentions(r)}
async def health(req): return web.json_response({'status':'ok','node_id':A.node_id})
async def register(req):
 b=await body(req); u=b.get('username',''); p=b.get('password','')
 if not re.fullmatch(r'[A-Za-z0-9_]{1,32}',u) or len(p)<8: raise web.HTTPBadRequest()
 try:C.execute('insert into users(username,password,display_name) values(?,?,?)',(u,p,b.get('display_name') or u))
 except sqlite3.IntegrityError: raise web.HTTPConflict()
 r=C.execute('select * from users where username=?',(u,)).fetchone(); t=secrets.token_urlsafe(24); C.execute('insert into tokens values(?,?)',(t,r['id'],))
 return web.json_response({'user':user(r),'token':t},status=201)
async def login(req):
 b=await body(req); r=C.execute('select * from users where username=? and password=?',(b.get('username'),b.get('password'))).fetchone()
 if not r: raise web.HTTPUnauthorized()
 t=secrets.token_urlsafe(24); C.execute('insert into tokens values(?,?)',(t,r['id']))
 return web.json_response({'user':user(r),'token':t})
async def me(req): return web.json_response({'user':user(auth(req))})
async def workspaces(req):
 u=auth(req); rows=C.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall()
 return web.json_response({'workspaces':[workspace_json(x) for x in rows]})
async def create_workspace(req):
 u=auth(req); b=await body(req); slug=b.get('slug','')
 if not re.fullmatch(r'[a-z0-9-]{2,32}',slug): raise web.HTTPBadRequest()
 try:
  C.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(slug,b.get('name',''),u['id']))
 except sqlite3.IntegrityError: raise web.HTTPConflict()
 w=C.execute('select * from workspaces where slug=?',(slug,)).fetchone(); C.execute('insert into members values(?,?,?)',(w['id'],u['id'],'owner'))
 C.execute("insert into channels(workspace_id,name,created_at) values(?,?,?)",(w['id'],'general',db.now_iso()))
 c=C.execute('select * from channels where workspace_id=?',(w['id'],)).fetchone(); C.execute('insert into channel_members values(?,?)',(c['id'],u['id']))
 return web.json_response({'workspace':workspace_json(w),'general_channel':ch(c)},status=201)
async def workspace(req):
 u=auth(req); w=C.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 rows=C.execute('select c.* from channels c where c.workspace_id=? and c.is_dm=0 and (c.is_private=0 or exists(select 1 from channel_members m where m.channel_id=c.id and m.user_id=?)) and (c.is_archived=0 or ?)',(w['id'],u['id'],1 if req.query.get('include_archived') in ('1','true') else 0)).fetchall()
 return web.json_response({'workspace':workspace_json(w),'channels':[ch(x) for x in rows],'read_state':[read_obj(u['id'],x['id']) for x in rows]})
async def channels(req):
 u=auth(req); w=C.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 b=await body(req); name=b.get('name','')
 if len(b.get('topic',''))>250: raise web.HTTPBadRequest()
 actor=role(w['id'],u['id'])
 if actor in (None,'guest'): raise web.HTTPForbidden()
 if b.get('is_private',False) and actor not in ('owner','admin'): raise web.HTTPForbidden()
 if not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*',name) or len(name)>32: raise web.HTTPBadRequest()
 if C.execute('select 1 from channels where workspace_id=? and name=?',(w['id'],name)).fetchone(): raise web.HTTPConflict()
 C.execute('insert into channels(workspace_id,name,is_private,topic,created_at) values(?,?,?,?,?)',(w['id'],name,int(b.get('is_private',False)),b.get('topic',''),db.now_iso()))
 c=C.execute('select * from channels where workspace_id=? and name=?',(w['id'],name)).fetchone(); C.execute('insert into channel_members values(?,?)',(c['id'],u['id']))
 return web.json_response({'channel':ch(c)},status=201)
async def join(req):
 u=auth(req); c=C.execute('select * from channels where id=?',(req.match_info['id'],)).fetchone()
 if not c: raise web.HTTPNotFound()
 w=C.execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
 existing=role(w['id'],u['id'])
 channel_member=C.execute('select 1 from channel_members where channel_id=? and user_id=?',(c['id'],u['id'])).fetchone()
 if c['is_private'] and not channel_member:
  raise web.HTTPForbidden()
 if not existing:
  if w['join_mode']!='open' or c['is_private']: raise web.HTTPForbidden()
  C.execute('insert or ignore into members values(?,?,?)',(w['id'],u['id'],'member'))
 elif existing=='guest' and not c['is_private']:
  raise web.HTTPForbidden()
 C.execute('insert or ignore into channel_members values(?,?)',(c['id'],u['id']))
 return web.json_response({'channel':ch(c)})

def page_args(req):
 try:
  limit=int(req.query.get('limit','50'))
 except: raise web.HTTPBadRequest()
 if limit<1 or limit>200: raise web.HTTPBadRequest()
 cur=req.query.get('cursor')
 if cur is not None and (not cur.isdigit() or int(cur)<0): raise web.HTTPBadRequest()
 return limit,int(cur or 0)
def can_read(uid,c):
 if c['is_dm']:
  return bool(C.execute('select 1 from channel_members where channel_id=? and user_id=?',(c['id'],uid)).fetchone())
 if c['is_private']:
  return bool(C.execute('select 1 from channel_members where channel_id=? and user_id=?',(c['id'],uid)).fetchone())
 return bool(C.execute('select 1 from members where workspace_id=? and user_id=?',(c['workspace_id'],uid)).fetchone())
async def getmessages(req):
 u=auth(req); c=C.execute('select * from channels where id=?',(req.match_info['id'],)).fetchone()
 if not c: raise web.HTTPNotFound()
 if not can_read(u['id'],c): raise web.HTTPForbidden()
 limit,offset=page_args(req)
 if req.query.get('cursor'):
  rows=C.execute('select * from messages where channel_id=? and parent_id is null and deleted=0 and id<? order by id desc limit ?',(c['id'],offset,limit)).fetchall()
 else:
  rows=C.execute('select * from messages where channel_id=? and parent_id is null and deleted=0 order by id desc limit ?',(c['id'],limit)).fetchall()
 more=len(rows)==limit
 return web.json_response({'messages':[msg(x) for x in rows],'next_cursor':str(rows[-1]['id']) if more and rows else None})

async def postmessage(req):
 u=auth(req); cid=int(req.match_info['id']); c=C.execute('select * from channels where id=?',(cid,)).fetchone()
 if not c: raise web.HTTPNotFound()
 if not can_read(u['id'],c): raise web.HTTPForbidden()
 b=await body(req); text=b.get('body','')
 if not isinstance(text,str) or not text.strip(): raise web.HTTPBadRequest()
 w=C.execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
 if text.startswith('//'):
  text=text[1:]
 elif text.startswith('/'):
  parts=text.split(' ',1); cmd=parts[0]; arg=parts[1] if len(parts)>1 else ''
  if cmd=='/me':
   if not arg.strip(): raise web.HTTPBadRequest()
  elif cmd=='/shrug':
   text=(arg+' ' if arg else '')+'¯\\_(ツ)_/¯'
  elif cmd=='/topic':
   if len(arg)>250: raise web.HTTPBadRequest()
   if role(c['workspace_id'],u['id']) not in ('owner','admin') and not C.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,u['id'])).fetchone(): raise web.HTTPForbidden()
   C.execute('update channels set topic=? where id=?',(arg,cid))
   return web.json_response({'message':None,'channel':ch(C.execute('select * from channels where id=?',(cid,)).fetchone())},status=201)
  elif cmd=='/invite':
   import re
   m=re.fullmatch(r'@([A-Za-z0-9_]+)',arg.strip())
   if not m: raise web.HTTPBadRequest()
   target=C.execute('select id from users where username=?',(m.group(1),)).fetchone()
   if not target: raise web.HTTPNotFound()
   if not C.execute('select 1 from members where workspace_id=? and user_id=?',(c['workspace_id'],u['id'])).fetchone(): raise web.HTTPForbidden()
   if not C.execute('select 1 from members where workspace_id=? and user_id=?',(c['workspace_id'],target['id'])).fetchone(): raise web.HTTPBadRequest()
   C.execute('insert or ignore into members values(?,?,?)',(c['workspace_id'],target['id'],'member'))
   C.execute('insert or ignore into channel_members values(?,?)',(cid,target['id']))
   return web.json_response({'message':None,'invited_user':user(C.execute('select * from users where id=?',(target['id'],)).fetchone())},status=201)
  elif cmd in ('/archive','/unarchive'):
   if role(c['workspace_id'],u['id'])!='owner': raise web.HTTPForbidden()
   val=1 if cmd=='/archive' else 0
   C.execute('update channels set is_archived=? where id=?',(val,cid))
   return web.json_response({'message':None,'channel':ch(C.execute('select * from channels where id=?',(cid,)).fetchone())},status=201)
  else:
   raise web.HTTPBadRequest()
 if c['is_archived'] and not (isinstance(text,str) and text.startswith('/unarchive')):
  return web.json_response({'error':'channel archived'},status=423)
 parent=b.get('parent_id')
 if parent is not None:
  pr=C.execute('select id from messages where id=? and channel_id=? and deleted=0',(parent,cid)).fetchone()
  if not pr: raise web.HTTPBadRequest()
 fids=b.get('file_ids') or []
 if not isinstance(fids,list): raise web.HTTPBadRequest()
 for fid in fids:
  try: fid=int(fid)
  except: raise web.HTTPBadRequest()
  fr=C.execute('select * from files where id=? and uploader_id=?',(fid,u['id'])).fetchone()
  if not fr or C.execute('select 1 from attachments where file_id=?',(fid,)).fetchone(): raise web.HTTPBadRequest()
 C.execute('insert into messages(channel_id,author_id,body,parent_id,created_at) values(?,?,?,?,?)',(cid,u['id'],text,parent,db.now_iso()))
 r=C.execute('select * from messages where id=last_insert_rowid()').fetchone()
 for fid in fids: C.execute('insert into attachments(message_id,file_id) values(?,?)',(r['id'],fid))
 kind='message.reply' if parent else 'message.created'
 n=C.execute('select coalesce(max(event_id),0)+1 n from events where channel_id=?',(cid,)).fetchone()['n']
 C.execute('insert into events(channel_id,event_id,kind,data) values(?,?,?,?)',(cid,n,kind,json.dumps({'type':kind,'event_id':n,'channel_id':cid,'message':msg(r)})))
 return web.json_response({'message':msg(r)},status=201)
async def replies(req):
 u=auth(req); parent=C.execute('select * from messages where id=?',(req.match_info['id'],)).fetchone()
 if not parent: raise web.HTTPNotFound()
 c=C.execute('select * from channels where id=?',(parent['channel_id'],)).fetchone()
 if not can_read(u['id'],c): raise web.HTTPForbidden()
 limit,offset=page_args(req)
 if req.query.get('cursor'):
  rows=C.execute('select * from messages where parent_id=? and deleted=0 and id>? order by id asc limit ?',(parent['id'],offset,limit)).fetchall()
 else:
  rows=C.execute('select * from messages where parent_id=? and deleted=0 order by id asc limit ?',(parent['id'],limit)).fetchall()
 more=len(rows)==limit
 return web.json_response({'replies':[msg(x) for x in rows],'next_cursor':str(rows[-1]['id']) if more and rows else None})

async def ws(req):
 u=auth(req)
 q=web.WebSocketResponse(); await q.prepare(req)
 C.execute('insert into presence(user_id,last_seen) values(?,?) on conflict(user_id) do update set last_seen=excluded.last_seen',(u['id'],db.now_iso()))
 subscriptions={}
 last_global=C.execute('select coalesce(max(id),0) n from global_events').fetchone()['n']
 try:
  while not q.closed:
   C.execute('update presence set last_seen=? where user_id=?',(db.now_iso(),u['id']))
   try:
    m=await asyncio.wait_for(q.receive(),timeout=.25)
    if m.type==WSMsgType.CLOSE: break
    if m.type!=WSMsgType.TEXT: continue
    x=json.loads(m.data); cid=int(x.get('channel_id')); typ=x.get('type')
    head=C.execute('select coalesce(max(event_id),0) n from events where channel_id=?',(cid,)).fetchone()['n']
    if typ=='resume':
     since=int(x.get('since_event_id',0))
     rows=C.execute('select data from events where channel_id=? and event_id>? order by event_id',(cid,since)).fetchall()
     for r in rows: await q.send_str(r['data'])
     subscriptions[cid]=head
     await q.send_json({'type':'resumed','channel_id':cid,'head_event_id':head})
    elif typ=='subscribe':
     subscriptions[cid]=head
     await q.send_json({'type':'subscribed','channel_id':cid,'head_event_id':head})
   except asyncio.TimeoutError:
    pass
   grows=C.execute('select id,data from global_events where id>? order by id',(last_global,)).fetchall()
   for gr in grows:
    await q.send_str(gr['data']); last_global=gr['id']
   for cid,last in list(subscriptions.items()):
    rows=C.execute('select event_id,data from events where channel_id=? and event_id>? order by event_id',(cid,last)).fetchall()
    for r in rows:
     await q.send_str(r['data']); subscriptions[cid]=r['event_id']
 except (ConnectionResetError,asyncio.CancelledError):
  pass
 finally:
  C.execute('delete from presence where user_id=?',(u['id'],))
  if not q.closed: await q.close()
 return q

async def members(req):
 u=auth(req); w=C.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 if not C.execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone(): raise web.HTTPForbidden()
 rows=C.execute('select m.*,u.* from members m join users u on u.id=m.user_id where m.workspace_id=?',(w['id'],)).fetchall()
 return web.json_response({'members':[{'user_id':r['user_id'],'role':r['role'],'user':user(r)} for r in rows]})
def role(wid,uid):
 r=C.execute('select role from members where workspace_id=? and user_id=?',(wid,uid)).fetchone()
 return r['role'] if r else None
async def patch_workspace(req):
 u=auth(req); w=C.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 if role(w['id'],u['id']) not in ('owner','admin'): raise web.HTTPForbidden()
 b=await body(req)
 if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'): raise web.HTTPBadRequest()
 C.execute('update workspaces set name=coalesce(?,name),join_mode=coalesce(?,join_mode) where id=?',(b.get('name'),b.get('join_mode'),w['id']))
 return web.json_response({'workspace':workspace_json(C.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
async def patch_member(req):
 u=auth(req); w=C.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone(); target=int(req.match_info['user_id'])
 if not w: raise web.HTTPNotFound()
 actor=role(w['id'],u['id']); old=role(w['id'],target); b=await body(req); nr=b.get('role')
 if old is None: raise web.HTTPNotFound()
 if nr not in ('owner','admin','member','guest') or nr=='owner': raise web.HTTPBadRequest()
 if actor not in ('owner','admin') or old=='owner' or (actor=='admin' and old=='admin'): raise web.HTTPForbidden()
 C.execute('update members set role=? where workspace_id=? and user_id=?',(nr,w['id'],target))
 return web.json_response({'member':{'user_id':target,'role':nr}})
async def transfer(req):
 u=auth(req); w=C.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone(); b=await body(req)
 if not w: raise web.HTTPNotFound()
 if role(w['id'],u['id'])!='owner': raise web.HTTPForbidden()
 target=int(b.get('new_owner_id',0))
 if role(w['id'],target)!='admin': raise web.HTTPBadRequest()
 C.execute('update members set role="admin" where workspace_id=? and user_id=?',(w['id'],u['id']))
 C.execute('update members set role="owner" where workspace_id=? and user_id=?',(w['id'],target))
 C.execute('update workspaces set owner_id=? where id=?',(target,w['id']))
 return web.json_response({'workspace':workspace_json(C.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
async def create_invite(req):
 u=auth(req); w=C.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 if role(w['id'],u['id']) not in ('owner','admin'): raise web.HTTPForbidden()
 b=await body(req); code=secrets.token_urlsafe(12); target=b.get('invited_user_id')
 if b.get('invited_username'):
  ur=C.execute('select id from users where username=?',(b['invited_username'],)).fetchone()
  if ur: target=ur['id']
 exp=None
 if b.get('expires_in_seconds'): exp=str(__import__('datetime').datetime.now(__import__('datetime').timezone.utc)+__import__('datetime').timedelta(seconds=int(b['expires_in_seconds'])))
 uses=1 if target else int(b.get('max_uses',1))
 C.execute('insert into invitations(code,workspace_id,invited_user_id,expires_at,max_uses) values(?,?,?,?,?)',(code,w['id'],target,exp,uses))
 return web.json_response({'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':target,'max_uses':uses,'uses':0,'expires_at':exp}},status=201)
async def list_invites(req):
 u=auth(req); w=C.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 if role(w['id'],u['id']) not in ('owner','admin'): raise web.HTTPForbidden()
 rows=C.execute('select * from invitations where workspace_id=? and uses<max_uses',(w['id'],)).fetchall()
 return web.json_response({'invitations':[dict(x) for x in rows]})
async def accept_invite(req):
 u=auth(req); code=req.match_info['code']; x=C.execute('select * from invitations where code=?',(code,)).fetchone()
 if not x or x['uses']>=x['max_uses']: raise web.HTTPNotFound()
 if x['invited_user_id'] and x['invited_user_id']!=u['id']: raise web.HTTPForbidden()
 if x['expires_at']:
  try:
   if __import__('datetime').datetime.fromisoformat(x['expires_at']) <= __import__('datetime').datetime.now(__import__('datetime').timezone.utc): raise web.HTTPNotFound()
  except ValueError: pass
 C.execute('insert or ignore into members values(?,?,?)',(x['workspace_id'],u['id'],'member')); C.execute('update invitations set uses=uses+1 where code=?',(code,))
 return web.json_response({'workspace':workspace_json(C.execute('select * from workspaces where id=?',(x['workspace_id'],)).fetchone())})
async def delete_invite(req):
 u=auth(req); w=C.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w or role(w['id'],u['id']) not in ('owner','admin'): raise web.HTTPForbidden()
 C.execute('delete from invitations where code=?',(req.match_info['code'],)); return web.json_response({'deleted':True})

async def patch_channel(req):
 u=auth(req); c=C.execute('select * from channels where id=?',(req.match_info['id'],)).fetchone()
 if not c: raise web.HTTPNotFound()
 w=C.execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
 if role(w['id'],u['id'])!='owner' and not C.execute('select 1 from channel_members where channel_id=? and user_id=?',(c['id'],u['id'])).fetchone(): raise web.HTTPForbidden()
 b=await body(req)
 if len(b.get('topic',''))>250: raise web.HTTPBadRequest()
 C.execute('update channels set topic=? where id=?',(b.get('topic',c['topic']),c['id']))
 return web.json_response({'channel':ch(C.execute('select * from channels where id=?',(c['id'],)).fetchone())})
async def leave_channel(req):
 u=auth(req); c=C.execute('select * from channels where id=?',(req.match_info['id'],)).fetchone()
 if not c: raise web.HTTPNotFound()
 C.execute('delete from channel_members where channel_id=? and user_id=?',(c['id'],u['id']))
 return web.json_response({'channel':ch(c)})
async def channel_members(req):
 u=auth(req); c=C.execute('select * from channels where id=?',(req.match_info['id'],)).fetchone()
 if not c: raise web.HTTPNotFound()
 if not C.execute('select 1 from channel_members where channel_id=? and user_id=?',(c['id'],u['id'])).fetchone(): raise web.HTTPForbidden()
 rows=C.execute('select u.* from users u join channel_members m on m.user_id=u.id where m.channel_id=?',(c['id'],)).fetchall()
 return web.json_response({'members':[user(x) for x in rows]})
async def archive_channel(req):
 u=auth(req); c=C.execute('select * from channels where id=?',(req.match_info['id'],)).fetchone()
 if not c: raise web.HTTPNotFound()
 if role(c['workspace_id'],u['id'])!='owner': raise web.HTTPForbidden()
 C.execute('update channels set is_archived=1 where id=?',(c['id'],))
 return web.json_response({'channel':ch(C.execute('select * from channels where id=?',(c['id'],)).fetchone())})
async def unarchive_channel(req):
 u=auth(req); c=C.execute('select * from channels where id=?',(req.match_info['id'],)).fetchone()
 if not c: raise web.HTTPNotFound()
 if role(c['workspace_id'],u['id'])!='owner': raise web.HTTPForbidden()
 C.execute('update channels set is_archived=0 where id=?',(c['id'],))
 return web.json_response({'channel':ch(C.execute('select * from channels where id=?',(c['id'],)).fetchone())})

async def pin_message(req):
 u=auth(req); m=C.execute('select * from messages where id=? and deleted=0',(req.match_info['id'],)).fetchone()
 if not m: raise web.HTTPNotFound()
 c=C.execute('select * from channels where id=?',(m['channel_id'],)).fetchone()
 if not can_read(u['id'],c): raise web.HTTPForbidden()
 C.execute('insert or ignore into pins(message_id,pinned_by,pinned_at) values(?,?,?)',(m['id'],u['id'],db.now_iso()))
 x=C.execute('select * from pins where message_id=?',(m['id'],)).fetchone()
 return web.json_response({'pin':{'message_id':x['message_id'],'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']}})
async def unpin_message(req):
 u=auth(req); m=C.execute('select * from messages where id=?',(req.match_info['id'],)).fetchone()
 if not m: raise web.HTTPNotFound()
 c=C.execute('select * from channels where id=?',(m['channel_id'],)).fetchone()
 if not can_read(u['id'],c): raise web.HTTPForbidden()
 C.execute('delete from pins where message_id=?',(m['id'],)); return web.json_response({'unpinned':True})
async def list_pins(req):
 u=auth(req); c=C.execute('select * from channels where id=?',(req.match_info['id'],)).fetchone()
 if not c: raise web.HTTPNotFound()
 if not can_read(u['id'],c): raise web.HTTPForbidden()
 limit,cur=page_args(req)
 if req.query.get('cursor'):
  rows=C.execute('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? and p.message_id<? order by p.message_id desc limit ?',(c['id'],cur,limit)).fetchall()
 else:
  rows=C.execute('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.message_id desc limit ?',(c['id'],limit)).fetchall()
 pins=[]
 for r in rows:
  pins.append({'message':msg(r),'pinned_by':r['pinned_by'],'pinned_at':r['pinned_at']})
 return web.json_response({'pins':pins,'next_cursor':str(rows[-1]['message_id']) if len(rows)==limit and rows else None})
async def search(req):
 u=auth(req); q=req.query.get('q','')
 if not q: raise web.HTTPBadRequest()
 limit,cur=page_args(req); wid=req.query.get('workspace_id')
 sql='select m.* from messages m join channels c on c.id=m.channel_id where m.deleted=0 and m.body like ? and (c.is_private=0 and exists(select 1 from members wm where wm.workspace_id=c.workspace_id and wm.user_id=?) or exists(select 1 from channel_members cm where cm.channel_id=c.id and cm.user_id=?))'
 args=['%'+q+'%',u['id'],u['id']]
 if wid:
  try: int(wid)
  except: raise web.HTTPBadRequest()
  sql+=' and c.workspace_id=?'; args.append(int(wid))
 if req.query.get('cursor'): sql+=' and m.id<?'; args.append(cur)
 sql+=' order by m.id desc limit ?'; args.append(limit)
 rows=C.execute(sql,tuple(args)).fetchall()
 return web.json_response({'results':[msg(x) for x in rows],'next_cursor':str(rows[-1]['id']) if len(rows)==limit and rows else None})

def read_obj(uid,cid):
 row=C.execute('select last_read_event_id from reads where user_id=? and channel_id=?',(uid,cid)).fetchone()
 last=row['last_read_event_id'] if row else 0
 sql="select e.event_id,m.* from events e join messages m on m.id=json_extract(e.data, '$.message.id') where e.channel_id=? and e.event_id>? order by e.event_id"
 evs=C.execute(sql,(cid,last)).fetchall()
 unread=sum(1 for x in evs if x['author_id']!=uid)
 mention=sum(1 for x in evs if x['author_id']!=uid and uid in resolve_mentions(x))
 return {'channel_id':cid,'last_read_event_id':last,'unread_count':unread,'mention_count':mention}

async def get_read(req):
 u=auth(req); c=C.execute('select * from channels where id=?',(req.match_info['id'],)).fetchone()
 if not c: raise web.HTTPNotFound()
 if not can_read(u['id'],c): raise web.HTTPForbidden()
 return web.json_response({'read_state':read_obj(u['id'],c['id'])})
async def post_read(req):
 u=auth(req); c=C.execute('select * from channels where id=?',(req.match_info['id'],)).fetchone()
 if not c: raise web.HTTPNotFound()
 if not can_read(u['id'],c): raise web.HTTPForbidden()
 b=await body(req); n=int(b.get('last_read_event_id',0))
 old=C.execute('select last_read_event_id from reads where user_id=? and channel_id=?',(u['id'],c['id'])).fetchone()
 n=max(n,old['last_read_event_id'] if old else 0)
 C.execute('insert into reads(user_id,channel_id,last_read_event_id) values(?,?,?) on conflict(user_id,channel_id) do update set last_read_event_id=excluded.last_read_event_id',(u['id'],c['id'],n))
 return web.json_response({'read_state':read_obj(u['id'],c['id'])})

async def add_reaction(req):
 u=auth(req); m=C.execute('select * from messages where id=? and deleted=0',(req.match_info['id'],)).fetchone()
 if not m: raise web.HTTPNotFound()
 c=C.execute('select * from channels where id=?',(m['channel_id'],)).fetchone()
 if not can_read(u['id'],c): raise web.HTTPForbidden()
 if c['is_archived']: return web.json_response({'error':'channel archived'},status=423)
 b=await body(req); emoji=b.get('emoji','')
 if not isinstance(emoji,str) or not emoji.strip() or len(emoji)>32: raise web.HTTPBadRequest()
 exists=C.execute('select 1 from reactions where message_id=? and user_id=? and emoji=?',(m['id'],u['id'],emoji)).fetchone()
 if not exists:
  C.execute('insert into reactions values(?,?,?)',(m['id'],u['id'],emoji))
  n=C.execute('select coalesce(max(event_id),0)+1 n from events where channel_id=?',(m['channel_id'],)).fetchone()['n']
  data={'type':'reaction.added','event_id':n,'channel_id':m['channel_id'],'message_id':m['id'],'emoji':emoji,'user_id':u['id'],'reactions':reaction_list(m['id'])}
  C.execute('insert into events(channel_id,event_id,kind,data) values(?,?,?,?)',(m['channel_id'],n,'reaction.added',json.dumps(data)))
 return web.json_response({'reactions':reaction_list(m['id'])})
async def remove_reaction(req):
 u=auth(req); m=C.execute('select * from messages where id=? and deleted=0',(req.match_info['id'],)).fetchone()
 if not m: raise web.HTTPNotFound()
 c=C.execute('select * from channels where id=?',(m['channel_id'],)).fetchone()
 if not can_read(u['id'],c): raise web.HTTPForbidden()
 if c['is_archived']: return web.json_response({'error':'channel archived'},status=423)
 emoji=req.match_info['emoji']
 exists=C.execute('select 1 from reactions where message_id=? and user_id=? and emoji=?',(m['id'],u['id'],emoji)).fetchone()
 if exists:
  C.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(m['id'],u['id'],emoji))
  n=C.execute('select coalesce(max(event_id),0)+1 n from events where channel_id=?',(m['channel_id'],)).fetchone()['n']
  data={'type':'reaction.removed','event_id':n,'channel_id':m['channel_id'],'message_id':m['id'],'emoji':emoji,'user_id':u['id'],'reactions':reaction_list(m['id'])}
  C.execute('insert into events(channel_id,event_id,kind,data) values(?,?,?,?)',(m['channel_id'],n,'reaction.removed',json.dumps(data)))
 return web.json_response({'reactions':reaction_list(m['id'])})

async def create_dm(req):
 u=auth(req); b=await body(req)
 if 'user_id' not in b:
  raise web.HTTPBadRequest()
 try: other=int(b['user_id'])
 except: raise web.HTTPBadRequest()
 if not C.execute('select id from users where id=?',(other,)).fetchone(): raise web.HTTPNotFound()
 if other==u['id']: raise web.HTTPBadRequest()
 a,bid=sorted((u['id'],other))
 row=C.execute('select c.id from channels c join channel_members x on x.channel_id=c.id and x.user_id=? join channel_members y on y.channel_id=c.id and y.user_id=? where c.is_dm=1',(a,bid)).fetchone()
 if row: return web.json_response({'channel_id':row['id']})
 C.execute("insert into channels(workspace_id,name,is_dm,is_private,created_at) values(NULL,?,?,1,?)",(f'dm-{a}-{bid}',1,db.now_iso()))
 cid=C.execute('select last_insert_rowid() id').fetchone()['id']
 C.execute('insert into channel_members values(?,?)',(cid,a)); C.execute('insert into channel_members values(?,?)',(cid,bid))
 return web.json_response({'channel_id':cid})

async def upload_file(req):
 u=auth(req)
 try: reader=await req.multipart()
 except: raise web.HTTPBadRequest()
 part=None
 while True:
  x=await reader.next()
  if x is None: break
  if x.name=='file': part=x; break
 if part is None: raise web.HTTPBadRequest()
 data=bytearray()
 while True:
  chunk=await part.read_chunk()
  if not chunk: break
  data.extend(chunk)
  if len(data)>10*1024*1024: return web.json_response({'error':'file too large'},status=413)
 fid=None; fn=part.filename or 'file'; ct=part.headers.get('Content-Type','application/octet-stream')
 path=f'/app/data/files/{secrets.token_urlsafe(18)}'
 with open(path,'wb') as f: f.write(data)
 C.execute('insert into files(uploader_id,filename,content_type,size,created_at,path) values(?,?,?,?,?,?)',(u['id'],fn,ct,len(data),db.now_iso(),path))
 r=C.execute('select * from files where id=last_insert_rowid()').fetchone()
 return web.json_response({'file':file_json(r)},status=201)
async def get_file(req):
 auth(req); r=C.execute('select * from files where id=?',(req.match_info['id'],)).fetchone()
 if not r: raise web.HTTPNotFound()
 return web.json_response({'file':file_json(r)})
async def download_file(req):
 auth(req); r=C.execute('select * from files where id=?',(req.match_info['id'],)).fetchone()
 if not r: raise web.HTTPNotFound()
 return web.FileResponse(r['path'],headers={'Content-Type':r['content_type'],'Content-Disposition':f'attachment; filename="{r["filename"]}"'})

def group_obj(r):
 return {'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':json.loads(r['user_ids'] or '[]')}
async def groups_list(req):
 u=auth(req); w=C.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 if not role(w['id'],u['id']): raise web.HTTPForbidden()
 return web.json_response({'groups':[group_obj(x) for x in C.execute('select * from groups_tbl where workspace_id=?',(w['id'],)).fetchall()]})
async def groups_create(req):
 u=auth(req); w=C.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 if not role(w['id'],u['id']): raise web.HTTPForbidden()
 b=await body(req); h=b.get('handle'); name=b.get('name'); ids=b.get('user_ids',[])
 if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,31}',h) or h in ('here','channel') or not isinstance(name,str) or not name or not isinstance(ids,list): raise web.HTTPBadRequest()
 if C.execute('select 1 from groups_tbl where workspace_id=? and handle=?',(w['id'],h)).fetchone(): raise web.HTTPConflict()
 ids=list(dict.fromkeys(ids))
 for gid in ids:
  if not isinstance(gid,int) or not role(w['id'],gid): raise web.HTTPBadRequest()
 C.execute('insert into groups_tbl(workspace_id,handle,name,creator_id,user_ids) values(?,?,?,?,?)',(w['id'],h,name,u['id'],json.dumps(ids)))
 return web.json_response({'group':group_obj(C.execute('select * from groups_tbl where id=last_insert_rowid()').fetchone())},status=201)
async def groups_patch(req):
 u=auth(req); w=C.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 g=C.execute('select * from groups_tbl where workspace_id=? and handle=?',(w['id'],req.match_info['handle'])).fetchone()
 if not g: raise web.HTTPNotFound()
 if g['creator_id']!=u['id'] and role(w['id'],u['id'])!='owner': raise web.HTTPForbidden()
 b=await body(req); ids=b.get('user_ids')
 if ids is not None:
  if not isinstance(ids,list) or any(not isinstance(x,int) or not role(w['id'],x) for x in ids): raise web.HTTPBadRequest()
  ids=list(dict.fromkeys(ids))
 C.execute('update groups_tbl set name=coalesce(?,name),user_ids=coalesce(?,user_ids) where id=?',(b.get('name'),json.dumps(ids) if ids is not None else None,g['id']))
 return web.json_response({'group':group_obj(C.execute('select * from groups_tbl where id=?',(g['id'],)).fetchone())})
async def groups_delete(req):
 u=auth(req); w=C.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 g=C.execute('select * from groups_tbl where workspace_id=? and handle=?',(w['id'],req.match_info['handle'])).fetchone()
 if g and g['creator_id']!=u['id'] and role(w['id'],u['id'])!='owner': raise web.HTTPForbidden()
 if g: C.execute('delete from groups_tbl where id=?',(g['id'],))
 return web.json_response({'deleted':True})
async def get_user(req):
 auth(req)
 try: uid=int(req.match_info['id'])
 except: raise web.HTTPNotFound()
 r=C.execute('select * from users where id=?',(uid,)).fetchone()
 if not r: raise web.HTTPNotFound()
 return web.json_response({'user':user(r)})
async def patch_me(req):
 u=auth(req); b=await body(req)
 allowed={'display_name':80,'status_text':100,'status_emoji':64,'avatar_url':1024,'timezone':128}
 for k,n in allowed.items():
  if k in b and (not isinstance(b[k],str) or not b[k] or len(b[k])>=n if k=='display_name' else (k in b and (not isinstance(b[k],str) or len(b[k])>n))): raise web.HTTPBadRequest()
 if 'timezone' in b:
  try:
   from zoneinfo import ZoneInfo
   ZoneInfo(b['timezone'])
  except: raise web.HTTPBadRequest()
 vals={k:b[k] for k in allowed if k in b}
 if vals:
  C.execute('update users set '+','.join(k+'=?' for k in vals)+' where id=?',tuple(vals.values())+(u['id'],))
 updated=user(C.execute('select * from users where id=?',(u['id'],)).fetchone())
 C.execute('insert into global_events(data) values(?)',(json.dumps({'type':'user.updated','user':updated}),))
 return web.json_response({'user':updated})

async def edit_message(req):
 u=auth(req); m=C.execute('select * from messages where id=?',(req.match_info['id'],)).fetchone()
 if not m: raise web.HTTPNotFound()
 if m['author_id']!=u['id']: raise web.HTTPForbidden()
 if m['deleted']: return web.json_response({'error':'message deleted'},status=409)
 c=C.execute('select * from channels where id=?',(m['channel_id'],)).fetchone()
 if c['is_archived']: return web.json_response({'error':'channel archived'},status=423)
 b=await body(req); text=b.get('body')
 if not isinstance(text,str) or not text.strip(): raise web.HTTPBadRequest()
 edited=db.now_iso()
 C.execute('update messages set body=?,edited_at=? where id=?',(text,edited,m['id']))
 r=C.execute('select * from messages where id=?',(m['id'],)).fetchone()
 n=C.execute('select coalesce(max(event_id),0)+1 n from events where channel_id=?',(m['channel_id'],)).fetchone()['n']
 data={'type':'message.updated','event_id':n,'channel_id':m['channel_id'],'message':msg(r)}
 C.execute('insert into events(channel_id,event_id,kind,data) values(?,?,?,?)',(m['channel_id'],n,'message.updated',json.dumps(data)))
 return web.json_response({'message':msg(r)})
async def delete_message(req):
 u=auth(req); m=C.execute('select * from messages where id=?',(req.match_info['id'],)).fetchone()
 if not m: raise web.HTTPNotFound()
 if m['deleted']: return web.json_response({'deleted':True})
 c=C.execute('select * from channels where id=?',(m['channel_id'],)).fetchone()
 if m['author_id']!=u['id'] and role(c['workspace_id'],u['id'])!='owner': raise web.HTTPForbidden()
 if c['is_archived']: return web.json_response({'error':'channel archived'},status=423)
 C.execute('update messages set deleted=1 where id=?',(m['id'],))
 n=C.execute('select coalesce(max(event_id),0)+1 n from events where channel_id=?',(m['channel_id'],)).fetchone()['n']
 data={'type':'message.deleted','event_id':n,'channel_id':m['channel_id'],'message_id':m['id']}
 C.execute('insert into events(channel_id,event_id,kind,data) values(?,?,?,?)',(m['channel_id'],n,'message.deleted',json.dumps(data)))
 return web.json_response({'deleted':True})

async def add_channel_member(req):
 u=auth(req); c=C.execute('select * from channels where id=?',(req.match_info['id'],)).fetchone()
 if not c: raise web.HTTPNotFound()
 if not C.execute('select 1 from channel_members where channel_id=? and user_id=?',(c['id'],u['id'])).fetchone(): raise web.HTTPForbidden()
 b=await body(req); target=None
 if 'user_id' in b:
  try: target=int(b['user_id'])
  except: raise web.HTTPBadRequest()
 elif b.get('username'):
  x=C.execute('select id from users where username=?',(b['username'],)).fetchone()
  if x: target=x['id']
 if not target or not C.execute('select 1 from users where id=?',(target,)).fetchone(): raise web.HTTPBadRequest()
 w=C.execute('select workspace_id from channels where id=?',(c['id'],)).fetchone()
 if not C.execute('select 1 from members where workspace_id=? and user_id=?',(w['workspace_id'],target)).fetchone(): raise web.HTTPBadRequest()
 C.execute('insert or ignore into channel_members values(?,?)',(c['id'],target))
 return web.json_response({'channel':ch(c)})

app=web.Application(client_max_size=20*1024*1024)
app.router.add_get('/',lambda r:web.FileResponse('/app/static/index.html'))
app.router.add_get('/app.js',lambda r:web.FileResponse('/app/static/app.js'))
app.router.add_get('/style.css',lambda r:web.FileResponse('/app/static/style.css'))
app.router.add_get('/static/app.js',lambda r:web.FileResponse('/app/static/app.js'))
app.router.add_get('/static/style.css',lambda r:web.FileResponse('/app/static/style.css'))
app.router.add_get('/api/users/{id}',get_user); app.router.add_patch('/api/users/me',patch_me)
app.router.add_get('/api/workspaces/{slug}/groups',groups_list); app.router.add_post('/api/workspaces/{slug}/groups',groups_create); app.router.add_patch('/api/workspaces/{slug}/groups/{handle}',groups_patch); app.router.add_delete('/api/workspaces/{slug}/groups/{handle}',groups_delete)
app.router.add_post('/api/files',upload_file); app.router.add_get('/api/files/{id}',get_file); app.router.add_get('/api/files/{id}/download',download_file)
app.router.add_post('/api/dms',create_dm); app.router.add_get('/api/health',health); app.router.add_post('/api/auth/register',register); app.router.add_post('/api/auth/login',login); app.router.add_get('/api/auth/me',me)
app.router.add_get('/api/workspaces/{slug}/members',members)
app.router.add_patch('/api/workspaces/{slug}',patch_workspace)
app.router.add_patch('/api/workspaces/{slug}/members/{user_id}',patch_member)
app.router.add_post('/api/workspaces/{slug}/transfer_ownership',transfer)
app.router.add_post('/api/workspaces/{slug}/invitations',create_invite)
app.router.add_get('/api/workspaces/{slug}/invitations',list_invites)
app.router.add_delete('/api/workspaces/{slug}/invitations/{code}',delete_invite)
app.router.add_post('/api/invitations/{code}/accept',accept_invite)
app.router.add_get('/api/workspaces',workspaces); app.router.add_post('/api/workspaces',create_workspace); app.router.add_get('/api/workspaces/{slug}',workspace); app.router.add_post('/api/workspaces/{slug}/channels',channels)
app.router.add_patch('/api/channels/{id}',patch_channel)
app.router.add_post('/api/channels/{id}/leave',leave_channel)
app.router.add_get('/api/channels/{id}/members',channel_members)
app.router.add_post('/api/channels/{id}/archive',archive_channel)
app.router.add_post('/api/channels/{id}/unarchive',unarchive_channel)
app.router.add_post('/api/messages/{id}/reactions',add_reaction)
app.router.add_delete('/api/messages/{id}/reactions/{emoji}',remove_reaction)
app.router.add_post('/api/messages/{id}/pin',pin_message)
app.router.add_delete('/api/messages/{id}/pin',unpin_message)
app.router.add_get('/api/channels/{id}/pins',list_pins)
app.router.add_get('/api/search',search)
app.router.add_get('/api/channels/{id}/read',get_read); app.router.add_post('/api/channels/{id}/read',post_read)
app.router.add_post('/api/channels/{id}/members',add_channel_member)
app.router.add_post('/api/channels/{id}/join',join); app.router.add_get('/api/channels/{id}/messages',getmessages); app.router.add_post('/api/channels/{id}/messages',postmessage); app.router.add_get('/api/messages/{id}/replies',replies); app.router.add_patch('/api/messages/{id}',edit_message); app.router.add_delete('/api/messages/{id}',delete_message); app.router.add_get('/api/ws',ws)
web.run_app(app,host='0.0.0.0',port=A.port)
