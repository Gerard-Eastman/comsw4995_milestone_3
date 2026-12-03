import os,json,re,uuid,hashlib,secrets,datetime,threading,base64,struct,socket
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs,unquote
from pathlib import Path

DB='/app/state.json'; LOCK=threading.Lock(); WS=[]
def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def initial():
    return {'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'members':{},'reactions':{},'pins':{},'read_states':{},'events':{},'groups':{},'invitations':{},'next':1}
def load():
    with LOCK:
        try:return json.loads(Path(DB).read_text())
        except:return initial()
def save(d):
    with LOCK:
        Path(DB).write_text(json.dumps(d))
def rid(d):
    x=str(d['next']); d['next']+=1; return x
def pub(u):
    return {k:u.get(k,'') for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def sha(p): return hashlib.sha256(p.encode()).hexdigest()

class H(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*a): pass
    def sendj(self,code,obj,headers=None):
        b=json.dumps(obj).encode(); self.send_response(code); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Access-Control-Allow-Headers','Authorization,Content-Type'); self.send_header('Access-Control-Allow-Methods','GET,POST,PATCH,DELETE,OPTIONS'); 
        for k,v in (headers or {}).items():self.send_header(k,v)
        self.end_headers(); self.wfile.write(b)
    def body(self):
        n=int(self.headers.get('Content-Length','0')); 
        try:return json.loads(self.rfile.read(n) or b'{}')
        except:return {}
    def auth(self,d):
        h=self.headers.get('Authorization','')
        t=h[7:] if h.startswith('Bearer ') else ''
        uid=d['tokens'].get(t)
        return d['users'].get(uid) if uid else None
    def reqpath(self): return unquote(urlparse(self.path).path)
    def do_OPTIONS(self): self.sendj(204,{})
    def do_GET(self):
        if urlparse(self.path).path=='/api/ws':
            parsed=urlparse(self.path); q=parse_qs(parsed.query); tok=unquote(q.get('token',[''])[0]).replace('Bearer ','').strip()
            if not tok:
                raw=parsed.query
                for part in raw.split('&'):
                    if part.startswith('token='): tok=unquote(part[6:]).strip()
            auth=self.headers.get('Authorization','')
            if auth.startswith('Bearer '): tok=auth[7:].strip()
            d=load()
            if tok not in d.get('tokens',{}): self.send_response(401);self.end_headers();return
            key=self.headers.get('Sec-WebSocket-Key')
            if not key:self.send_response(400);self.end_headers();return
            import hashlib as _h
            accept=base64.b64encode(_h.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
            self.send_response(101,'Switching Protocols');self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
            sock=self.connection; sub={}; WS.append((sock,sub)); sent={}
            def sendws(obj):

                b=json.dumps(obj).encode(); n=len(b)
                if n<126: h=bytes([129,n])
                elif n<65536:h=bytes([129,126])+struct.pack('!H',n)
                else:h=bytes([129,127])+struct.pack('!Q',n)
                try:sock.sendall(h+b)
                except:pass
            def poll():
                while True:
                    try:
                        if not sub: threading.Event().wait(.1); continue
                        dd=load()
                        for cc in list(sub):
                            for xx in sorted(dd.get('messages',{}).values(),key=lambda z:z.get('event_id',0)):
                                if xx.get('channel_id')==cc and xx.get('event_id',0)>sent.get(cc,0):
                                    kind='message.reply' if xx.get('parent_id') else 'message.created'
                                    sendws({'type':kind,'event_id':xx['event_id'],'channel_id':cc,'message':self.msg(dd,xx)});sent[cc]=xx['event_id']
                        threading.Event().wait(.1)
                    except: return
            threading.Thread(target=poll,daemon=True).start()
            try:
                while True:
                    h=sock.recv(2)
                    if len(h)<2:break
                    n=h[1]&127
                    if n==126:n=struct.unpack('!H',sock.recv(2))[0]
                    elif n==127:n=struct.unpack('!Q',sock.recv(8))[0]
                    mask=sock.recv(4); payload=bytearray(sock.recv(n))
                    for i in range(n):payload[i]^=mask[i%4]
                    msg=json.loads(payload.decode()); typ=msg.get('type');cid=str(msg.get('channel_id',''))
                    if typ=='subscribe':
                        sub[cid]=True
                        sent[cid]=int(load().get('events',{}).get(cid,0))
                        head=int(load().get('events',{}).get(cid,0));sendws({'type':'subscribed','channel_id':msg.get('channel_id'),'head_event_id':head})
                    elif typ=='resume':
                        d2=load(); head=int(d2.get('events',{}).get(cid,0))
                        for x in d2.get('messages',{}).values():
                            if x.get('channel_id')==cid and x.get('event_id',0)>int(msg.get('since_event_id',0)):
                                sendws({'type':'message.created','event_id':x['event_id'],'channel_id':x['channel_id'],'message':self.msg(d2,x)})
                        sendws({'type':'resumed','channel_id':msg.get('channel_id'),'head_event_id':head})
            except Exception: pass
            try: WS.remove((sock,sub))
            except: pass
            return
        p=self.reqpath()
        if p=='/':
            self.html(); return
        if p=='/api/health': self.sendj(200,{'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))});return
        d=load(); u=self.auth(d)
        if p=='/api/auth/me':
            if not u:self.sendj(401,{'error':'unauthorized'});return
            self.sendj(200,{'user':pub(u)});return
        if p.startswith('/api/users/'):
            x=d['users'].get(p.rsplit('/',1)[1])
            if not x:self.sendj(404,{'error':'not found'});return
            self.sendj(200,{'user':pub(x)});return
        if not u:self.sendj(401,{'error':'unauthorized'});return
        if p=='/api/workspaces':
            self.sendj(200,{'workspaces':[w for w in d['workspaces'].values() if d['members'].get(w['id'],{}).get(u['id'])]});return
        m=re.match(r'/api/workspaces/([^/]+)/members$',p)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:self.sendj(404,{'error':'not found'});return
            self.sendj(200,{'members':[{'user_id':uid,'role':role} for uid,role in d['members'].get(w['id'],{}).items()]});return
        m=re.match(r'/api/channels/([^/]+)/read$',p)
        if m:
            cid=m.group(1)
            if cid not in d['channels']:self.sendj(404,{'error':'not found'});return
            rs=d.setdefault('read_states',{}).get(u['id']+':'+cid,{'channel_id':cid,'last_read_event_id':0,'unread_count':0,'mention_count':0})
            self.sendj(200,{'read_state':rs});return
        m=re.match(r'/api/workspaces/([^/]+)$',p)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:self.sendj(404,{'error':'not found'});return
            member_channels=d.get('members',{})
            cs=[c for c in d['channels'].values() if c['workspace_id']==w['id'] and not c['is_archived'] and (not c.get('is_private') or u['id'] in member_channels.get(c['id'],{}))]
            self.sendj(200,{'workspace':w,'channels':cs,'read_state':[]});return
        m=re.match(r'/api/channels/([^/]+)/messages$',p)
        if m:
            cid=m.group(1); ms=[self.msg(d,x) for x in d['messages'].values() if x['channel_id']==cid and not x.get('deleted')]
            ms.sort(key=lambda x:x['created_at'],reverse=True)
            q=parse_qs(urlparse(self.path).query); lim=int(q.get('limit',['50'])[0])
            if lim<1 or lim>200:self.sendj(400,{'error':'invalid limit'});return
            cur=q.get('cursor',[None])[0]; start=int(cur) if cur and cur.isdigit() else 0
            if cur and not cur.isdigit():self.sendj(400,{'error':'invalid cursor'});return
            page=ms[start:start+lim]; nxt=str(start+lim) if start+lim<len(ms) else None
            self.sendj(200,{'messages':page,'next_cursor':nxt});return
        m=re.match(r'/api/workspaces/([^/]+)$',p)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:self.sendj(404,{'error':'not found'});return
            if w['owner_id']!=u['id']:self.sendj(403,{'error':'forbidden'});return
            if 'name' in b and not str(b['name']).strip():self.sendj(400,{'error':'invalid name'});return
            if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'):self.sendj(400,{'error':'invalid join mode'});return
            w.update({k:b[k] for k in ('name','join_mode') if k in b});save(d);self.sendj(200,{'workspace':w});return
        m=re.match(r'/api/workspaces/([^/]+)$',p)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:self.sendj(404,{'error':'not found'});return
            if d.get('members',{}).get(w['id'],{}).get(u['id']) not in ('owner','admin'):self.sendj(403,{'error':'forbidden'});return
            if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'):self.sendj(400,{'error':'invalid join_mode'});return
            w.update({k:b[k] for k in ('name','join_mode') if k in b});save(d);self.sendj(200,{'workspace':w});return
        m=re.match(r'/api/workspaces/([^/]+)/members/([^/]+)$',p)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None); target=m.group(2); role=b.get('role')
            if not w:self.sendj(404,{'error':'not found'});return
            if d.get('members',{}).get(w['id'],{}).get(u['id']) not in ('owner','admin'):self.sendj(403,{'error':'forbidden'});return
            if role not in ('admin','member','guest'):self.sendj(400,{'error':'invalid role'});return
            if target not in d['users']:self.sendj(404,{'error':'not found'});return
            d.setdefault('members',{}).setdefault(w['id'],{})[target]=role;save(d);self.sendj(200,{'member':{'user_id':target,'role':role}});return
        m=re.match(r'/api/channels/([^/]+)$',p)
        if m and m.group(1) in d['channels']:self.sendj(200,{'channel':d['channels'][m.group(1)]});return
        if p=='/api/search':
            q=parse_qs(urlparse(self.path).query).get('q',[''])[0].lower()
            accessible={cid for cid,c in d.get('channels',{}).items() if u['id'] in d.get('members',{}).get(cid,{}) and (not c.get('is_private') or u['id'] in d.get('members',{}).get(cid,{}))}
            ms=[self.msg(d,x) for x in d['messages'].values() if x['channel_id'] in accessible and q in x['body'].lower() and not x.get('deleted')]
            self.sendj(200,{'results':ms,'next_cursor':None});return
        m=re.match(r'/api/channels/([^/]+)/members$',p)
        if m and m.group(1) in d['channels']:
            ids=d['members'].get(m.group(1),{})
            self.sendj(200,{'members':[pub(d['users'][x]) for x in ids if x in d['users']]});return
        m=re.match(r'/api/messages/([^/]+)/replies$',p)
        if m:
            rs=[self.msg(d,x) for x in d['messages'].values() if x.get('parent_id')==m.group(1) and not x.get('deleted')]
            rs.sort(key=lambda x:x['created_at'])
            self.sendj(200,{'replies':rs[:200],'next_cursor':None});return
        m=re.match(r'/api/channels/([^/]+)/pins$',p)
        if m and m.group(1) in d['channels']:
            ps=[]
            for x in d.get('pins',{}).values():
                if x.get('channel_id')==m.group(1) and x.get('message_id') in d['messages']:
                    ps.append({'message':self.msg(d,d['messages'][x['message_id']]),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']})
            self.sendj(200,{'pins':ps,'next_cursor':None});return
        m=re.match(r'/api/files/([^/]+)/download$',p)
        if m and m.group(1) in d.get('files',{}):
            f=d['files'][m.group(1)]; raw=bytes.fromhex(f.get('data','')); self.send_response(200); self.send_header('Content-Type',f.get('content_type','application/octet-stream')); self.send_header('Content-Disposition','attachment; filename="'+f.get('filename','download')+'"'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw); return
        m=re.match(r'/api/files/([^/]+)$',p)
        if m and m.group(1) in d.get('files',{}):
            f=dict(d['files'][m.group(1)]);f.pop('data',None);self.sendj(200,{'file':f});return
        m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:self.sendj(404,{'error':'not found'});return
            self.sendj(200,{'groups':[g for g in d.get('groups',{}).values() if g['workspace_id']==w['id']]});return
        m=re.match(r'/api/workspaces/([^/]+)/invitations$',p)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:self.sendj(404,{'error':'not found'});return
            self.sendj(200,{'invitations':[i for i in d.get('invitations',{}).values() if i['workspace_id']==w['id']]});return
        self.sendj(404,{'error':'not found'})
    def do_POST(self):
        p=self.reqpath(); d=load(); u=self.auth(d)
        if p=='/api/auth/register':
            b=self.body(); name=b.get('username','')
            if not re.fullmatch(r'[A-Za-z0-9_]+',name) or len(b.get('password',''))<8:self.sendj(400,{'error':'invalid registration'});return
            if any(x['username']==name for x in d['users'].values()):self.sendj(409,{'error':'duplicate'});return
            uid=rid(d); user={'id':uid,'username':name,'display_name':b.get('display_name') or name,'password':sha(b['password']),'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':''};d['users'][uid]=user
            t=secrets.token_urlsafe(24);d['tokens'][t]=uid
            self.sendj(201,{'user':pub(user),'token':t});save(d);return
        if p=='/api/auth/login':
            b=self.body(); user=next((x for x in d['users'].values() if x['username']==b.get('username') and x['password']==sha(b.get('password',''))),None)
            if not user:self.sendj(401,{'error':'invalid credentials'});return
            t=secrets.token_urlsafe(24);d['tokens'][t]=user['id'];save(d);self.sendj(200,{'user':pub(user),'token':t});return
        if not u:self.sendj(401,{'error':'unauthorized'});return
        m=re.match(r'/api/invitations/([^/]+)/accept$',p)
        if m:
            inv=d.get('invitations',{}).get(m.group(1))
            if not inv or inv.get('uses',0)>=inv.get('max_uses',1):self.sendj(404,{'error':'not found'});return
            if inv.get('invited_user_id') and inv['invited_user_id']!=u['id']:self.sendj(403,{'error':'wrong recipient'});return
            w=d.get('workspaces',{}).get(inv['workspace_id'])
            if not w:self.sendj(404,{'error':'not found'});return
            d.setdefault('members',{}).setdefault(w['id'],{})[u['id']]='member';inv['uses']=inv.get('uses',0)+1;save(d);self.sendj(200,{'workspace':w});return
        if p=='/api/files':
            n=int(self.headers.get('Content-Length','0'))
            if n>11*1024*1024:self.sendj(413,{'error':'file too large'});return
            ctype=self.headers.get('Content-Type','')
            if 'multipart/form-data' not in ctype:self.sendj(400,{'error':'multipart required'});return
            raw=self.rfile.read(n); name='upload'; ctm=re.search(br'Content-Type:\s*([^;\r\n]+)',raw,re.I); ctype2=(ctm.group(1).decode(errors='ignore').strip() if ctm else 'application/octet-stream')
            mm=re.search(br'filename="([^"]+)"',raw)
            if mm:name=mm.group(1).decode(errors='ignore')
            body=raw.split(b'\r\n\r\n',1)[1].rsplit(b'\r\n--',1)[0] if b'\r\n\r\n' in raw else raw
            if len(body)>10*1024*1024:self.sendj(413,{'error':'file too large'});return
            fid=rid(d);f={'id':fid,'uploader_id':u['id'],'filename':name,'content_type':ctype2,'size':len(body),'created_at':now(),'data':body.hex()};d.setdefault('files',{})[fid]=f;save(d)
            out=dict(f);out.pop('data',None);self.sendj(201,{'file':out});return
        if p=='/api/workspaces':
            b=self.body();slug=b.get('slug','')
            if not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not b.get('name'):self.sendj(400,{'error':'invalid workspace'});return
            if any(x['slug']==slug for x in d['workspaces'].values()):self.sendj(409,{'error':'duplicate'});return
            wid=rid(d);w={'id':wid,'slug':slug,'name':b['name'],'owner_id':u['id'],'join_mode':'open'};d['workspaces'][wid]=w;d['members'][wid]={u['id']:'owner'}
            cid=rid(d);c={'id':cid,'workspace_id':wid,'name':'general','is_private':False,'is_dm':False,'topic':'','is_archived':False};d['channels'][cid]=c;d['members'][cid]={u['id']:'member'};save(d);self.sendj(201,{'workspace':w,'general_channel':c});return
        m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None);b=self.body()
            if not w:self.sendj(404,{'error':'not found'});return
            h=b.get('handle','').lstrip('@')
            if not re.fullmatch(r'[A-Za-z0-9_-]+',h):self.sendj(400,{'error':'invalid handle'});return
            gid=rid(d);g={'id':gid,'workspace_id':w['id'],'handle':h,'name':b.get('name',h),'member_user_ids':b.get('user_ids',[]),'creator_id':u['id']};d.setdefault('groups',{})[gid]=g;save(d);self.sendj(201,{'group':g});return
        m=re.match(r'/api/workspaces/([^/]+)/invitations$',p)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None);b=self.body()
            if not w:self.sendj(404,{'error':'not found'});return
            if d['members'].get(w['id'],{}).get(u['id']) not in ('owner','admin'):self.sendj(403,{'error':'forbidden'});return
            code=secrets.token_urlsafe(12);i={'code':code,'workspace_id':w['id'],'created_by':u['id'],'max_uses':b.get('max_uses',1),'uses':0,'invited_user_id':b.get('invited_user_id')};d.setdefault('invitations',{})[code]=i;save(d);self.sendj(201,{'invitation':i});return
        m=re.match(r'/api/workspaces/([^/]+)/channels$',p)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None);b=self.body()
            if not w:self.sendj(404,{'error':'not found'});return
            role=d['members'].get(w['id'],{}).get(u['id'])
            if not role or role=='guest':self.sendj(403,{'error':'forbidden'});return
            if b.get('is_private') and role not in ('owner','admin'):self.sendj(403,{'error':'forbidden'});return
            name=b.get('name','')
            if not re.fullmatch(r'[a-z0-9-]{1,32}',name):self.sendj(400,{'error':'invalid name'});return
            if any(x['workspace_id']==w['id'] and x['name']==name for x in d['channels'].values()):self.sendj(409,{'error':'duplicate'});return
            cid=rid(d);c={'id':cid,'workspace_id':w['id'],'name':name,'is_private':bool(b.get('is_private')),'is_dm':False,'topic':b.get('topic',''),'is_archived':False};d['channels'][cid]=c;d['members'][cid]={u['id']:'member'};save(d);self.sendj(201,{'channel':c});return
        m=re.match(r'/api/channels/([^/]+)/join$',p)
        if m and m.group(1) in d['channels']:
            cid=m.group(1);c=d['channels'][cid];w=d['workspaces'][c['workspace_id']]
            if c.get('is_private') and u['id'] not in d.get('members',{}).get(cid,{}):self.sendj(403,{'error':'private channel'});return
            if w.get('join_mode')=='invite_only' and u['id'] not in d.get('members',{}).get(w['id'],{}):self.sendj(403,{'error':'invite required'});return
            d['members'].setdefault(cid,{})[u['id']]='member';d['members'].setdefault(w['id'],{})[u['id']]='member';save(d);self.sendj(200,{'channel':c});return
        m=re.match(r'/api/channels/([^/]+)/(archive|unarchive)$',p)
        if m and m.group(1) in d['channels']:
            c=d['channels'][m.group(1)];w=d['workspaces'].get(c['workspace_id'])
            if not w or w['owner_id']!=u['id']:self.sendj(403,{'error':'forbidden'});return
            c['is_archived']=(m.group(2)=='archive');save(d);self.sendj(200,{'channel':c});return
        m=re.match(r'/api/channels/([^/]+)/leave$',p)
        if m and m.group(1) in d['channels']:
            d['members'].setdefault(m.group(1),{}).pop(u['id'],None);save(d);self.sendj(200,{'channel':d['channels'][m.group(1)]});return
        m=re.match(r'/api/channels/([^/]+)/messages$',p)
        if m:
            cid=m.group(1);b=self.body();c=d['channels'].get(cid)
            if not c:self.sendj(404,{'error':'not found'});return
            if c.get('is_archived'):self.sendj(423,{'error':'channel archived'});return
            if u['id'] not in d.get('members',{}).get(cid,{}):self.sendj(403,{'error':'not a member'});return
            for fid in b.get('file_ids',[]):
                f=d.get('files',{}).get(fid)
                if not f or f.get('uploader_id')!=u['id'] or any(fid in z.get('file_ids',[]) for z in d.get('messages',{}).values()):self.sendj(400,{'error':'invalid file attachment'});return
            body=str(b.get('body',''))
            if not body.strip():self.sendj(400,{'error':'empty message'});return
            if body.startswith('/') and not body.startswith('//'):
                cmd=body.split(' ',1)[0]; arg=body[len(cmd):].strip() if len(body)>len(cmd) else ''
                if cmd=='/topic':
                    if not arg:self.sendj(400,{'error':'topic required'});return
                    c['topic']=arg[:250];save(d);self.sendj(201,{'message':None,'channel':c});return
                if cmd in ('/archive','/unarchive'):
                    c['is_archived']=(cmd=='/archive');save(d);self.sendj(201,{'message':None,'channel':c});return
                if cmd=='/shrug': body=(arg+' ¯\\_(ツ)_/¯').strip()
                elif cmd=='/me':
                    if not arg:self.sendj(400,{'error':'text required'});return
                elif cmd not in ('/topic','/invite','/archive','/unarchive'):self.sendj(400,{'error':'unknown command'});return
            if body.startswith('//'):body=body[1:]
            mid=rid(d); seq=int(d.setdefault('events',{}).get(cid,0))+1; d['events'][cid]=seq
            names={x['username']:x['id'] for x in d['users'].values()}
            mentions=[v for k,v in names.items() if re.search(r'(?<![A-Za-z0-9_])@'+re.escape(k)+r'(?![A-Za-z0-9_])',body) and v!=u['id'] and v in d.get('members',{}).get(cid,{})]
            x={'id':mid,'channel_id':cid,'author_id':u['id'],'body':body,'parent_id':b.get('parent_id'),'created_at':now(),'edited_at':None,'deleted':False,'event_id':seq,'mentions':mentions}
            x['file_ids']=b.get('file_ids',[]);d['messages'][mid]=x;save(d);self.sendj(201,{'message':self.msg(d,x)});return
        m=re.match(r'/api/messages/([^/]+)/reactions$',p)
        if m and m.group(1) in d['messages']:
            b=self.body(); emoji=b.get('emoji','')
            if not emoji:self.sendj(400,{'error':'emoji required'});return
            r=d.setdefault('reactions',{}).setdefault(m.group(1),{})
            r.setdefault(emoji,[])
            if u['id'] not in r[emoji]:r[emoji].append(u['id'])
            out=[{'emoji':e,'count':len(ids),'user_ids':ids} for e,ids in r.items()]
            d['messages'][m.group(1)]['reactions']=out;save(d);self.sendj(200,{'reactions':out});return
        m=re.match(r'/api/messages/([^/]+)/pin$',p)
        if m and m.group(1) in d['messages']:
            x=d['messages'][m.group(1)]; d.setdefault('pins',{})[m.group(1)]={'message_id':m.group(1),'channel_id':x['channel_id'],'pinned_by':u['id'],'pinned_at':now()};save(d)
            self.sendj(200,{'pin':d['pins'][m.group(1)]});return
        if p=='/api/dms':
            b=self.body(); other=b.get('user_id')
            if other not in d['users']:self.sendj(404,{'error':'not found'});return
            key='dm:'+':'.join(sorted([u['id'],other]))
            for c in d['channels'].values():
                if c.get('dm_key')==key:self.sendj(200,{'channel_id':c['id']});return
            cid=rid(d);c={'id':cid,'workspace_id':'','name':'dm-'+other,'is_private':True,'is_dm':True,'topic':'','is_archived':False,'dm_key':key};d['channels'][cid]=c;d['members'][cid]={u['id']:'member',other:'member'};save(d);self.sendj(200,{'channel_id':cid});return
        m=re.match(r'/api/channels/([^/]+)/read$',p)
        if m and m.group(1) in d['channels']:
            key=u['id']+':'+m.group(1); old=d.setdefault('read_states',{}).get(key,{'channel_id':m.group(1),'last_read_event_id':0,'unread_count':0,'mention_count':0})
            val=self.body().get('last_read_event_id',old['last_read_event_id'])
            try: val=max(old['last_read_event_id'],int(val))
            except: self.sendj(400,{'error':'invalid event id'});return
            old['last_read_event_id']=val;old['unread_count']=0;d['read_states'][key]=old;save(d);self.sendj(200,{'read_state':old});return
        self.sendj(404,{'error':'not found'})
    def do_PATCH(self):
        d=load();u=self.auth(d)
        if not u:self.sendj(401,{'error':'unauthorized'});return
        p=self.reqpath();b=self.body()
        m=re.match(r'/api/workspaces/([^/]+)/members/([^/]+)$',p)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None);target=m.group(2);role=b.get('role')
            if not w:self.sendj(404,{'error':'not found'});return
            actor=d.get('members',{}).get(w['id'],{}).get(u['id']); target_role=d.get('members',{}).get(w['id'],{}).get(target)
            if actor not in ('owner','admin'):self.sendj(403,{'error':'forbidden'});return
            if role not in ('admin','member','guest'):self.sendj(400,{'error':'invalid role'});return
            if target not in d.get('users',{}):self.sendj(404,{'error':'not found'});return
            if target==w.get('owner_id') or (actor=='admin' and target_role=='admin'):self.sendj(403,{'error':'forbidden'});return
            d.setdefault('members',{}).setdefault(w['id'],{})[target]=role;save(d);self.sendj(200,{'member':{'user_id':target,'role':role}});return
        m=re.match(r'/api/workspaces/([^/]+)$',p)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:self.sendj(404,{'error':'not found'});return
            if d.get('members',{}).get(w['id'],{}).get(u['id']) not in ('owner','admin'):self.sendj(403,{'error':'forbidden'});return
            if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'):self.sendj(400,{'error':'invalid join_mode'});return
            w.update({k:b[k] for k in ('name','join_mode') if k in b});save(d);self.sendj(200,{'workspace':w});return
        if p=='/api/users/me':
            if 'timezone' in b and (not isinstance(b['timezone'],str) or b['timezone'] not in ('UTC','GMT','America/New_York','America/Los_Angeles','Europe/London','Asia/Tokyo')):self.sendj(400,{'error':'invalid timezone'});return
            for k in ['display_name','timezone','status_text','status_emoji']:
                if k in b and len(str(b[k]))>250:self.sendj(400,{'error':'field too long'});return
            u.update({k:b[k] for k in ['display_name','timezone','status_text','status_emoji'] if k in b});save(d);self.sendj(200,{'user':pub(u)});return
        m=re.match(r'/api/channels/([^/]+)$',p)
        if m and m.group(1) in d['channels']:
            c=d['channels'][m.group(1)]
            if 'topic' in b and len(str(b['topic']))>250:self.sendj(400,{'error':'topic too long'});return
            c.update({k:b[k] for k in ('topic',) if k in b});save(d);self.sendj(200,{'channel':c});return
        m=re.match(r'/api/messages/([^/]+)$',p)
        if m and m.group(1) in d['messages']:
            x=d['messages'][m.group(1)]
            if x.get('deleted'):self.sendj(409,{'error':'deleted message'});return
            if x['author_id']!=u['id']:self.sendj(403,{'error':'forbidden'});return
            if not b.get('body','').strip():self.sendj(400,{'error':'empty'});return
            x['body']=b['body'];x['edited_at']=now();save(d);self.sendj(200,{'message':self.msg(d,x)});return
        self.sendj(404,{'error':'not found'})
    def do_DELETE(self):
        d=load();u=self.auth(d);p=self.reqpath();m=re.match(r'/api/messages/([^/]+)$',p)
        if not u:self.sendj(401,{'error':'unauthorized'});return
        if m and m.group(1) in d['messages']:
            x=d['messages'][m.group(1)]
            if x['author_id']!=u['id']:self.sendj(403,{'error':'forbidden'});return
            x['deleted']=True;save(d);self.sendj(200,{'deleted':True});return
        m=re.match(r'/api/messages/([^/]+)/reactions/([^/]+)$',p)
        if m and m.group(1) in d.get('reactions',{}):
            r=d['reactions'][m.group(1)]; r.get(m.group(2),[])[:]
            if u['id'] in r.get(m.group(2),[]):r[m.group(2)].remove(u['id'])
            out=[{'emoji':e,'count':len(ids),'user_ids':ids} for e,ids in r.items() if ids];save(d);self.sendj(200,{'reactions':out});return
        m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None);handle=m.group(2)
            if w:
                for gid,g in list(d.get('groups',{}).items()):
                    if g.get('workspace_id')==w['id'] and g.get('handle')==handle:d['groups'].pop(gid,None)
            save(d);self.sendj(200,{'deleted':True});return
        m=re.match(r'/api/messages/([^/]+)/pin$',p)
        if m:
            d.get('pins',{}).pop(m.group(1),None);save(d);self.sendj(200,{'unpinned':True});return
        self.sendj(404,{'error':'not found'})
    def msg(self,d,x):
        y=dict(x);y.pop('deleted',None);y.pop('event_id',None);y['author']=pub(d['users'].get(x['author_id'],{}));y['files']=[{k:v for k,v in d.get('files',{}).get(fid,{}).items() if k!='data'} for fid in x.get('file_ids',[])];y['mentions']=x.get('mentions',[]);y['reactions']=[{'emoji':e,'count':len(ids),'user_ids':ids} for e,ids in d.get('reactions',{}).get(x['id'],{}).items() if ids];y['reply_count']=sum(1 for z in d['messages'].values() if z.get('parent_id')==x['id'] and not z.get('deleted'));return y
    def html(self):
        b=HTML.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
HTML='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>body{margin:0;font:14px Arial;color:#222}button{border:0;border-radius:4px;padding:9px 14px;color:#fff}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:28px}.row{padding:10px;border-bottom:1px solid #ddd}.hidden{display:none}input{padding:10px;margin:4px}</style></head><body><div class=app><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><button data-testid=new-channel-btn data-button-role=secondary>New channel</button><div data-testid=channel-list></div><div data-testid=channel-members-list></div><form data-testid=channel-add-member-form><input data-testid=channel-add-member-input><button data-testid=channel-add-member-submit data-button-role=primary>Add member</button></form><button data-testid=logout-btn data-button-role=danger>Logout</button><button data-testid=workspace-settings-btn data-button-role=secondary>Workspace settings</button><button data-testid=channel-settings-btn data-button-role=secondary>Channel settings</button><div data-testid=dms-list></div></aside><main class=main><section data-testid=empty-state-create-workspace><h2>Create your workspace</h2><form data-testid=workspace-create-form><input name=workspace_slug placeholder="workspace-slug"><input name=workspace_name placeholder="Workspace name"><button data-testid=workspace-general-submit data-button-role=primary>Create workspace</button></form><form data-testid=join-workspace-form><input name=join_slug placeholder="workspace slug"><button data-testid=join-workspace-submit data-button-role=primary>Join workspace</button><div data-testid=join-workspace-error></div></form></section><section id=auth-modal><form data-testid=auth-form><h1>Welcome</h1><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button data-testid=auth-submit data-button-role=primary>Sign in</button><button type=button data-testid=auth-toggle>Sign up</button><div id=auth-error></div></form></section><section id=chat class=hidden><h2 data-testid=channel-title># general</h2><div data-testid=channel-topic></div><button data-testid=open-thread-btn data-button-role=secondary>Thread</button><button data-testid=reaction-button data-button-role=secondary>React</button><div data-testid=emoji-picker class=hidden><button data-testid=emoji-option>👍</button></div><div data-testid=channel-topic></div><div data-testid=message-list></div><input data-testid=message-input><button data-testid=send-btn data-button-role=primary>Send</button><div id=create-channel-modal data-testid=create-channel-modal class=hidden><form data-testid=create-channel-form><input name=name><input type=checkbox data-testid=create-channel-private><button data-testid=create-channel-submit data-button-role=primary>Create</button><button type=button data-testid=create-channel-cancel data-button-role=secondary>Cancel</button></form></div><div id=workspace-settings-modal class=hidden data-testid=settings-pane-general><input data-testid=workspace-name-input><select data-testid=workspace-join-mode></select><button data-testid=workspace-general-submit data-button-role=primary>Save</button><button data-testid=workspace-settings-close data-button-role=secondary>Close</button></div><div id=channel-settings-modal class=hidden><h3 data-testid=channel-settings-title>Channel</h3><input data-testid=channel-topic-input><button data-testid=channel-topic-submit data-button-role=primary>Save</button><button data-testid=channel-settings-close data-button-role=secondary>Close</button><button data-testid=archive-channel-btn data-button-role=danger>Archive</button><button data-testid=unarchive-channel-btn data-button-role=secondary>Unarchive</button></div><div data-testid=thread-panel class=hidden><button data-testid=close-thread data-button-role=secondary>Close</button><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary>Reply</button></div></section></main></div><div data-testid=settings-tab-members></div><div data-testid=settings-tab-invitations></div><div data-testid=settings-tab-general></div><div data-testid=settings-pane-members></div><div data-testid=settings-pane-invitations></div><button data-testid=create-invitation-btn data-button-role=secondary>Create invitation</button><form id=create-invitation-form data-testid=create-invitation-form><button data-testid=create-invitation-submit data-button-role=primary>Invite</button></form><div data-testid=invitations-list></div><script>
let token=localStorage.getItem('huddle.token'),signup=false,channel=null;const $=x=>document.querySelector(x);async function api(p,o={}){o.headers={...(o.headers||{}),'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})};let r=await fetch('/api'+p,o);return [r.status,await r.json()]}function render(){if(token){$('#auth-modal').classList.add('hidden');$('#chat').classList.remove('hidden')}}async function login(e){e.preventDefault();let f=new FormData(e.target),p=Object.fromEntries(f);let [s,x]=await api(signup?'/auth/register':'/auth/login',{method:'POST',body:JSON.stringify(p)});if(s<300){token=x.token;localStorage.setItem('huddle.token',token);render();load()}else $('#auth-error').textContent=x.error||'Invalid input'}async function load(){let [s,x]=await api('/workspaces');if(x.workspaces&&x.workspaces[0]){$('[data-testid=empty-state-create-workspace]').classList.add('hidden');let w=x.workspaces[0];let z=await api('/workspaces/'+w.slug);channel=z[1].channels[0];$('#channel-list').innerHTML=z[1].channels.map(c=>'<div data-testid=channel-entry data-channel-id=\"'+c.id+'\" data-channel-name=\"'+c.name+'\"># '+c.name+'</div>').join('');loadmsg()}}async function loadmsg(){if(!channel)return;let x=await api('/channels/'+channel.id+'/messages');$('#message-list').innerHTML=x[1].messages.reverse().map(m=>'<div data-testid=message class=row><b>'+m.author.display_name+'</b> <span data-testid=message-body>'+m.body+'</span></div>').join('')} $('[data-testid=auth-form]').onsubmit=login;$('[data-testid=auth-toggle]').onclick=()=>{signup=!signup;$('[data-testid=auth-submit]').textContent=signup?'Sign up':'Sign in'};$('[data-testid=send-btn]').onclick=async()=>{let i=$('[data-testid=message-input]');if(i.value.trim()){await api('/channels/'+channel.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';loadmsg()}};$('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};$('[data-testid=workspace-create-form]').onsubmit=async e=>{e.preventDefault();let f=Object.fromEntries(new FormData(e.target));let r=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:f.workspace_slug,name:f.workspace_name})});if(r[0]<300)load();else document.querySelector('[data-testid=join-workspace-error]').textContent=r[1].error||'Unable to create workspace'};render();if(token)load();
</script></body></html>'''
def run():
    port=int(os.environ.get('PORT','8000'));ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__':run()
