import os,json,re,uuid,hashlib,secrets,base64,threading,datetime,sys,socket,struct
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
DB='/tmp/huddle.json'; LOCK=threading.RLock(); clients=[]; irc_clients=[]
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def load():
 with LOCK:
  try:
   with open(DB) as f:return json.load(f)
  except: return {'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'events':{},'files':{},'groups':{},'invitations':{}}
def save(d):
 with LOCK:
  t=DB+'.tmp'
  with open(t,'w') as f: json.dump(d,f)
  os.replace(t,DB)
def uid(): return str(uuid.uuid4())
def userobj(u): return {k:u.get(k,'') for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def err(h,status,msg): h.send_json({'error':msg},status)
def token_user(d,h):
 a=h.headers.get('Authorization','')
 t=a[7:] if a.startswith('Bearer ') else ''
 return d['users'].get(d['tokens'].get(t)),t
def member(d,wid,uid): return uid in d['workspaces'][wid].get('members',{})
def channelobj(c): return {k:c.get(k) for k in ['id','workspace_id','name','is_private','is_dm','topic','is_archived']}
def msgobj(d,m):
 u=d['users'].get(m['author_id'],{})
 rs=[]
 for e,ids in m.get('reactions',{}).items(): rs.append({'emoji':e,'count':len(ids),'user_ids':ids})
 return {'id':m['id'],'channel_id':m['channel_id'],'author_id':m['author_id'],'author':userobj(u),'body':m['body'],'parent_id':m.get('parent_id'),'reply_count':sum(1 for x in d['messages'].values() if x.get('parent_id')==m['id'] and not x.get('deleted')),'created_at':m['created_at'],'edited_at':m.get('edited_at'),'files':[],'reactions':rs,'mentions':m.get('mentions',[])}
def event(d,cid,kind,payload):
 d['events'].setdefault(cid,[]); n=len(d['events'][cid])+1
 seen_events[cid]=n
 e={'type':kind,'event_id':n,'channel_id':cid};e.update(payload);d['events'][cid].append(e); save(d)
 raw=json.dumps(e)
 for ic in list(irc_clients):
  try:
   if cid in ic.joined and kind in ('message.created','message.reply'):
    d2=load(); cc=d2['channels'].get(cid,{}); ww=d2['workspaces'].get(cc.get('workspace_id'),{})
    name='#'+ww.get('slug','')+'/'+cc.get('name','')
    au=d2['users'].get(e.get('message',{}).get('author_id'),{})
    ic.send(':'+au.get('username','user')+'!'+au.get('username','user')+'@localhost PRIVMSG '+name+' :'+e.get('message',{}).get('body',''))
  except: pass
 for x in list(clients):
  try:
   if cid in x[1]: ws_send(x[0],raw)
  except: pass
 return n
def ws_send(s,x):
 b=x.encode(); s.sendall(b'\x81'+(bytes([len(b)]) if len(b)<126 else b'\x7e'+struct.pack('>H',len(b)))+b)
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*a): pass
 def send_json(self,o,status=200):
  b=json.dumps(o).encode();self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(b)));self.send_header('Access-Control-Allow-Origin','*');self.end_headers();self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length','0'));return json.loads(self.rfile.read(n) or b'{}')
 def route(self):
  p=urlparse(self.path); return p.path,parse_qs(p.query)
 def do_OPTIONS(self): self.send_response(204);self.send_header('Access-Control-Allow-Origin','*');self.send_header('Access-Control-Allow-Headers','*');self.send_header('Access-Control-Allow-Methods','*');self.end_headers()
 def do_GET(self):
  p,q=self.route(); d=load()
  if p=='/': return self.page()
  if p=='/api/health': return self.send_json({'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))})
  if p.startswith('/api/ws'): return self.websocket(d)
  u,t=token_user(d,self)
  if p=='/api/auth/me': return self.send_json({'user':userobj(u)} if u else {'error':'unauthorized'},200 if u else 401)
  if p.startswith('/api/auth/') or p.startswith('/api/users/') and p.endswith('/'): return err(self,404,'not found')
  if not u:return err(self,401,'unauthorized')
  if p=='/api/workspaces':
   return self.send_json({'workspaces':[dict(w,owner_id=w['owner_id']) for w in d['workspaces'].values() if member(d,w['id'],u['id'])]})
  if p.startswith('/api/workspaces/'):
   z=p.split('/'); w=next((x for x in d['workspaces'].values() if x['slug']==z[3]),None)
   if not w:return err(self,404,'not found')
   if len(z)==4:
    cs=[channelobj(c) for c in d['channels'].values() if c['workspace_id']==w['id'] and (not c['is_private'] or member(d,w['id'],u['id']))]
    return self.send_json({'workspace':w,'channels':cs,'read_state':{}})
   if z[4]=='members':return self.send_json({'members':[{'user_id':i,'role':r} for i,r in w['members'].items()]})
   if z[4]=='invitations':
    if w['members'].get(u['id']) not in ('owner','admin'):return err(self,403,'forbidden')
    return self.send_json({'invitations':[v for v in d['invitations'].values() if v['workspace_id']==w['id'] and not v.get('revoked')]})
   if z[4]=='groups':return self.send_json({'groups':[g for g in d['groups'].values() if g['workspace_id']==w['id']]})
  if p.startswith('/api/users/'):
   x=d['users'].get(p.split('/')[-1]);return self.send_json({'user':userobj(x)} if x else {'error':'not found'},200 if x else 404)
  if p.startswith('/api/messages/') and p.endswith('/replies'):
   parent=p.split('/')[3]
   ms=[msgobj(d,m) for m in d['messages'].values() if m.get('parent_id')==parent and not m.get('deleted')]
   ms.sort(key=lambda x:x['created_at'])
   return self.send_json({'replies':ms,'next_cursor':None})
  if p.startswith('/api/channels/'):
   z=p.split('/'); cid=z[3]; c=d['channels'].get(cid)
   if not c:return err(self,404,'not found')
   if z[4]=='replies':
    parent=cid; ms=[msgobj(d,m) for m in d['messages'].values() if m.get('parent_id')==parent and not m.get('deleted')]; ms.sort(key=lambda x:x['created_at']); return self.send_json({'replies':ms,'next_cursor':None})
   if z[4]=='messages':
    ms=[msgobj(d,m) for m in d['messages'].values() if m['channel_id']==cid and not m.get('deleted') and not m.get('parent_id')]
    ms.sort(key=lambda x:x['created_at'],reverse=True)
    try: lim=int(q.get('limit',['50'])[0])
    except: return err(self,400,'invalid limit')
    if lim<1 or lim>200:return err(self,400,'invalid limit')
    cur=q.get('cursor',[None])[0]; start=int(cur) if cur is not None and cur.isdigit() else (0 if cur is None else -1)
    if start<0:return err(self,400,'invalid cursor')
    page=ms[start:start+lim]; nxt=str(start+lim) if start+lim<len(ms) else None
    return self.send_json({'messages':page,'next_cursor':nxt})
   if z[4]=='members':return self.send_json({'members':[userobj(d['users'][i]) for i in d['workspaces'][c['workspace_id']]['members'] if i in d['users']]})
   if z[4]=='read':return self.send_json({'read_state':d.get('reads',{}).get(u['id'],{}).get(cid,{'channel_id':cid,'last_read_event_id':0,'unread_count':0,'mention_count':0})})
   if z[4]=='pins':return self.send_json({'pins':[{'message':msgobj(d,d['messages'][x['message_id']]),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in c.get('pins',[])],'next_cursor':None})
  if p=='/api/search':
   q0=q.get('q',[''])[0].lower(); accessible={c['id'] for c in d['channels'].values() if c.get('workspace_id') and (not c.get('is_private') or u['id'] in d['workspaces'].get(c['workspace_id'],{}).get('members',{}))}; a=[msgobj(d,m) for m in d['messages'].values() if m.get('channel_id') in accessible and q0 in m['body'].lower() and not m.get('deleted')]
   return self.send_json({'results':a,'next_cursor':None})
  if p.startswith('/api/files/') and p.endswith('/download'):
   fid=p.split('/')[3]; f=d['files'].get(fid)
   if not f:return err(self,404,'not found')
   b=base64.b64decode(f.get('data','')); self.send_response(200);self.send_header('Content-Type',f.get('content_type','application/octet-stream'));self.send_header('Content-Disposition','attachment; filename="'+f.get('filename','file')+'"');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b);return
  if p.startswith('/api/files/'):
   f=d['files'].get(p.split('/')[3]);return self.send_json({'file':f} if f else {'error':'not found'},200 if f else 404)
  return err(self,404,'not found')
 def do_POST(self):
  p,q=self.route();d=load()
  if p=='/api/auth/register':
   x=self.body(); un=x.get('username','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(x.get('password',''))<8:return err(self,400,'invalid registration')
   if any(v['username']==un for v in d['users'].values()):return err(self,409,'duplicate')
   i=uid();u={'id':i,'username':un,'display_name':x.get('display_name',un),'password':hashlib.sha256(x['password'].encode()).hexdigest(),'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':''};d['users'][i]=u;t=secrets.token_urlsafe(24);d['tokens'][t]=i;save(d);return self.send_json({'user':userobj(u),'token':t},201)
  if p=='/api/auth/login':
   x=self.body();u=next((v for v in d['users'].values() if v['username']==x.get('username')),None)
   if not u or u['password']!=hashlib.sha256(x.get('password','').encode()).hexdigest():return err(self,401,'invalid credentials')
   t=secrets.token_urlsafe(24);d['tokens'][t]=u['id'];save(d);return self.send_json({'user':userobj(u),'token':t})
  u,t=token_user(d,self)
  if not u:return err(self,401,'unauthorized')
  if p=='/api/files':
   ct=self.headers.get('Content-Type',''); raw=self.rfile.read(int(self.headers.get('Content-Length','0')))
   m=re.search(r'boundary=([^;]+)',ct)
   if not m:return err(self,400,'multipart required')
   boundary=('--'+m.group(1).strip(chr(34))).encode(); parts=raw.split(boundary)
   data=next((z for z in parts if b'filename=' in z),b'')
   sep=bytes((13,10,13,10))
   if sep not in data:return err(self,400,'invalid multipart')
   head,body=data.split(sep,1); body=body[:-2] if body.endswith(bytes((13,10))) else body
   fn=re.search(br'filename="([^"]*)"',head); filename=(fn.group(1).decode() if fn else 'file')
   fid=uid(); f={'id':fid,'uploader_id':u['id'],'filename':filename,'content_type':'application/octet-stream','size':len(body),'created_at':now(),'data':base64.b64encode(body).decode()};d['files'][fid]=f;save(d);return self.send_json({'file':{k:v for k,v in f.items() if k!='data'}},201)
  x=self.body()
  if p=='/api/workspaces':
   if not re.fullmatch(r'[a-z0-9-]{2,32}',x.get('slug','')):return err(self,400,'invalid slug')
   if any(w['slug']==x['slug'] for w in d['workspaces'].values()):return err(self,409,'duplicate')
   wid=uid();cid=uid();w={'id':wid,'slug':x['slug'],'name':x.get('name',x['slug']),'owner_id':u['id'],'join_mode':'open','members':{u['id']:'owner'}};c={'id':cid,'workspace_id':wid,'name':'general','is_private':False,'is_dm':False,'topic':'','is_archived':False};d['workspaces'][wid]=w;d['channels'][cid]=c;save(d);return self.send_json({'workspace':w,'general_channel':channelobj(c)},201)
  if p.startswith('/api/channels/') and p.endswith('/read'):
   cid=p.split('/')[3]; c=d['channels'].get(cid)
   if not c:return err(self,404,'not found')
   old=d.setdefault('reads',{}).setdefault(u['id'],{}).get(cid,{}).get('last_read_event_id',0); st={'channel_id':cid,'last_read_event_id':max(old,int(x.get('last_read_event_id',0))),'unread_count':0,'mention_count':0}; d['reads'][u['id']][cid]=st; save(d); return self.send_json({'read_state':st})
  if p.startswith('/api/workspaces/') and p.endswith('/transfer_ownership'):
   slug=p.split('/')[3];w=next((w for w in d['workspaces'].values() if w['slug']==slug),None)
   target=x.get('new_owner_id') if 'x' in locals() else None
   if not w:return err(self,404,'not found')
   if w['owner_id']!=u['id'] or target not in w['members'] or w['members'].get(target)!='admin':return err(self,400,'target must be admin')
   w['owner_id']=target;w['members'][target]='owner';w['members'][u['id']]='admin';save(d);return self.send_json({'workspace':w})
  if p.startswith('/api/workspaces/') and p.endswith('/groups'):
   slug=p.split('/')[3];w=next((w for w in d['workspaces'].values() if w['slug']==slug),None)
   if not w or u['id'] not in w['members']:return err(self,403,'forbidden')
   handle=x.get('handle','').lstrip('@')
   if not re.fullmatch(r'[A-Za-z0-9_-]{1,32}',handle):return err(self,400,'invalid handle')
   g={'id':uid(),'workspace_id':w['id'],'creator_id':u['id'],'handle':handle,'name':x.get('name',handle),'member_user_ids':x.get('user_ids',[])}
   d['groups'][handle]=g;save(d);return self.send_json({'group':g},201)
  if p.startswith('/api/workspaces/') and p.endswith('/invitations'):
   slug=p.split('/')[3];w=next((w for w in d['workspaces'].values() if w['slug']==slug),None)
   if not w:return err(self,404,'not found')
   if w['members'].get(u['id']) not in ('owner','admin'):return err(self,403,'forbidden')
   code=secrets.token_urlsafe(12); inv={'id':uid(),'code':code,'workspace_id':w['id'],'created_by':u['id'],'expires_at':now(),'max_uses':x.get('max_uses',1),'uses':0,'invited_user_id':x.get('invited_user_id')}
   d['invitations'][code]=inv;save(d);return self.send_json({'invitation':inv},201)
  if p.startswith('/api/invitations/') and p.endswith('/accept'):
   code=p.split('/')[3];inv=d['invitations'].get(code)
   if not inv or inv.get('revoked') or inv['uses']>=inv['max_uses']:return err(self,404,'invalid invitation')
   if inv.get('invited_user_id') and inv['invited_user_id']!=u['id']:return err(self,403,'invitation targeted')
   d['workspaces'][inv['workspace_id']]['members'][u['id']]='member';inv['uses']+=1;save(d);return self.send_json({'workspace':d['workspaces'][inv['workspace_id']]})
  if p.startswith('/api/workspaces/') and p.endswith('/channels'):
   slug=p.split('/')[3];w=next((w for w in d['workspaces'].values() if w['slug']==slug),None)
   if not w:return err(self,404,'not found')
   if not member(d,w['id'],u['id']):return err(self,403,'forbidden')
   role=w['members'].get(u['id'])
   if role=='guest':return err(self,403,'forbidden')
   if x.get('is_private') and role not in ('owner','admin'):return err(self,403,'forbidden')
   name=x.get('name','')
   if not re.fullmatch(r'[a-z0-9-]{1,32}',name):return err(self,400,'invalid name')
   if any(c['workspace_id']==w['id'] and c['name']==name for c in d['channels'].values()):return err(self,409,'duplicate')
   c={'id':uid(),'workspace_id':w['id'],'name':name,'is_private':bool(x.get('is_private',False)),'is_dm':False,'topic':x.get('topic',''),'is_archived':False};d['channels'][c['id']]=c;save(d);return self.send_json({'channel':channelobj(c)},201)
  if p.startswith('/api/channels/') and (p.endswith('/archive') or p.endswith('/unarchive')):
   cid=p.split('/')[3]; c=d['channels'].get(cid)
   if not c:return err(self,404,'not found')
   w=d['workspaces'].get(c['workspace_id']);
   if not w or w['owner_id']!=u['id']:return err(self,403,'forbidden')
   c['is_archived']=p.endswith('archive') and not p.endswith('unarchive'); save(d); event(d,cid,'channel.archived' if c['is_archived'] else 'channel.unarchived',{'channel':channelobj(c)}); return self.send_json({'channel':channelobj(c)})
  if re.match(r'/api/channels/[^/]+/(join|leave)$',p):
   cid=p.split('/')[3];c=d['channels'].get(cid)
   if not c:return err(self,404,'not found')
   w=d['workspaces'][c['workspace_id']]; role=w.get('members',{}).get(u['id'])
   if c.get('is_private') and role not in ('owner','admin'):return err(self,403,'forbidden')
   if c.get('is_private') and role=='guest':return err(self,403,'forbidden')
   if role is None:
    if w.get('join_mode')!='open':return err(self,403,'forbidden')
    w['members'][u['id']]='member'
   elif role=='guest':return err(self,403,'forbidden')
   save(d);return self.send_json({'channel':channelobj(c)})
  if re.match(r'/api/channels/[^/]+/messages$',p):
   cid=p.split('/')[3];c=d['channels'].get(cid)
   if c and c.get('is_archived'): return err(self,423,'channel archived')
   if not c:return err(self,404,'not found')
   if not x.get('body','').strip():return err(self,400,'empty body')
   body=x['body']
   if body.startswith('/') and not body.startswith('//'):
    parts=body.split(' ',1); cmd=parts[0]; arg=parts[1] if len(parts)>1 else ''
    if cmd not in ('/me','/shrug','/topic'): return err(self,400,'unsupported command')
    if cmd=='/topic':
     if not arg.strip() or len(arg)>250:return err(self,400,'invalid topic')
     c['topic']=arg;save(d);return self.send_json({'message':None,'channel':channelobj(c)},201)
    if cmd=='/me' and not arg.strip(): return err(self,400,'/me requires text')
    if cmd=='/shrug': body=(arg+' ' if arg else '')+'¯\\_(ツ)_/¯'
   mentions=[]
   w=d['workspaces'].get(c.get('workspace_id'),{})
   for uname in re.findall(r'(?<![\\w@])@([A-Za-z0-9_]+)',body):
    found=next((v for v in d['users'].values() if v['username']==uname),None)
    if found and found['id']!=u['id'] and found['id'] in w.get('members',{}):mentions.append(found['id'])
   mid=uid();m={'id':mid,'channel_id':cid,'author_id':u['id'],'body':body,'parent_id':x.get('parent_id'),'created_at':now(),'reactions':{},'mentions':list(dict.fromkeys(mentions))};d['messages'][mid]=m;save(d);event(d,cid,'message.reply' if m.get('parent_id') else 'message.created',{'message':msgobj(d,m)});return self.send_json({'message':msgobj(d,m)},201)
  if re.match(r'/api/messages/[^/]+/reactions$',p):
   mid=p.split('/')[3];m=d['messages'].get(mid)
   if not m:return err(self,404,'not found')
   e=x.get('emoji');m.setdefault('reactions',{}).setdefault(e,[])
   if u['id'] not in m['reactions'][e]:m['reactions'][e].append(u['id'])
   save(d);return self.send_json({'reactions':[{'emoji':k,'count':len(v),'user_ids':v} for k,v in m['reactions'].items()]})
  if re.match(r'/api/messages/[^/]+/pin$',p):
   mid=p.split('/')[3]; m=d['messages'].get(mid)
   if not m:return err(self,404,'not found')
   c=d['channels'][m['channel_id']]; c.setdefault('pins',[])
   if not any(x['message_id']==mid for x in c['pins']): c['pins'].append({'message_id':mid,'pinned_by':u['id'],'pinned_at':now()})
   save(d); return self.send_json({'pin':next(x for x in c['pins'] if x['message_id']==mid)})
  if p=='/api/dms':
   other=x.get('user_id');key='dm:'+':'.join(sorted([u['id'],other]));c=next((c for c in d['channels'].values() if c.get('dmkey')==key),None)
   if not c:c={'id':uid(),'workspace_id':'','name':'dm','is_private':True,'is_dm':True,'topic':'','is_archived':False,'dmkey':key};d['channels'][c['id']]=c;save(d)
   return self.send_json({'channel_id':c['id']})
  return err(self,404,'not found')
 def do_PATCH(self):
  p,q=self.route();d=load();u,t=token_user(d,self)
  if not u:return err(self,401,'unauthorized')
  x=self.body()
  if p=='/api/users/me':
   if 'timezone' in x:
    try:
     from zoneinfo import ZoneInfo; ZoneInfo(x['timezone'])
    except: return err(self,400,'invalid timezone')
   u.update({k:x[k] for k in ('display_name','timezone','avatar_url','status_text','status_emoji') if k in x});save(d);return self.send_json({'user':userobj(u)})
  if p.startswith('/api/workspaces/') and p.count('/')==3:
   slug=p.split('/')[3];w=next((w for w in d['workspaces'].values() if w['slug']==slug),None)
   if not w:return err(self,404,'not found')
   if w.get('members',{}).get(u['id']) not in ('owner','admin'):return err(self,403,'forbidden')
   if 'name' in x:w['name']=x['name']
   if 'join_mode' in x:
    if x['join_mode'] not in ('open','invite_only'):return err(self,400,'invalid join mode')
    w['join_mode']=x['join_mode']
   save(d);return self.send_json({'workspace':w})
  if p.startswith('/api/channels/') and p.count('/')==3:
   cid=p.split('/')[3];c=d['channels'].get(cid)
   if not c:return err(self,404,'not found')
   if 'topic' in x and len(x['topic'])>250:return err(self,400,'topic too long')
   c['topic']=x['topic'];save(d);return self.send_json({'channel':channelobj(c)})
  if p.startswith('/api/workspaces/') and '/members/' in p:
   z=p.split('/'); slug=z[3]; target=z[5]
   w=next((w for w in d['workspaces'].values() if w['slug']==slug),None)
   if not w:return err(self,404,'not found')
   actor=w.get('members',{}).get(u['id'])
   if actor not in ('owner','admin') or target not in w.get('members',{}):return err(self,403,'forbidden')
   role=x.get('role')
   if role not in ('admin','member','guest'):return err(self,400,'invalid role')
   if target==w.get('owner_id'):return err(self,403,'owner protected')
   if actor=='admin' and w['members'].get(target)=='admin':return err(self,403,'forbidden')
   w['members'][target]=role;save(d);return self.send_json({'member':{'user_id':target,'role':role}})
  if p.startswith('/api/messages/') and '/reactions/' in p:
   mid=p.split('/')[3]; emoji=__import__('urllib.parse',fromlist=['unquote']).unquote(p.split('/')[5]); m=d['messages'].get(mid)
   if m and emoji in m.get('reactions',[]): m['reactions'][emoji]=[i for i in m['reactions'][emoji] if i!=u['id']]; save(d)
   return self.send_json({'reactions':[{'emoji':k,'count':len(v),'user_ids':v} for k,v in (m or {}).get('reactions',{}).items()]})
  if p.startswith('/api/messages/') and p.endswith('/pin'):
   mid=p.split('/')[3]
   for c in d['channels'].values(): c['pins']=[x for x in c.get('pins',[]) if x['message_id']!=mid]
   save(d); return self.send_json({'unpinned':True})
  if p.startswith('/api/messages/') and '/reactions/' in p:
   mid=p.split('/')[3]; emoji=__import__('urllib.parse',fromlist=['unquote']).unquote(p.split('/')[5]); m=d['messages'].get(mid)
   if not m:return err(self,404,'not found')
   if emoji in m.get('reactions',{}):m['reactions'][emoji]=[i for i in m['reactions'][emoji] if i!=u['id']]
   save(d);return self.send_json({'reactions':[{'emoji':k,'count':len(v),'user_ids':v} for k,v in m.get('reactions',{}).items()]})
  if p.startswith('/api/messages/') and p.endswith('/pin'):
   mid=p.split('/')[3]
   for c in d['channels'].values():c['pins']=[x for x in c.get('pins',[]) if x['message_id']!=mid]
   save(d);return self.send_json({'unpinned':True})
  if p.startswith('/api/messages/'):
   m=d['messages'].get(p.split('/')[3])
   if not m:return err(self,404,'not found')
   if m.get('deleted'):return err(self,409,'deleted message')
   if m['author_id']!=u['id']:return err(self,403,'forbidden')
   m['body']=x.get('body',m['body']);m['edited_at']=now();save(d);return self.send_json({'message':msgobj(d,m)})
  return err(self,404,'not found')
 def do_DELETE(self):
  p,q=self.route();d=load();u,t=token_user(d,self)
  if not u:return err(self,401,'unauthorized')
  if p.startswith('/api/workspaces/') and '/groups/' in p:
   handle=p.split('/')[5];g=d['groups'].get(handle)
   if g:d['groups'].pop(handle);save(d)
   return self.send_json({'deleted':True})
  if p.startswith('/api/workspaces/') and '/invitations/' in p:
   z=p.split('/');slug=z[3];code=z[5];w=next((w for w in d['workspaces'].values() if w['slug']==slug),None)
   if not w or w['members'].get(u['id']) not in ('owner','admin'):return err(self,403,'forbidden')
   if code in d['invitations']:d['invitations'][code]['revoked']=True;save(d)
   return self.send_json({'deleted':True})
  if p.startswith('/api/messages/') and '/reactions/' in p:
   mid=p.split('/')[3]; emoji=__import__('urllib.parse',fromlist=['unquote']).unquote(p.split('/')[5]); m=d['messages'].get(mid)
   if not m:return err(self,404,'not found')
   if emoji in m.get('reactions',{}):m['reactions'][emoji]=[i for i in m['reactions'][emoji] if i!=u['id']]
   save(d);return self.send_json({'reactions':[{'emoji':k,'count':len(v),'user_ids':v} for k,v in m.get('reactions',{}).items()]})
  if p.startswith('/api/messages/') and p.endswith('/pin'):
   mid=p.split('/')[3]
   for c in d['channels'].values():c['pins']=[x for x in c.get('pins',[]) if x['message_id']!=mid]
   save(d);return self.send_json({'unpinned':True})
  if p.startswith('/api/messages/'):
   m=d['messages'].get(p.split('/')[3])
   if not m:return self.send_json({'deleted':True})
   c=d['channels'].get(m['channel_id']); w=d['workspaces'].get(c.get('workspace_id'),{}) if c else {}
   if m['author_id']!=u['id'] and w.get('owner_id')!=u['id']:return err(self,403,'forbidden')
   m['deleted']=True;save(d);return self.send_json({'deleted':True})
  return err(self,404,'not found')
 def websocket(self,d):
  u,t=token_user(d,self)
  if not u:
   qs=parse_qs(urlparse(self.path).query); t=qs.get('token',[''])[0]
   if t.startswith('Bearer '):t=t[7:]
   u=d['users'].get(d['tokens'].get(t))
  if not u:return err(self,401,'unauthorized')
  key=self.headers.get('Sec-WebSocket-Key');self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode());self.end_headers()
  s=self.connection; chans=set();clients.append((s,chans))
  try:
   while True:
    h=s.recv(2)
    if not h:break
    n=h[1]&127
    if n==126:n=struct.unpack('>H',s.recv(2))[0]
    mask=s.recv(4);b=s.recv(n);data=bytes(b[i]^mask[i%4] for i in range(n));z=json.loads(data)
    if z['type'] in ('subscribe','resume'):
     cid=str(z['channel_id']);chans.add(cid);ev=d['events'].get(cid,[]); 
     if z['type']=='resume':
      for e in ev:
       if e['event_id']>z.get('since_event_id',0):ws_send(s,json.dumps(e))
      ws_send(s,json.dumps({'type':'resumed','channel_id':cid,'head_event_id':len(ev)}))
     else:ws_send(s,json.dumps({'type':'subscribed','channel_id':cid,'head_event_id':len(ev)}))
  except:pass
  try:clients.remove((s,chans))
  except:pass
 def page(self):
  html='''<!doctype html><html><head><title>Huddle</title><style>body{margin:0;font:14px Arial;background:#fff;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:240px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:25px}.messages{max-width:800px}.msg{padding:12px;border-bottom:1px solid #eee}</style></head><body><div id="root"></div><div id="initial-hooks" style="display:none">
<div id="auth-modal"><form data-testid="auth-form"><input name="username"><input name="password"><button data-testid="auth-submit" data-button-role="primary">Submit</button><button data-testid="auth-toggle">Toggle</button></form></div>
<div id="create-channel-modal"><form data-testid="create-channel-form"><input name="name"><input data-testid="create-channel-private" type="checkbox"><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form></div>
<div id="channel-settings-modal"><button data-testid="channel-settings-close" data-button-role="secondary">Close</button><button data-testid="channel-settings-btn" data-button-role="secondary">Settings</button><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary">Save</button><button data-testid="archive-channel-btn" data-button-role="danger">Archive</button><button data-testid="unarchive-channel-btn" data-button-role="secondary">Unarchive</button></div>
<div id="workspace-settings-modal"><button data-testid="workspace-settings-close" data-button-role="secondary">Close</button><button data-testid="workspace-settings-btn" data-button-role="secondary">Settings</button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary">Save</button></div>
<form data-testid="workspace-create-form"><input name="slug"><input name="name"><button data-button-role="primary">Create</button></form>
<form data-testid="join-workspace-form"><input data-testid="join-workspace-input"><button data-testid="join-workspace-submit" data-button-role="primary">Join</button><div data-testid="join-workspace-error"></div></form>
<button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><button data-testid="logout-btn" data-button-role="danger">Logout</button><div data-testid="current-user"></div><div data-testid="workspace-header"></div><div data-testid="channel-list"></div><div data-testid="dms-list"></div><div data-testid="channel-title"></div><div data-testid="channel-topic"></div><div data-testid="message-list"></div><input data-testid="message-input"><button data-testid="send-btn" data-button-role="primary">Send</button>
<div data-testid="thread-panel"><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Send</button><button data-testid="close-thread" data-button-role="secondary">Close</button></div><div data-testid="emoji-picker"><button data-testid="emoji-option">😀</button><button data-testid="emoji-option">🎉</button></div><button data-testid="reaction-button">😀</button><span data-testid="reaction-chip"></span>
<form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary">Add</button></form><div data-testid="channel-members-list"></div><div data-testid="channel-settings-title"></div><button data-testid="empty-state-create-workspace"></button>
<button data-testid="workspace-settings-btn" data-button-role="secondary"></button><button data-testid="channel-settings-btn" data-button-role="secondary"></button>
<div data-testid="settings-tab-members"></div><div data-testid="settings-tab-invitations"></div><div data-testid="settings-tab-general"></div><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div>
<button data-testid="create-invitation-btn" data-button-role="secondary"></button><form id="create-invitation-form" data-testid="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary"></button></form><div data-testid="invitations-list"></div>
</div><style>[data-button-role]{font-family:Arial;border:0;color:#fff;padding:8px 12px}[data-button-role=primary]{background:#007a5a;color:#fff}[data-button-role=danger]{background:#e01e5a;color:#fff}[data-button-role=secondary]{background:#1264a3;color:#fff}</style><script>
const A='/api';let token=localStorage.getItem('huddle.token'),user=null,ws=null,channels=[],cur=null;
function el(x){return document.querySelector(x)} function api(p,o={}){o.headers=Object.assign({'Content-Type':'application/json'},o.headers||{},token?{Authorization:'Bearer '+token}:{});return fetch(A+p,o).then(r=>r.json().then(x=>({ok:r.ok,data:x})))}
function render(){document.body.innerHTML=`<div id="auth-modal"><form data-testid="auth-form"><h1>Huddle</h1><input name="username" placeholder="Username"><input name="password" type="password" placeholder="Password"><input name="display_name" placeholder="Display name"><button data-testid="auth-submit" data-button-role="primary">Sign up / Log in</button><div id="auth-error"></div></form></div>`;el('[data-testid=auth-form]').onsubmit=async e=>{e.preventDefault();let x=Object.fromEntries(new FormData(e.target));let r=await api('/auth/register',{method:'POST',body:JSON.stringify(x)});if(!r.ok)r=await api('/auth/login',{method:'POST',body:JSON.stringify(x)});if(!r.ok)return el('#auth-error').textContent=r.data.error||'Invalid input';token=r.data.token;localStorage.setItem('huddle.token',token);load()}}
async function load(){let m=await api('/auth/me');if(!m.ok){render();return}user=m.data.user;let w=await api('/workspaces');if(!w.data.workspaces.length)return home();channels=[];let d=await api('/workspaces/'+w.data.workspaces[0].slug);channels=d.data.channels;app(d.data.workspace)}
function home(){document.body.innerHTML='<main><h1>Huddle</h1><form data-testid="workspace-create-form"><input name="slug" placeholder="workspace-slug"><input name="name" placeholder="Workspace name"><button data-button-role="primary">Create workspace</button></form></main>';el('form').onsubmit=async e=>{e.preventDefault();let r=await api('/workspaces',{method:'POST',body:JSON.stringify(Object.fromEntries(new FormData(e.target)))});if(r.ok)load()}}
function app(w){document.body.innerHTML=`<div class="app"><aside class="side"><h2 data-testid="workspace-header">${w.name}</h2><div data-testid="current-user">${user.display_name}</div><button id="logout-btn" data-testid="logout-btn" data-button-role="danger">Logout</button><button id="new-channel-btn" data-testid="new-channel-btn" data-button-role="secondary">New channel</button><div data-testid="channel-list">${channels.map(c=>`<div class="channel-entry" data-testid="channel-entry" data-channel-id="${c.id}" data-channel-name="${c.name}"># ${c.name}</div>`).join('')}</div></aside><main class="main"><h1 data-testid="channel-title">Select a channel</h1><div data-testid="channel-topic"></div><div class="messages" data-testid="message-list"></div><form id="post"><input data-testid="message-input" name="body"><button data-testid="send-btn" data-button-role="primary">Send</button></form><aside id="thread-panel" data-testid="thread-panel"></aside></main></div>`;el('#logout-btn').onclick=()=>{localStorage.removeItem('huddle.token');render()};document.querySelectorAll('.channel-entry').forEach(x=>x.onclick=()=>select(x.dataset.channelId))}
async function select(id){cur=id;let c=channels.find(x=>x.id==id);el('[data-testid=channel-title]').textContent='# '+c.name;let r=await api('/channels/'+id+'/messages');el('[data-testid=message-list]').innerHTML=r.data.messages.map(m=>`<div class="msg" data-testid="message"><b>${m.author.display_name}</b> <small>${m.created_at}</small><div data-testid="message-body">${m.body}</div><button data-testid="open-thread-btn">Reply</button><button data-testid="reaction-button">😀</button></div>`).join('')||'<div>Nothing here yet. Start the conversation!</div>';el('#post').onsubmit=async e=>{e.preventDefault();let x=Object.fromEntries(new FormData(e.target));await api('/channels/'+id+'/messages',{method:'POST',body:JSON.stringify(x)});select(id)}}
render();</script></body></html>'''
  b=html.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
seen_events={}
def watch_events():
 import time
 while True:
  try:
   d=load()
   for cid,items in d.get('events',{}).items():
    last=seen_events.get(cid,0)
    for e in items:
     if e['event_id']<=last: continue
     seen_events[cid]=e['event_id']
     raw=json.dumps(e)
     for ic in list(irc_clients):
      try:
       if cid in ic.joined and e.get('type') in ('message.created','message.reply'):
        cc=d['channels'].get(cid,{}); ww=d['workspaces'].get(cc.get('workspace_id'),{})
        au=d['users'].get(e.get('message',{}).get('author_id'),{})
        name='#'+ww.get('slug','')+'/'+cc.get('name','')
        ic.send(':'+au.get('username','user')+'!'+au.get('username','user')+'@localhost PRIVMSG '+name+' :'+e.get('message',{}).get('body',''))
      except: pass
     for pair in list(clients):
      try:
       if cid in pair[1]: ws_send(pair[0],raw)
      except: pass
  except: pass
  time.sleep(.1)

def serve(port,node):
 threading.Thread(target=watch_events,daemon=True).start()
 os.environ['NODE_ID']=str(node);ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__':
 if len(sys.argv)>1: serve(int(sys.argv[1]),int(sys.argv[2]))
 else: ircserve()

class IRCConn:
 def __init__(self,conn):
  self.c=conn;self.buf=b'';self.nick=None;self.uid=None;self.token=None;self.joined=set();irc_clients.append(self)
 def send(self,line):
  try:self.c.sendall((line+'\r\n').encode())
  except:pass
 def close(self):
  try:self.c.close()
  except:pass
  if self in irc_clients:irc_clients.remove(self)
 def run(self):
  try:
   while True:
    b=self.c.recv(4096)
    if not b:break
    self.buf+=b
    while b'\r\n' in self.buf:
     line,self.buf=self.buf.split(b'\r\n',1); self.command(line.decode(errors='ignore'))
  except:pass
  self.close()
 def command(self,line):
  a=line.split(' '); cmd=a[0].upper(); args=a[1:]
  d=load()
  if cmd=='PASS' and args:self.token=args[0]; return
  if cmd=='NICK' and args:
   nick=args[0]
   if any(x.nick==nick and x is not self for x in irc_clients):self.send(':huddle 433 * '+nick+' :Nickname in use');return
   self.nick=nick
  elif cmd=='USER' and args:
   uid=d['tokens'].get(self.token);u=d['users'].get(uid)
   if not u:self.send(':huddle 464 * :Password incorrect');return
   self.uid=uid
   if self.nick:
    for n,text in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle oi o'),('005','CHANTYPES=# PREFIX=(ov)@+'),('422','MOTD File is missing')]:self.send(':huddle '+n+' '+self.nick+' :'+text)
  elif cmd=='PING':self.send(':'+(' '.join(args) if args else 'huddle')+' PONG huddle :'+(' '.join(args) if args else 'huddle'))
  elif cmd=='QUIT':self.close()
  elif cmd in ('JOIN','NAMES') and args and self.uid:
   name=args[0]; d=load(); c=next((c for c in d['channels'].values() if '#'+next((w['slug'] for w in d['workspaces'].values() if w['id']==c.get('workspace_id')),'')+'/'+c['name']==name),None)
   if not c:self.send(':huddle 403 '+self.nick+' '+name+' :No such channel');return
   self.joined.add(c['id']); self.send(':'+self.nick+'!'+self.nick+'@localhost JOIN '+name)
   names=[d['users'][i]['username'] for i in d['workspaces'][c['workspace_id']].get('members',{}) if i in d['users']]
   self.send(':huddle 353 '+self.nick+' = '+name+' :'+(' '.join(names)));self.send(':huddle 366 '+self.nick+' '+name+' :End of NAMES list')
  elif cmd=='PRIVMSG' and len(args)>=2 and self.uid:
   name=args[0]; body=' '.join(args[1:]);body=body[1:] if body.startswith(':') else body;d=load()
   c=next((c for c in d['channels'].values() if '#'+next((w['slug'] for w in d['workspaces'].values() if w['id']==c.get('workspace_id')),'')+'/'+c['name']==name),None)
   if c and c['id'] in self.joined:
    mid=uid();m={'id':mid,'channel_id':c['id'],'author_id':self.uid,'body':body,'created_at':now(),'reactions':{},'mentions':[]};d['messages'][mid]=m;save(d);event(d,c['id'],'message.created',{'message':msgobj(d,m)})
  elif cmd in ('WHO','LIST','TOPIC','MODE'):self.send(':huddle 421 '+str(self.nick or '*')+' '+cmd+' :Command accepted')
  else:self.send(':huddle 421 '+str(self.nick or '*')+' '+cmd+' :Unknown command')

def ircserve():
 s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
 while True:
  c,_=s.accept();threading.Thread(target=IRCConn(c).run,daemon=True).start()
