import argparse,secrets,re,json
from aiohttp import web
from db import conn,now_iso
from common import *
async def health(r): return web.json_response({'status':'ok','node_id':r.app['node']})
async def register(r):
 d=await read_json(r); u=d.get('username',''); p=d.get('password','')
 if not re.fullmatch(r'[A-Za-z0-9_]+',u) or len(p)<8: raise HTTPError(400,'invalid registration')
 if conn.execute('SELECT 1 FROM users WHERE username=?',(u,)).fetchone(): raise HTTPError(409,'duplicate')
 cur=conn.execute('INSERT INTO users(username,password,display_name,created_at) VALUES(?,?,?,?)',(u,p,d.get('display_name') or u,now_iso()))
 uid=cur.lastrowid; tok=secrets.token_urlsafe(24); conn.execute('INSERT INTO tokens VALUES(?,?)',(tok,uid))
 x=conn.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
 return web.json_response({'user':user_to_json(x),'token':tok},status=201)
async def login(r):
 d=await read_json(r); x=conn.execute('SELECT * FROM users WHERE username=? AND password=?',(d.get('username'),d.get('password'))).fetchone()
 if not x: raise HTTPError(401,'invalid credentials')
 t=secrets.token_urlsafe(24);conn.execute('INSERT INTO tokens VALUES(?,?)',(t,x['id'],))
 return web.json_response({'user':user_to_json(x),'token':t})
async def me(r): return web.json_response({'user':user_to_json(require_user(r))})
async def workspaces(r):
 u=require_user(r); rows=conn.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall()
 return web.json_response({'workspaces':[dict(x) for x in rows]})
async def create_ws(r):
 u=require_user(r);d=await read_json(r); slug=d.get('slug','')
 if not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not d.get('name'):raise HTTPError(400,'invalid workspace')
 if conn.execute('SELECT 1 FROM workspaces WHERE slug=?',(slug,)).fetchone():raise HTTPError(409,'duplicate')
 w=conn.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(slug,d['name'],u['id'])).lastrowid
 conn.execute('INSERT INTO members VALUES(?,?,?)',(w,u['id'],'owner'))
 c=conn.execute('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(w,'general')).lastrowid
 conn.execute('INSERT INTO channel_members VALUES(?,?)',(c,u['id']))
 conn.execute('INSERT OR REPLACE INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,0)',(u['id'],c))
 return web.json_response({'workspace':dict(conn.execute('SELECT * FROM workspaces WHERE id=?',(w,)).fetchone()),'general_channel':dict(conn.execute('SELECT * FROM channels WHERE id=?',(c,)).fetchone())},status=201)
async def ws_detail(r):
 u=require_user(r);w=conn.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
 if not w:raise HTTPError(404,'not found')
 mem=conn.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
 if not mem: raise HTTPError(403,'forbidden')
 include=r.query.get('include_archived') in ('1','true')
 cs=conn.execute('SELECT c.* FROM channels c WHERE c.workspace_id=? AND c.is_dm=0 AND (? OR c.is_archived=0) AND (c.is_private=0 OR EXISTS (SELECT 1 FROM channel_members cm WHERE cm.channel_id=c.id AND cm.user_id=?))',(w['id'],int(include),u['id'])).fetchall()
 def cj(x):
  z=dict(x); z['is_private']=bool(z['is_private']); z['is_dm']=bool(z['is_dm']); z['is_archived']=bool(z['is_archived']); return z
 return web.json_response({'workspace':dict(w),'channels':[cj(x) for x in cs],'read_state':[read_obj(x['id'],u['id']) for x in cs]})
def channel_json(x):
 z=dict(x)
 for k in ('is_private','is_dm','is_archived'):
  if k in z: z[k]=bool(z[k])
 return z
async def create_channel(r):
 u=require_user(r);d=await read_json(r);w=conn.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
 if not w:raise HTTPError(404,'not found')
 role=conn.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
 if not role or role['role']=='guest': raise HTTPError(403,'forbidden')
 if d.get('is_private') and role['role'] not in ('owner','admin'): raise HTTPError(403,'forbidden')
 if not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*',d.get('name','')) or len(d.get('name',''))>32:raise HTTPError(400,'invalid name')
 if len(d.get('topic',''))>250:raise HTTPError(400,'bad topic')
 if conn.execute('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],d['name'])).fetchone():raise HTTPError(409,'duplicate')
 c=conn.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],d['name'],int(bool(d.get('is_private'))),d.get('topic',''))).lastrowid
 conn.execute('INSERT INTO channel_members VALUES(?,?)',(c,u['id']))
 conn.execute('INSERT OR REPLACE INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,0)',(u['id'],c))
 return web.json_response({'channel':channel_json(conn.execute('SELECT * FROM channels WHERE id=?',(c,)).fetchone())},status=201)
async def join(r):
 u=require_user(r);c=conn.execute('SELECT * FROM channels WHERE id=?',(r.match_info['id'],)).fetchone()
 if not c:raise HTTPError(404,'not found')
 if c['is_private'] and not conn.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(c['id'],u['id'])).fetchone(): raise HTTPError(403,'forbidden')
 role=conn.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(c['workspace_id'],u['id'])).fetchone()
 workspace=conn.execute('SELECT join_mode FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone()
 if not role and workspace and workspace['join_mode']=='invite_only': raise HTTPError(403,'forbidden')
 if role and role['role']=='guest': raise HTTPError(403,'forbidden')
 was=conn.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(c['id'],u['id'])).fetchone()
 conn.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(c['id'],u['id']))
 conn.execute('INSERT OR REPLACE INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?)',(u['id'],c['id'],c['last_event_id']))
 conn.execute('INSERT OR IGNORE INTO members(workspace_id,user_id) VALUES(?,?)',(c['workspace_id'],u['id']))
 if not was: emit_event(c['id'],'member.joined',{'user_id':u['id']})
 return web.json_response({'channel':channel_json(conn.execute('SELECT * FROM channels WHERE id=?',(c['id'],)).fetchone())})
app=web.Application(middlewares=[error_middleware],client_max_size=20*1024*1024)
app.router.add_get('/',lambda r:web.FileResponse('/app/static/index.html'))
app.router.add_get('/static/{name}',lambda r:web.FileResponse('/app/static/'+r.match_info['name']))
app['node']=0
app.router.add_get('/api/health',health);app.router.add_post('/api/auth/register',register);app.router.add_post('/api/auth/login',login);app.router.add_get('/api/auth/me',me)
app.router.add_get('/api/workspaces',workspaces);app.router.add_post('/api/workspaces',create_ws);app.router.add_get('/api/workspaces/{slug}',ws_detail);app.router.add_post('/api/workspaces/{slug}/channels',create_channel);app.router.add_post('/api/channels/{id}/join',join)


def file_json(x):
 return {k:x[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}
def message_files(mid):
 return [file_json(x) for x in conn.execute('SELECT * FROM files WHERE attached_message_id=? ORDER BY id',(mid,)).fetchall()]
def resolve_mentions(body,cid,author_id):
 ids=[]
 c=conn.execute('SELECT workspace_id FROM channels WHERE id=?',(cid,)).fetchone()
 if not c:return ids
 members={x['user_id'] for x in conn.execute('SELECT user_id FROM channel_members WHERE channel_id=?',(cid,)).fetchall()}
 for name in re.findall(r'(?<![A-Za-z0-9_@.])@([A-Za-z0-9_](?:[A-Za-z0-9_-]*[A-Za-z0-9_])?)(?![A-Za-z0-9_@-])',body):
  low=name.lower(); found=[]
  if low=='channel': found=list(members)
  elif low=='here': found=[x['user_id'] for x in conn.execute('SELECT p.user_id FROM ws_presence p JOIN channel_members cm ON cm.channel_id=p.channel_id AND cm.user_id=p.user_id WHERE p.channel_id=?',(cid,)).fetchall()]
  else:
   urow=conn.execute('SELECT id FROM users WHERE lower(username)=lower(?)',(name,)).fetchone()
   if urow and urow['id'] in members: found=[urow['id']]
   else:
    g=conn.execute('SELECT member_user_ids FROM groups_ WHERE workspace_id=? AND lower(handle)=lower(?)',(c['workspace_id'],name)).fetchone()
    if g:
     found=[i for i in json.loads(g['member_user_ids'] or '[]') if i in members]
  for i in found:
   if i!=author_id and i not in ids: ids.append(i)
 return ids

def read_obj(cid,uid):
 c=conn.execute('SELECT last_event_id FROM channels WHERE id=?',(cid,)).fetchone()
 row=conn.execute('SELECT last_read_event_id FROM read_state WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone()
 last=row['last_read_event_id'] if row else 0
 evs=conn.execute('SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>?',(cid,last)).fetchall()
 unread=mentions=0
 for e in evs:
  try:
   d=json.loads(e['payload'])
   if d.get('type') not in ('message.created','message.reply'): continue
   m=d.get('message',{})
   if m.get('author_id')!=uid: unread+=1
   if uid in m.get('mentions',[]): mentions+=1
  except: pass
 return {'channel_id':cid,'last_read_event_id':last,'unread_count':unread,'mention_count':mentions}

async def post_message(r):
 u=require_user(r); cid=int(r.match_info['id']); c=conn.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
 if not c: raise HTTPError(404,'not found')
 if not conn.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone(): raise HTTPError(403,'forbidden')
 d=await read_json(r); body=d.get('body','')
 if not isinstance(body,str) or not body.strip(): raise HTTPError(400,'empty body')
 if body.startswith('//'):
  body=body[1:]
 elif body.startswith('/'):
  parts=body.split(' ',1); cmd=parts[0]; arg=parts[1] if len(parts)>1 else ''
  if cmd=='/me':
   if not arg.strip(): raise HTTPError(400,'/me needs text')
  elif cmd=='/shrug':
   body=(arg+' ' if arg else '')+'¯\\_(ツ)_/¯'
  elif cmd=='/topic':
   if len(arg)>250: raise HTTPError(400,'topic too long')
   conn.execute('UPDATE channels SET topic=? WHERE id=?',(arg,cid))
   return web.json_response({'message':None,'channel':channel_json(conn.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},status=201)
  elif cmd=='/invite':
   if not arg.startswith('@'): raise HTTPError(400,'bad invite')
   target=conn.execute('SELECT id FROM users WHERE username=?',(arg[1:],)).fetchone()
   if not target: raise HTTPError(404,'user not found')
   if not conn.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(c['workspace_id'],target['id'])).fetchone(): raise HTTPError(400,'user not in workspace')
   w=conn.execute('SELECT owner_id FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone()
   if w['owner_id']!=u['id']: raise HTTPError(403,'forbidden')
   conn.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(cid,target['id']))
   cc=conn.execute('SELECT last_event_id FROM channels WHERE id=?',(cid,)).fetchone()
   conn.execute('INSERT OR REPLACE INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?)',(target['id'],cid,cc['last_event_id']))
   conn.execute('INSERT OR IGNORE INTO members(workspace_id,user_id,role) VALUES(?,?,?)',(c['workspace_id'],target['id'],'member'))
   return web.json_response({'message':None,'invited_user':user_to_json(conn.execute('SELECT * FROM users WHERE id=?',(target['id'],)).fetchone())},status=201)
  elif cmd in ('/archive','/unarchive'):
   w=conn.execute('SELECT owner_id FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone()
   if w['owner_id']!=u['id']: raise HTTPError(403,'forbidden')
   val=1 if cmd=='/archive' else 0
   conn.execute('UPDATE channels SET is_archived=? WHERE id=?',(val,cid))
   return web.json_response({'message':None,'channel':channel_json(conn.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},status=201)
  else:
   raise HTTPError(400,'unknown command')
 if d.get('parent_id') is not None:
  par=conn.execute('SELECT * FROM messages WHERE id=? AND channel_id=? AND deleted=0',(d['parent_id'],cid)).fetchone()
  if not par: raise HTTPError(404,'parent not found')
 if c['is_archived']: raise HTTPError(423,'archived')
 file_ids=d.get('file_ids',[])
 if not isinstance(file_ids,list): raise HTTPError(400,'bad files')
 for fid in file_ids:
  f=conn.execute('SELECT * FROM files WHERE id=? AND uploader_id=? AND attached_message_id IS NULL',(fid,u['id'])).fetchone()
  if not f: raise HTTPError(400,'invalid file')
 t=now_iso(); mentions=resolve_mentions(body,cid,u['id']); mid=conn.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,mentions) VALUES(?,?,?,?,?,?)',(cid,u['id'],body,d.get('parent_id'),t,json.dumps(mentions))).lastrowid
 for fid in file_ids: conn.execute('UPDATE files SET attached_message_id=? WHERE id=?',(mid,fid))
 m=conn.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); obj=dict(m); obj['author']=user_to_json(u); obj['reply_count']=0; obj['files']=message_files(mid); obj['reactions']=reaction_list(mid); obj['mentions']=mentions
 kind='message.reply' if d.get('parent_id') else 'message.created'
 emit_event(cid,kind,{'message':obj})
 return web.json_response({'message':obj},status=201)
async def list_messages(r):
 u=require_user(r); cid=int(r.match_info['id']); c=conn.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
 if not c: raise HTTPError(404,'not found')
 if not conn.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone(): raise HTTPError(403,'forbidden')
 n=parse_limit(r); cur=r.query.get('cursor')
 args=[cid]; sql='SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL'
 if cur: sql+=' AND id<?'; args.append(decode_cursor(cur))
 rows=conn.execute(sql+' ORDER BY id DESC LIMIT ?',args+[n+1]).fetchall(); more=len(rows)>n; rows=rows[:n]
 out=[]
 for x in rows:
  o=dict(x); o['author']=user_to_json(conn.execute('SELECT * FROM users WHERE id=?',(x['author_id'],)).fetchone());o['reply_count']=conn.execute('SELECT count(*) FROM messages WHERE parent_id=? AND deleted=0',(x['id'],)).fetchone()[0];o['files']=message_files(x['id']);o['reactions']=reaction_list(x['id']);o['mentions']=json.loads(x['mentions'] or '[]');out.append(o)
 return web.json_response({'messages':out,'next_cursor':encode_cursor(rows[-1]['id']) if more and rows else None})
async def replies(r):
 u=require_user(r); parent=conn.execute('SELECT * FROM messages WHERE id=?',(r.match_info['id'],)).fetchone()
 if not parent: raise HTTPError(404,'not found')
 cid=parent['channel_id']
 if not conn.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone(): raise HTTPError(403,'forbidden')
 n=parse_limit(r); cur=r.query.get('cursor'); args=[parent['id']]
 sql='SELECT * FROM messages WHERE parent_id=? AND deleted=0'
 if cur: sql+=' AND id>?'; args.append(decode_cursor(cur))
 rows=conn.execute(sql+' ORDER BY id ASC LIMIT ?',args+[n+1]).fetchall();more=len(rows)>n;rows=rows[:n];out=[]
 for x in rows:
  o=dict(x); au=conn.execute('SELECT * FROM users WHERE id=?',(x['author_id'],)).fetchone();o['author']=user_to_json(au);o['reply_count']=0;o['files']=[];o['reactions']=reaction_list(x['id']);o['mentions']=json.loads(x['mentions'] or '[]');out.append(o)
 return web.json_response({'replies':out,'next_cursor':encode_cursor(rows[-1]['id']) if more and rows else None})

async def get_read(r):
 u=require_user(r);cid=int(r.match_info['id']);c=conn.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
 if not c: raise HTTPError(404,'not found')
 if not conn.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone(): raise HTTPError(403,'forbidden')
 return web.json_response({'read_state':read_obj(cid,u['id'])})
async def set_read(r):
 u=require_user(r);cid=int(r.match_info['id']);c=conn.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
 if not c: raise HTTPError(404,'not found')
 if not conn.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone(): raise HTTPError(403,'forbidden')
 d=await read_json(r); n=d.get('last_read_event_id')
 if not isinstance(n,int) or n<0: raise HTTPError(400,'bad event id')
 head=c['last_event_id']; n=min(n,head); old=conn.execute('SELECT last_read_event_id FROM read_state WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone()
 if old: n=max(n,old['last_read_event_id'])
 conn.execute('INSERT OR REPLACE INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?)',(u['id'],cid,n))
 return web.json_response({'read_state':read_obj(cid,u['id'])})

async def ws_handler(r):
 token=r.query.get('token',''); x=conn.execute('SELECT user_id FROM tokens WHERE token=?',(token,)).fetchone()
 if not x: raise HTTPError(401,'unauthorized')
 w=web.WebSocketResponse(); await w.prepare(r); subscribed=set(); last={}
 for pr in conn.execute('SELECT channel_id FROM channel_members WHERE user_id=?',(x['user_id'],)).fetchall(): conn.execute('INSERT OR IGNORE INTO ws_presence VALUES(?,?)',(x['user_id'],pr['channel_id']))
 async def pump():
  global_seq=0
  while not w.closed:
   for ge in conn.execute('SELECT * FROM global_events WHERE id>? ORDER BY id',(global_seq,)).fetchall():
    await w.send_str(ge['payload']); global_seq=ge['id']
   for cid in list(subscribed):
    for e in conn.execute('SELECT * FROM events WHERE channel_id=? AND seq>? ORDER BY seq',(cid,last.get(cid,0))).fetchall():
     await w.send_str(e['payload']); last[cid]=e['seq']
   await __import__('asyncio').sleep(.05)
 import asyncio
 task=asyncio.create_task(pump())
 try:
  async for msg in w:
   if msg.type!=1: continue
   d=json.loads(msg.data); cid=int(d.get('channel_id',0))
   if d.get('type')=='subscribe':
    ch=conn.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not ch: await w.send_json({'type':'error','error':'channel not found'}); continue
    if ch['is_private'] and not conn.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,x['user_id'])).fetchone(): await w.send_json({'type':'error','error':'forbidden'}); continue
    subscribed.add(cid); conn.execute('INSERT OR IGNORE INTO ws_presence VALUES(?,?)',(x['user_id'],cid)); row=conn.execute('SELECT last_event_id FROM channels WHERE id=?',(cid,)).fetchone(); last[cid]=conn.execute('SELECT coalesce(max(seq),0) FROM events WHERE channel_id=?',(cid,)).fetchone()[0]
    await w.send_json({'type':'subscribed','channel_id':cid,'head_event_id':row[0] if row else 0})
   elif d.get('type')=='resume':
    ch=conn.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not ch or (ch['is_private'] and not conn.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,x['user_id'])).fetchone()): await w.send_json({'type':'error','error':'forbidden'}); continue
    subscribed.add(cid); conn.execute('INSERT OR IGNORE INTO ws_presence VALUES(?,?)',(x['user_id'],cid)); since=int(d.get('since_event_id',0))
    for e in conn.execute('SELECT * FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,since)).fetchall(): await w.send_str(e['payload']); last[cid]=e['seq']
    head=conn.execute('SELECT coalesce(last_event_id,0) FROM channels WHERE id=?',(cid,)).fetchone()[0]
    await w.send_json({'type':'resumed','channel_id':cid,'head_event_id':head})
 finally:
  task.cancel()
  conn.execute('DELETE FROM ws_presence WHERE user_id=?',(x['user_id'],))
 return w
app.router.add_post('/api/channels/{id}/messages',post_message)
app.router.add_get('/api/channels/{id}/messages',list_messages)
app.router.add_get('/api/ws',ws_handler)
app.router.add_get('/api/messages/{id}/replies',replies)


async def ws_members(r):
 u=require_user(r); w=conn.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
 if not w: raise HTTPError(404,'not found')
 me=conn.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
 if not me: raise HTTPError(403,'forbidden')
 rows=conn.execute('SELECT m.*,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=?',(w['id'],)).fetchall()
 return web.json_response({'members':[{'user_id':x['user_id'],'role':x['role'],'joined_at':x['created_at'] if 'created_at' in x.keys() else now_iso(),'user':user_to_json(x)} for x in rows]})
async def patch_ws(r):
 u=require_user(r);w=conn.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
 if not w:raise HTTPError(404,'not found')
 me=conn.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
 if not me or me['role'] not in ('owner','admin'):raise HTTPError(403,'forbidden')
 d=await read_json(r)
 if 'join_mode' in d and d['join_mode'] not in ('open','invite_only'):raise HTTPError(400,'bad join mode')
 vals=[];args=[]
 for k in ('name','join_mode'):
  if k in d: vals.append(k+'=?');args.append(d[k])
 if vals: conn.execute('UPDATE workspaces SET '+','.join(vals)+' WHERE id=?',args+[w['id']])
 return web.json_response({'workspace':dict(conn.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
async def patch_member(r):
 u=require_user(r);w=conn.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
 if not w:raise HTTPError(404,'not found')
 actor=conn.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone(); target=conn.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],r.match_info['user_id'])).fetchone()
 if not target:raise HTTPError(404,'not found')
 d=await read_json(r); role=d.get('role')
 if role not in ('admin','member','guest'):raise HTTPError(400,'bad role')
 if not actor or actor['role'] not in ('owner','admin') or (actor['role']=='admin' and target['role']=='admin'):raise HTTPError(403,'forbidden')
 if target['role']=='owner':raise HTTPError(403,'forbidden')
 conn.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],target['user_id']))
 x=conn.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target['user_id'])).fetchone()
 return web.json_response({'member':{'user_id':x['user_id'],'role':x['role']}})
async def transfer(r):
 u=require_user(r);w=conn.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone();d=await read_json(r)
 if not w:raise HTTPError(404,'not found')
 own=conn.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone(); t=conn.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],d.get('new_owner_id'))).fetchone()
 if not own or own['role']!='owner':raise HTTPError(403,'forbidden')
 if not t or t['role']!='admin':raise HTTPError(400,'target must admin')
 conn.execute('UPDATE members SET role="admin" WHERE workspace_id=? AND user_id=?',(w['id'],u['id']))
 conn.execute('UPDATE members SET role="owner" WHERE workspace_id=? AND user_id=?',(w['id'],t['user_id']))
 conn.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(t['user_id'],w['id']))
 return web.json_response({'workspace':dict(conn.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
async def patch_channel(r):
 u=require_user(r);c=conn.execute('SELECT * FROM channels WHERE id=?',(r.match_info['id'],)).fetchone()
 if not c:raise HTTPError(404,'not found')
 m=conn.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(c['id'],u['id'])).fetchone()
 w=conn.execute('SELECT owner_id FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone()
 if not m and w['owner_id']!=u['id']:raise HTTPError(403,'forbidden')
 if c['is_archived']: raise HTTPError(423,'archived')
 d=await read_json(r)
 if 'topic' in d and (not isinstance(d['topic'],str) or len(d['topic'])>250):raise HTTPError(400,'bad topic')
 conn.execute('UPDATE channels SET topic=? WHERE id=?',(d.get('topic',c['topic']),c['id']))
 updated=conn.execute('SELECT * FROM channels WHERE id=?',(c['id'],)).fetchone(); emit_event(c['id'],'channel.updated',{'channel':channel_json(updated)})
 return web.json_response({'channel':channel_json(updated)})
async def leave(r):
 u=require_user(r);cid=int(r.match_info['id']);c=conn.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
 if not c:raise HTTPError(404,'not found')
 was=conn.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone(); conn.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id']))
 if was: emit_event(cid,'member.left',{'user_id':u['id']})
 return web.json_response({'channel':channel_json(conn.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
async def channel_members(r):
 require_user(r);c=conn.execute('SELECT * FROM channels WHERE id=?',(r.match_info['id'],)).fetchone()
 if not c:raise HTTPError(404,'not found')
 rows=conn.execute('SELECT u.* FROM channel_members cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=?',(c['id'],)).fetchall()
 return web.json_response({'members':[user_to_json(x) for x in rows]})
async def archive(r):
 u=require_user(r);c=conn.execute('SELECT * FROM channels WHERE id=?',(r.match_info['id'],)).fetchone();w=conn.execute('SELECT owner_id FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone() if c else None
 if not c:raise HTTPError(404,'not found')
 if w['owner_id']!=u['id']:raise HTTPError(403,'forbidden')
 val=1 if r.path.endswith('/archive') else 0; conn.execute('UPDATE channels SET is_archived=? WHERE id=?',(val,c['id']))
 updated=conn.execute('SELECT * FROM channels WHERE id=?',(c['id'],)).fetchone(); emit_event(c['id'],'channel.archived' if val else 'channel.unarchived',{'channel':channel_json(updated)})
 return web.json_response({'channel':channel_json(updated)})
async def profile(r):
 u=require_user(r);d=await read_json(r)
 allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
 bounds={'display_name':(1,80),'status_text':(0,100),'status_emoji':(0,64),'avatar_url':(0,1024)}
 for k,(lo,hi) in bounds.items():
  if k in d and (not isinstance(d[k],str) or len(d[k])<lo or len(d[k])>hi): raise HTTPError(400,'bad '+k)
 if 'timezone' in d:
  if not isinstance(d['timezone'],str) or len(d['timezone'])>64: raise HTTPError(400,'bad timezone')
  try:
   from zoneinfo import ZoneInfo
   ZoneInfo(d['timezone'])
  except: raise HTTPError(400,'bad timezone')
 sets=[k+'=?' for k in d if k in allowed]; vals=[d[k] for k in d if k in allowed]
 if sets:
  conn.execute('UPDATE users SET '+','.join(sets)+' WHERE id=?',vals+[u['id']])
 x=conn.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone()
 conn.execute('INSERT INTO global_events(payload) VALUES(?)',(json.dumps({'type':'user.updated','user':user_to_json(x)}),))
 return web.json_response({'user':user_to_json(x)})
async def get_user(r):
 require_user(r);x=conn.execute('SELECT * FROM users WHERE id=?',(r.match_info['id'],)).fetchone()
 if not x:raise HTTPError(404,'not found')
 return web.json_response({'user':user_to_json(x)})

app.router.add_get('/api/workspaces/{slug}/members',ws_members)
app.router.add_patch('/api/workspaces/{slug}',patch_ws)
app.router.add_patch('/api/workspaces/{slug}/members/{user_id}',patch_member)
app.router.add_post('/api/workspaces/{slug}/transfer_ownership',transfer)
app.router.add_patch('/api/channels/{id}',patch_channel)
app.router.add_post('/api/channels/{id}/leave',leave)
app.router.add_get('/api/channels/{id}/members',channel_members)
app.router.add_get('/api/channels/{id}/read',get_read)
app.router.add_post('/api/channels/{id}/read',set_read)
app.router.add_post('/api/channels/{id}/archive',archive)
app.router.add_post('/api/channels/{id}/unarchive',archive)
app.router.add_patch('/api/users/me',profile)
app.router.add_get('/api/users/{id}',get_user)


async def create_invite(r):
 u=require_user(r); w=conn.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
 if not w: raise HTTPError(404,'not found')
 actor=conn.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
 if not actor or actor['role'] not in ('owner','admin'): raise HTTPError(403,'forbidden')
 d=await read_json(r); maxuses=d.get('max_uses',1)
 if not isinstance(maxuses,int) or maxuses<1: raise HTTPError(400,'bad max_uses')
 target=d.get('invited_user_id')
 if d.get('invited_username'):
  x=conn.execute('SELECT id FROM users WHERE username=?',(d['invited_username'],)).fetchone()
  if not x: raise HTTPError(404,'user not found')
  target=x['id']
 if target is not None and not isinstance(target,int): raise HTTPError(400,'bad target')
 import datetime
 exp=None
 if 'expires_in_seconds' in d:
  try: exp=(datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=int(d['expires_in_seconds']))).isoformat()
  except: raise HTTPError(400,'bad expiry')
 import secrets
 code=secrets.token_urlsafe(18)
 conn.execute('INSERT INTO invitations(code,workspace_id,invited_user_id,expires_at,max_uses,uses) VALUES(?,?,?,?,?,0)',(code,w['id'],target,exp,1 if target is not None else maxuses))
 row=conn.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone()
 return web.json_response({'invitation':dict(row)},status=201)
def invite_active(x):
 import datetime
 return x['uses'] < x['max_uses'] and (not x['expires_at'] or x['expires_at'] > datetime.datetime.now(datetime.timezone.utc).isoformat())
async def list_invites(r):
 u=require_user(r);w=conn.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
 if not w: raise HTTPError(404,'not found')
 a=conn.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
 if not a or a['role'] not in ('owner','admin'): raise HTTPError(403,'forbidden')
 rows=[dict(x) for x in conn.execute('SELECT * FROM invitations WHERE workspace_id=?',(w['id'],)).fetchall() if invite_active(x)]
 return web.json_response({'invitations':rows})
async def delete_invite(r):
 u=require_user(r);w=conn.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
 if not w: raise HTTPError(404,'not found')
 a=conn.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
 if not a or a['role'] not in ('owner','admin'): raise HTTPError(403,'forbidden')
 x=conn.execute('SELECT 1 FROM invitations WHERE code=? AND workspace_id=?',(r.match_info['code'],w['id'])).fetchone()
 if not x: raise HTTPError(404,'not found')
 conn.execute('DELETE FROM invitations WHERE code=?',(r.match_info['code'],))
 return web.json_response({'deleted':True})
async def accept_invite(r):
 u=require_user(r);x=conn.execute('SELECT * FROM invitations WHERE code=?',(r.match_info['code'],)).fetchone()
 if not x or not invite_active(x): raise HTTPError(404,'not found')
 if x['invited_user_id'] is not None and x['invited_user_id']!=u['id']: raise HTTPError(403,'forbidden')
 conn.execute('INSERT OR IGNORE INTO members(workspace_id,user_id,role) VALUES(?,?,?)',(x['workspace_id'],u['id'],'member'))
 conn.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(x['code'],))
 w=conn.execute('SELECT * FROM workspaces WHERE id=?',(x['workspace_id'],)).fetchone()
 m=conn.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(x['workspace_id'],u['id'])).fetchone()
 return web.json_response({'workspace':dict(w),'member':{'user_id':m['user_id'],'role':m['role']}})

app.router.add_post('/api/workspaces/{slug}/invitations',create_invite)
app.router.add_get('/api/workspaces/{slug}/invitations',list_invites)
app.router.add_delete('/api/workspaces/{slug}/invitations/{code}',delete_invite)
app.router.add_post('/api/invitations/{code}/accept',accept_invite)

async def pin_message(r):
 u=require_user(r); mid=int(r.match_info['id']); m=conn.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone()
 if not m: raise HTTPError(404,'not found')
 if not conn.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(m['channel_id'],u['id'])).fetchone(): raise HTTPError(403,'forbidden')
 if conn.execute('SELECT is_archived FROM channels WHERE id=?',(m['channel_id'],)).fetchone()['is_archived']: raise HTTPError(423,'archived')
 import db
 conn.execute('INSERT OR IGNORE INTO pins(message_id,pinned_by,pinned_at) VALUES(?,?,?)',(mid,u['id'],now_iso()))
 x=conn.execute('SELECT * FROM pins WHERE message_id=?',(mid,)).fetchone()
 return web.json_response({'pin':dict(x)})
async def unpin_message(r):
 u=require_user(r);mid=int(r.match_info['id']);m=conn.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
 if not m: raise HTTPError(404,'not found')
 if not conn.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(m['channel_id'],u['id'])).fetchone(): raise HTTPError(403,'forbidden')
 conn.execute('DELETE FROM pins WHERE message_id=?',(mid,))
 return web.json_response({'unpinned':True})
async def list_pins(r):
 u=require_user(r);cid=int(r.match_info['id']);c=conn.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
 if not c: raise HTTPError(404,'not found')
 if not conn.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone(): raise HTTPError(403,'forbidden')
 n=parse_limit(r);cur=r.query.get('cursor');args=[cid];sql='SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? AND m.deleted=0'
 if cur: sql+=' AND p.message_id<?';args.append(decode_cursor(cur))
 rows=conn.execute(sql+' ORDER BY p.message_id DESC LIMIT ?',args+[n+1]).fetchall();more=len(rows)>n;rows=rows[:n];out=[]
 for x in rows:
  m=dict(x); mid=x['message_id']; mr=conn.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); au=conn.execute('SELECT * FROM users WHERE id=?',(mr['author_id'],)).fetchone()
  mo=dict(mr);mo['author']=user_to_json(au);mo['reply_count']=conn.execute('SELECT count(*) FROM messages WHERE parent_id=? AND deleted=0',(mid,)).fetchone()[0];mo['files']=[];mo['reactions']=[];mo['mentions']=[]
  out.append({'message':mo,'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']})
 return web.json_response({'pins':out,'next_cursor':encode_cursor(rows[-1]['message_id']) if more and rows else None})
async def search(r):
 u=require_user(r);q=r.query.get('q','')
 if not q: raise HTTPError(400,'missing q')
 n=parse_limit(r);cur=r.query.get('cursor');args=['%'+q+'%',u['id'],u['id']];sql='SELECT m.* FROM messages m JOIN channels c ON c.id=m.channel_id WHERE m.deleted=0 AND m.body LIKE ? AND (EXISTS (SELECT 1 FROM channel_members cm WHERE cm.channel_id=m.channel_id AND cm.user_id=?) OR (c.is_private=0 AND EXISTS (SELECT 1 FROM members wm WHERE wm.workspace_id=c.workspace_id AND wm.user_id=?)))'
 if r.query.get('workspace_id'):
  sql+=' AND c.workspace_id=?';args.append(r.query['workspace_id'])
 if cur: sql+=' AND m.id<?';args.append(decode_cursor(cur))
 rows=conn.execute(sql+' ORDER BY m.id DESC LIMIT ?',args+[n+1]).fetchall();more=len(rows)>n;rows=rows[:n];out=[]
 for x in rows:
  o=dict(x);o['author']=user_to_json(conn.execute('SELECT * FROM users WHERE id=?',(x['author_id'],)).fetchone());o['reply_count']=0;o['files']=[];o['reactions']=reaction_list(x['id']);o['mentions']=json.loads(x['mentions'] or '[]');out.append(o)
 return web.json_response({'results':out,'next_cursor':encode_cursor(rows[-1]['id']) if more and rows else None})

app.router.add_post('/api/messages/{id}/pin',pin_message)
app.router.add_delete('/api/messages/{id}/pin',unpin_message)
app.router.add_get('/api/channels/{id}/pins',list_pins)
app.router.add_get('/api/search',search)


def reaction_list(mid):
 rows=conn.execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY emoji,user_id',(mid,)).fetchall()
 out=[]
 for emoji in sorted(set(x['emoji'] for x in rows)):
  ids=[x['user_id'] for x in rows if x['emoji']==emoji]
  out.append({'emoji':emoji,'count':len(ids),'user_ids':ids})
 return out
async def add_reaction(r):
 u=require_user(r);mid=int(r.match_info['id']);m=conn.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone()
 if not m: raise HTTPError(404,'not found')
 c=conn.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone()
 if not conn.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(c['id'],u['id'])).fetchone(): raise HTTPError(403,'forbidden')
 if c['is_archived']: raise HTTPError(423,'archived')
 d=await read_json(r);emoji=d.get('emoji','')
 if not isinstance(emoji,str) or not emoji or len(emoji)>32: raise HTTPError(400,'bad emoji')
 before=conn.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],emoji)).fetchone()
 conn.execute('INSERT OR IGNORE INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(mid,u['id'],emoji))
 rs=reaction_list(mid)
 if not before: emit_event(c['id'],'reaction.added',{'message_id':mid,'emoji':emoji,'user_id':u['id'],'reactions':rs})
 return web.json_response({'reactions':rs})
async def remove_reaction(r):
 u=require_user(r);mid=int(r.match_info['id']);m=conn.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone()
 if not m: raise HTTPError(404,'not found')
 c=conn.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone()
 if not conn.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(c['id'],u['id'])).fetchone(): raise HTTPError(403,'forbidden')
 if c['is_archived']: raise HTTPError(423,'archived')
 emoji=r.match_info['emoji']; before=conn.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],emoji)).fetchone()
 conn.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],emoji));rs=reaction_list(mid)
 if before: emit_event(c['id'],'reaction.removed',{'message_id':mid,'emoji':emoji,'user_id':u['id'],'reactions':rs})
 return web.json_response({'reactions':rs})

app.router.add_post('/api/messages/{id}/reactions',add_reaction)
app.router.add_delete('/api/messages/{id}/reactions/{emoji}',remove_reaction)

async def create_dm(r):
 u=require_user(r); d=await read_json(r); target=d.get('user_id')
 if not isinstance(target,int): raise HTTPError(400,'bad user_id')
 if not conn.execute('SELECT 1 FROM users WHERE id=?',(target,)).fetchone(): raise HTTPError(404,'user not found')
 if target==u['id']: raise HTTPError(400,'cannot dm self')
 old=conn.execute("SELECT c.id FROM channels c JOIN channel_members a ON a.channel_id=c.id AND a.user_id=? JOIN channel_members b ON b.channel_id=c.id AND b.user_id=? WHERE c.is_dm=1 LIMIT 1",(u['id'],target)).fetchone()
 if old: return web.json_response({'channel_id':old['id']})
 ws=conn.execute("SELECT m.workspace_id FROM members m JOIN members n ON n.workspace_id=m.workspace_id WHERE m.user_id=? AND n.user_id=? LIMIT 1",(u['id'],target)).fetchone()
 wid=ws['workspace_id'] if ws else None
 cid=conn.execute('INSERT INTO channels(workspace_id,name,is_dm,is_private) VALUES(?,?,1,1)',(wid,'dm-'+str(u['id'])+'-'+str(target))).lastrowid
 conn.execute('INSERT INTO channel_members VALUES(?,?)',(cid,u['id']))
 conn.execute('INSERT INTO channel_members VALUES(?,?)',(cid,target))
 return web.json_response({'channel_id':cid})

app.router.add_post('/api/dms',create_dm)

async def upload_file(r):
 u=require_user(r)
 if not r.content_type.startswith('multipart/'): raise HTTPError(400,'multipart required')
 reader=await r.multipart(); part=None
 async for x in reader:
  if x.name=='file': part=x; break
 if part is None: raise HTTPError(400,'missing file')
 data=await part.read()
 if len(data)>10*1024*1024: raise HTTPError(413,'file too large')
 fn=part.filename or 'file'; ct=part.headers.get('Content-Type','application/octet-stream'); t=now_iso()
 fid=conn.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at,data) VALUES(?,?,?,?,?,?)',(u['id'],fn,ct,len(data),t,data)).lastrowid
 return web.json_response({'file':{'id':fid,'uploader_id':u['id'],'filename':fn,'content_type':ct,'size':len(data),'created_at':t}},status=201)
async def file_info(r):
 require_user(r);x=conn.execute('SELECT * FROM files WHERE id=?',(r.match_info['id'],)).fetchone()
 if not x: raise HTTPError(404,'not found')
 return web.json_response({'file':{k:x[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}})
async def file_download(r):
 require_user(r);x=conn.execute('SELECT * FROM files WHERE id=?',(r.match_info['id'],)).fetchone()
 if not x: raise HTTPError(404,'not found')
 return web.Response(body=x['data'],content_type=x['content_type'],headers={'Content-Disposition':'attachment; filename="'+x['filename'].replace('"','')+'"'})

app.router.add_post('/api/files',upload_file)
app.router.add_get('/api/files/{id}',file_info)
app.router.add_get('/api/files/{id}/download',file_download)

def group_json(x):
 return {'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':sorted(json.loads(x['member_user_ids'] or '[]'))}
async def groups_list(r):
 u=require_user(r);w=conn.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
 if not w:raise HTTPError(404,'not found')
 if not conn.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone():raise HTTPError(403,'forbidden')
 return web.json_response({'groups':[group_json(x) for x in conn.execute('SELECT * FROM groups_ WHERE workspace_id=?',(w['id'],)).fetchall()]})
async def group_create(r):
 u=require_user(r);w=conn.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
 if not w:raise HTTPError(404,'not found')
 if not conn.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone():raise HTTPError(403,'forbidden')
 d=await read_json(r);h=d.get('handle','');name=d.get('name','');ids=d.get('user_ids',[])
 if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,30}[a-z0-9]',h) or h in ('here','channel') or not isinstance(name,str) or not name or not isinstance(ids,list):raise HTTPError(400,'bad group')
 valid={x['user_id'] for x in conn.execute('SELECT user_id FROM members WHERE workspace_id=?',(w['id'],)).fetchall()}
 if any(not isinstance(i,int) or i not in valid for i in ids):raise HTTPError(400,'bad members')
 if conn.execute('SELECT 1 FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],h)).fetchone():raise HTTPError(409,'duplicate')
 gid=conn.execute('INSERT INTO groups_(workspace_id,handle,name,creator_id,member_user_ids) VALUES(?,?,?,?,?)',(w['id'],h,name,u['id'],json.dumps(sorted(set(ids))))).lastrowid
 return web.json_response({'group':group_json(conn.execute('SELECT * FROM groups_ WHERE id=?',(gid,)).fetchone())},status=201)
async def group_patch(r):
 u=require_user(r);w=conn.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone();g=conn.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],r.match_info['handle'])) if w else None
 if not w:raise HTTPError(404,'not found')
 g=g.fetchone()
 if not g:raise HTTPError(404,'not found')
 role=conn.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
 if g['creator_id']!=u['id'] and (not role or role['role']!='owner'):raise HTTPError(403,'forbidden')
 d=await read_json(r); vals=[];args=[]
 if 'name' in d:
  if not isinstance(d['name'],str) or not d['name']:raise HTTPError(400,'bad name')
  vals+=['name=?'];args+=[d['name']]
 if 'user_ids' in d:
  valid={x['user_id'] for x in conn.execute('SELECT user_id FROM members WHERE workspace_id=?',(w['id'],)).fetchall()}
  if not isinstance(d['user_ids'],list) or any(i not in valid for i in d['user_ids']):raise HTTPError(400,'bad members')
  vals+=['member_user_ids=?'];args+=[json.dumps(sorted(set(d['user_ids'])))]
 if vals:conn.execute('UPDATE groups_ SET '+','.join(vals)+' WHERE id=?',args+[g['id']])
 return web.json_response({'group':group_json(conn.execute('SELECT * FROM groups_ WHERE id=?',(g['id'],)).fetchone())})
async def group_delete(r):
 u=require_user(r);w=conn.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
 if not w:raise HTTPError(404,'not found')
 g=conn.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],r.match_info['handle'])).fetchone()
 if g:
  role=conn.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
  if g['creator_id']!=u['id'] and (not role or role['role']!='owner'):raise HTTPError(403,'forbidden')
  conn.execute('DELETE FROM groups_ WHERE id=?',(g['id'],))
 return web.json_response({'deleted':True})
app.router.add_get('/api/workspaces/{slug}/groups',groups_list)
app.router.add_post('/api/workspaces/{slug}/groups',group_create)
app.router.add_patch('/api/workspaces/{slug}/groups/{handle}',group_patch)
app.router.add_delete('/api/workspaces/{slug}/groups/{handle}',group_delete)

async def edit_message(r):
 u=require_user(r);mid=int(r.match_info['id']);m=conn.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
 if not m: raise HTTPError(404,'not found')
 if m['author_id']!=u['id']: raise HTTPError(403,'forbidden')
 if m['deleted']: raise HTTPError(409,'deleted')
 c=conn.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone()
 if c['is_archived']: raise HTTPError(423,'archived')
 d=await read_json(r);body=d.get('body')
 if not isinstance(body,str) or not body.strip(): raise HTTPError(400,'empty body')
 mentions=resolve_mentions(body,c['id'],u['id']); edited=now_iso()
 conn.execute('UPDATE messages SET body=?,edited_at=?,mentions=? WHERE id=?',(body,edited,json.dumps(mentions),mid))
 x=dict(conn.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone());x['author']=user_to_json(u);x['reply_count']=conn.execute('SELECT count(*) FROM messages WHERE parent_id=? AND deleted=0',(mid,)).fetchone()[0];x['files']=message_files(mid);x['reactions']=reaction_list(mid);x['mentions']=mentions
 emit_event(c['id'],'message.updated',{'message':x})
 return web.json_response({'message':x})
async def delete_message(r):
 u=require_user(r);mid=int(r.match_info['id']);m=conn.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
 if not m: raise HTTPError(404,'not found')
 if m['deleted']: return web.json_response({'deleted':True})
 c=conn.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone();w=conn.execute('SELECT owner_id FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone()
 if m['author_id']!=u['id'] and w['owner_id']!=u['id']: raise HTTPError(403,'forbidden')
 conn.execute('UPDATE messages SET deleted=1 WHERE id=?',(mid,))
 conn.execute('DELETE FROM reactions WHERE message_id=?',(mid,))
 emit_event(c['id'],'message.deleted',{'message_id':mid})
 return web.json_response({'deleted':True})

app.router.add_patch('/api/messages/{id}',edit_message)
app.router.add_delete('/api/messages/{id}',delete_message)
if __name__=='__main__':
 ap=argparse.ArgumentParser();ap.add_argument('--port',type=int);ap.add_argument('--node-id',type=int);a=ap.parse_args();app['node']=a.node_id;web.run_app(app,host='0.0.0.0',port=a.port)
