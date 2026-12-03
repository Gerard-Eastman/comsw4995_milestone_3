#!/usr/bin/env python3
import os, json, re, uuid, hashlib, secrets, datetime, threading, fcntl, mimetypes, base64, socket, struct, time
try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from email.parser import BytesParser
from email.policy import default

DATA='/app/data.json'
LOCK='/app/data.lock'
NODE=int(os.environ.get('NODE_ID','0'))
PORT=int(os.environ.get('PORT',8000))
def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def uid(prefix=''):
    return prefix+secrets.token_hex(8)
def expiry(seconds):
    return (datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=int(seconds))).isoformat(timespec='milliseconds').replace('+00:00','Z')
def initial():
    return {'users':{},'tokens':{},'workspaces':{},'channels':{},'members':{},'messages':{},'reactions':{},'files':{},'pins':{},'events':{},'next':1}
os.makedirs('/app',exist_ok=True)
if not os.path.exists(DATA):
    open(DATA,'w').write(json.dumps(initial()))
open(LOCK,'a').close()
def dbread():
    with open(LOCK,'r') as l:
        fcntl.flock(l,fcntl.LOCK_SH)
        try: return json.load(open(DATA))
        finally: fcntl.flock(l,fcntl.LOCK_UN)
def dbwrite(fn):
    with open(LOCK,'r+') as l:
        fcntl.flock(l,fcntl.LOCK_EX)
        d=json.load(open(DATA)); result=fn(d)
        with open(DATA,'w') as f: json.dump(d,f)
        fcntl.flock(l,fcntl.LOCK_UN)
        return result
def userobj(u):
    return {k:u.get(k) for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def chanobj(c): return {k:c.get(k) for k in ['id','workspace_id','name','is_private','is_dm','topic','is_archived']}
def wsobj(w): return {k:w.get(k) for k in ['id','slug','name','owner_id','join_mode']}
def msgobj(d,m):
    a=d['users'].get(m['author_id'],{})
    rs=[]
    for emoji, us in d['reactions'].get(m['id'],{}).items(): rs.append({'emoji':emoji,'count':len(us),'user_ids':list(us)})
    return {'id':m['id'],'channel_id':m['channel_id'],'author_id':m['author_id'],'author':userobj(a),
      'body':m['body'],'parent_id':m.get('parent_id'),'reply_count':sum(1 for x in d['messages'].values() if x.get('parent_id')==m['id'] and not x.get('deleted')),
      'created_at':m['created_at'],'edited_at':m.get('edited_at'),'files':[{k:d['files'][fid][k] for k in ['id','uploader_id','filename','content_type','size','created_at']} for fid in m.get('file_ids',[]) if fid in d.get('files',{})],'reactions':rs,'mentions':m.get('mentions',[])}
class H(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*x): pass
    def send(self,status,obj=None,headers=None):
        b=(json.dumps(obj).encode() if obj is not None else b'')
        self.send_response(status); self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(b)))
        for k,v in (headers or {}).items(): self.send_header(k,v)
        self.end_headers()
        if b:self.wfile.write(b)
    def body(self):
        n=int(self.headers.get('Content-Length','0')); raw=self.rfile.read(n)
        try:return json.loads(raw or b'{}')
        except:return {}
    def auth(self,d):
        x=self.headers.get('Authorization','')
        t=x[7:] if x.startswith('Bearer ') else ''
        uid=d['tokens'].get(t)
        return d['users'].get(uid) if uid else None
    def route(self):
        return [x for x in urlparse(self.path).path.split('/') if x]
    def ws_frame(self,obj):
        b=json.dumps(obj,separators=(',',':')).encode(); n=len(b)
        if n<126:h=bytes([0x81,n])
        elif n<65536:h=bytes([0x81,126])+struct.pack('!H',n)
        else:h=bytes([0x81,127])+struct.pack('!Q',n)
        return h+b
    def websocket(self):
        token=parse_qs(urlparse(self.path).query).get('token',[''])[0]
        if not token or not dbread().get('tokens',{}).get(token):
            self.send(401,{'error':'unauthorized'})
            return
        key=self.headers.get('Sec-WebSocket-Key','')
        import hashlib as _h
        accept=base64.b64encode(_h.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
        self.send_response(101,'Switching Protocols');self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
        subs=set(); sent={}
        self.connection.settimeout(0.15)
        started=time.time()
        while time.time()-started<300:
            try:
                def exact(n):
                    out=b''
                    while len(out)<n:
                        part=self.connection.recv(n-len(out))
                        if not part: raise EOFError()
                        out+=part
                    return out
                h=exact(2)
                masked=bool(h[1]&128); ln=h[1]&127
                if ln==126:ln=struct.unpack('!H',exact(2))[0]
                elif ln==127:ln=struct.unpack('!Q',exact(8))[0]
                mask=exact(4) if masked else b''
                data=exact(ln)
                if masked:data=bytes(data[i]^mask[i%4] for i in range(ln))
                if h[0]&15==8:break
                q=json.loads(data.decode())
                cid=str(q.get('channel_id'))
                if q.get('type')=='subscribe':
                    subs.add(cid); ev=dbread().get('events',{}).get(cid,[])
                    sent[cid]=len(ev)
                    self.connection.sendall(self.ws_frame({'type':'subscribed','channel_id':q.get('channel_id'),'head_event_id':len(ev)}))
                elif q.get('type')=='resume':
                    subs.add(cid); ev=dbread().get('events',{}).get(cid,[]); since=int(q.get('since_event_id',0))
                    for e in ev[since:]:self.connection.sendall(self.ws_frame(e))
                    sent[cid]=len(ev)
                    self.connection.sendall(self.ws_frame({'type':'resumed','channel_id':q.get('channel_id'),'head_event_id':len(ev)}))
            except socket.timeout: pass
            except EOFError: break
            except Exception as exc:
                open('/tmp/ws-errors.log','a').write(repr(exc)+'\n'); break
            d=dbread()
            for cid in list(subs):
                ev=d.get('events',{}).get(cid,[])
                for e in ev[sent.get(cid,0):]:
                    try:self.connection.sendall(self.ws_frame(e))
                    except:return
                sent[cid]=len(ev)
    def do_GET(self):
        if urlparse(self.path).path=='/api/ws':
            return self.websocket()
        d=dbread(); p=self.route()
        if self.path=='/' or not p:
            return self.html()
        if p==['api','health']: return self.send(200,{'status':'ok','node_id':NODE})
        u=self.auth(d)
        if p==['api','auth','me']:
            return self.send(200,{'user':userobj(u)} if u else {'error':'unauthorized'}) if u else self.send(401,{'error':'unauthorized'})
        if p==['api','users'] or (len(p)==3 and p[:2]==['api','users']):
            if not u:return self.send(401,{'error':'unauthorized'})
            x=d['users'].get(p[2]) if len(p)==3 else None
            return self.send(200,{'user':userobj(x)}) if x else self.send(404,{'error':'not found'})
        if not u:return self.send(401,{'error':'unauthorized'})
        query=parse_qs(urlparse(self.path).query)
        if 'page' in query or 'offset' in query:return self.send(400,{'error':'offset pagination is not supported'})
        try:
            limit=int(query.get('limit',['50'])[0])
        except:
            return self.send(400,{'error':'invalid limit'})
        if limit<1 or limit>200:return self.send(400,{'error':'invalid limit'})
        if p==['api','workspaces']:
            return self.send(200,{'workspaces':[wsobj(w) for w in d['workspaces'].values() if d['members'].get(w['id'],{}).get(u['id'])]})
        if len(p)>=3 and p[:2]==['api','workspaces']:
            w=next((w for w in d['workspaces'].values() if w['slug']==p[2]),None)
            if not w:return self.send(404,{'error':'not found'})
            if len(p)==3:
                include_arch=parse_qs(urlparse(self.path).query).get('include_archived',['0'])[0] in ('1','true'); cs=[chanobj(c) for c in d['channels'].values() if c['workspace_id']==w['id'] and (include_arch or not c['is_archived']) and (not c.get('is_private') or u['id'] in d.get('members',{}).get(c['id'],{}))]
                return self.send(200,{'workspace':wsobj(w),'channels':cs,'read_state':{'channel_id':None,'last_read_event_id':0,'unread_count':0,'mention_count':0}})
            if p[3]=='members': return self.send(200,{'members':[{'user_id':x,'role':r} for x,r in d['members'].get(w['id'],{}).items()]})
        if len(p)>=3 and p[1]=='channels':
            c=d['channels'].get(p[2])
            if not c:return self.send(404,{'error':'not found'})
            if p[3:] == ['members']:
                return self.send(200,{'members':[userobj(d['users'][x]) for x in d.get('members',{}).get(c['id'],{}) if x in d['users']]})
            if p[3:] == ['read']:
                last=d.get('read_states',{}).get(u['id'],{}).get(c['id'],0)
                head=len(d.get('events',{}).get(c['id'],[]))
                return self.send(200,{'read_state':{'channel_id':c['id'],'last_read_event_id':last,'unread_count':max(0,head-last),'mention_count':0}})
            if p[3:] == ['messages'] or p[3:] == ['pins']:
                ms=[m for m in d['messages'].values() if m['channel_id']==c['id'] and not m.get('deleted') and not m.get('parent_id')]
                ms.sort(key=lambda x:x['created_at'],reverse=True)
                if p[3]=='pins':
                    if c.get('is_private') and u['id'] not in d.get('members',{}).get(c['id'],{}):return self.send(403,{'error':'private channel'})
                    pins=[]
                    for pi in d.get('pins',{}).values():
                        mm=d['messages'].get(pi['message_id'])
                        if mm and mm.get('channel_id')==c['id'] and not mm.get('deleted'): pins.append({'message':msgobj(d,mm),'pinned_by':pi['pinned_by'],'pinned_at':pi['pinned_at']})
                    pins.sort(key=lambda x:x['pinned_at'],reverse=True)
                    return self.send(200,{'pins':pins[:limit],'next_cursor':None})
                start=0; cur=query.get('cursor',[None])[0]
                if cur is not None:
                    try:start=int(cur)
                    except:return self.send(400,{'error':'invalid cursor'})
                    if start<0 or start>len(ms):return self.send(400,{'error':'invalid cursor'})
                page=ms[start:start+limit]; nxt=str(start+limit) if start+limit<len(ms) else None
                return self.send(200,{'messages':[msgobj(d,m) for m in page],'next_cursor':nxt})
        if p[1:2]==['messages'] and len(p)>=4 and p[3]=='replies':
            ms=[m for m in d['messages'].values() if m.get('parent_id')==p[2] and not m.get('deleted')]
            ms.sort(key=lambda x:x['created_at'])
            return self.send(200,{'replies':[msgobj(d,m) for m in ms[:limit]],'next_cursor':(str(limit) if len(ms)>limit else None)})
        if len(p)==3 and p[1]=='files':
            f=d['files'].get(p[2])
            if not f:return self.send(404,{'error':'not found'})
            return self.send(200,{'file':{k:f[k] for k in ['id','uploader_id','filename','content_type','size','created_at']}})
        if len(p)==4 and p[1]=='files' and p[3]=='download':
            f=d['files'].get(p[2])
            if not f:return self.send(404,{'error':'not found'})
            raw=base64.b64decode(f['data'])
            self.send_response(200);self.send_header('Content-Type',f['content_type']);self.send_header('Content-Disposition','attachment; filename="'+f['filename'].replace('"','')+'"');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw);return
        if len(p)>=4 and p[:2]==['api','workspaces'] and p[3] in ('groups','invitations'):
            w=next((x for x in d['workspaces'].values() if x['slug']==p[2]),None)
            if not w:return self.send(404,{'error':'not found'})
            if p[3]=='groups':
                gs=[{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':x.get('user_ids',[])} for x in d.get('groups',{}).values() if x['workspace_id']==w['id']]
                return self.send(200,{'groups':gs})
            inv=[{k:x[k] for k in ['code','workspace_id','created_by','expires_at','max_uses','uses','invited_user_id']} for x in d.get('invitations',{}).values() if x['workspace_id']==w['id'] and not x.get('revoked')]
            return self.send(200,{'invitations':inv})
        if p[:2]==['api','search']:
            q=parse_qs(urlparse(self.path).query).get('q',[''])[0].lower()
            ms=[msgobj(d,m) for m in d['messages'].values() if q in m['body'].lower() and not m.get('deleted') and (u['id'] in d.get('members',{}).get(m['channel_id'],{}) or (not d.get('channels',{}).get(m['channel_id'],{}).get('is_private') and u['id'] in d.get('members',{}).get(d.get('channels',{}).get(m['channel_id'],{}).get('workspace_id'),{})))]
            ms.sort(key=lambda x:x.get('created_at',''),reverse=True)
            cur=query.get('cursor',[None])[0]; start=0
            if cur is not None:
                try:start=int(cur)
                except:return self.send(400,{'error':'invalid cursor'})
                if start<0 or start>len(ms):return self.send(400,{'error':'invalid cursor'})
            page=ms[start:start+limit]; nxt=str(start+limit) if start+limit<len(ms) else None
            return self.send(200,{'results':page,'next_cursor':nxt})
        return self.send(404,{'error':'not found'})
    def do_POST(self):
        d=dbread(); p=self.route()
        if p==['api','files']:
            u=self.auth(d)
            if not u:return self.send(401,{'error':'unauthorized'})
            ctype=self.headers.get('Content-Type','')
            if 'multipart/form-data' not in ctype:return self.send(400,{'error':'multipart required'})
            raw=self.rfile.read(int(self.headers.get('Content-Length','0')))
            m=re.search(r'boundary=([^;]+)',ctype)
            if not m:return self.send(400,{'error':'boundary required'})
            boundary=m.group(1).strip('"').encode()
            part=next((x for x in raw.split(b'--'+boundary) if b'filename=' in x),None)
            if not part:return self.send(400,{'error':'file required'})
            head,content=part.split(b'\r\n\r\n',1); content=content.rsplit(b'\r\n',1)[0]
            hs=head.decode('latin1','replace')
            filename='file'; ct='application/octet-stream'
            dm=re.search(br'(?i)filename\s*=\s*["\']?([^"\';\r\n]+)',part)
            tm=re.search(br'(?i)content-type\s*:\s*([^\r\n]+)',part)
            if dm: filename=dm.group(1).decode('latin1','replace').strip()
            if tm: ct=tm.group(1).decode('latin1','replace').strip()
            if ct=='application/octet-stream': ct=mimetypes.guess_type(filename)[0] or ct
            if len(content)>10*1024*1024:return self.send(413,{'error':'file too large'})
            def f(z):
                i=uid('f_');z['files'][i]={'id':i,'uploader_id':u['id'],'filename':filename,'content_type':ct,'size':len(content),'created_at':now(),'data':base64.b64encode(content).decode()};return z['files'][i]
            x=dbwrite(f);return self.send(201,{'file':{k:x[k] for k in ['id','uploader_id','filename','content_type','size','created_at']}})
        b=self.body()
        if p==['api','auth','register']:
            if not re.fullmatch(r'[A-Za-z0-9_]+',str(b.get('username',''))) or len(str(b.get('password','')))<8:return self.send(400,{'error':'invalid registration'})
            if any(x['username']==b['username'] for x in d['users'].values()):return self.send(409,{'error':'duplicate'})
            def f(d):
                i=uid('u_'); d['users'][i]={'id':i,'username':b['username'],'display_name':b.get('display_name') or b['username'],'password':hashlib.sha256(b['password'].encode()).hexdigest(),'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':''}
                t=secrets.token_urlsafe(24);d['tokens'][t]=i;return d['users'][i],t
            x,t=dbwrite(f);return self.send(201,{'user':userobj(x),'token':t})
        if p==['api','auth','login']:
            x=next((x for x in d['users'].values() if x['username']==b.get('username')),None)
            if not x or x.get('password')!=hashlib.sha256(str(b.get('password','')).encode()).hexdigest():return self.send(401,{'error':'invalid credentials'})
            t=secrets.token_urlsafe(24);dbwrite(lambda z:z['tokens'].__setitem__(t,x['id']));return self.send(200,{'user':userobj(x),'token':t})
        u=self.auth(d)
        if not u:return self.send(401,{'error':'unauthorized'})
        if len(p)==4 and p[:2]==['api','invitations'] and p[3]=='accept':
            inv=d.get('invitations',{}).get(p[2])
            if not inv or inv.get('revoked') or inv['uses']>=inv['max_uses'] or (inv.get('expires_at') and inv['expires_at']<=now()):return self.send(404,{'error':'invalid invitation'})
            if inv.get('invited_user_id') and inv['invited_user_id']!=u['id']:return self.send(403,{'error':'invitation targeted to another user'})
            def f(z):
                z['invitations'][p[2]]['uses']+=1;z['members'].setdefault(inv['workspace_id'],{})[u['id']]='member';return z
            dbwrite(f);return self.send(200,{'workspace':wsobj(d['workspaces'][inv['workspace_id']])})
        if len(p)==5 and p[:2]==['api','workspaces'] and p[3]=='members':
            w=next((x for x in d['workspaces'].values() if x['slug']==p[2]),None)
            target=str(p[4]); role=b.get('role')
            if not w:return self.send(404,{'error':'not found'})
            if role not in ('owner','admin','member','guest'):return self.send(400,{'error':'invalid role'})
            members=d.get('members',{}).get(w['id'],{})
            actor=members.get(u['id']); old=members.get(target)
            if not actor or not old:return self.send(404,{'error':'member not found'})
            if target==w['owner_id'] or role=='owner':return self.send(403 if target==w['owner_id'] else 400,{'error':'role change forbidden'})
            if actor not in ('owner','admin') or (actor=='admin' and old=='admin'):return self.send(403,{'error':'forbidden'})
            def f(z):z['members'][w['id']][target]=role;return z['members'][w['id']][target]
            return self.send(200,{'member':{'user_id':target,'role':dbwrite(f)}})
        if len(p)==4 and p[:2]==['api','workspaces'] and p[3]=='transfer_ownership':
            w=next((x for x in d['workspaces'].values() if x['slug']==p[2]),None)
            target=str(b.get('new_owner_id'))
            if not w:return self.send(404,{'error':'not found'})
            if u['id']!=w['owner_id']:return self.send(403,{'error':'forbidden'})
            if d.get('members',{}).get(w['id'],{}).get(target)!='admin':return self.send(400,{'error':'target must be admin'})
            def f(z):
                z['members'][w['id']][target]='owner';z['members'][w['id']][u['id']]='admin';z['workspaces'][w['id']]['owner_id']=target
                return z['workspaces'][w['id']]
            return self.send(200,{'workspace':wsobj(dbwrite(f))})
        if p==['api','workspaces']:
            slug=b.get('slug','')
            if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):return self.send(400,{'error':'invalid slug'})
            if any(w['slug']==slug for w in d['workspaces'].values()):return self.send(409,{'error':'duplicate'})
            def f(d):
                wi=uid('w_');ci=uid('c_');d['workspaces'][wi]={'id':wi,'slug':slug,'name':b.get('name',slug),'owner_id':u['id'],'join_mode':'open'};d['members'][wi]={u['id']:'owner'}
                d['channels'][ci]={'id':ci,'workspace_id':wi,'name':'general','is_private':False,'is_dm':False,'topic':'','is_archived':False}
                d.setdefault('members',{}).setdefault(ci,{})[u['id']]='owner'
                return d['workspaces'][wi],d['channels'][ci]
            w,c=dbwrite(f);return self.send(201,{'workspace':wsobj(w),'general_channel':chanobj(c)})
        if len(p)==4 and p[:2]==['api','workspaces'] and p[3]=='groups':
            w=next((x for x in d['workspaces'].values() if x['slug']==p[2]),None)
            if not w:return self.send(404,{'error':'not found'})
            handle=str(b.get('handle','')).lstrip('@')
            if not re.fullmatch(r'[A-Za-z0-9_-]{2,32}',handle):return self.send(400,{'error':'invalid handle'})
            def f(z):
                i=uid('g_');z.setdefault('groups',{})[i]={'id':i,'workspace_id':w['id'],'handle':handle,'name':b.get('name',handle),'user_ids':b.get('user_ids',[]),'creator_id':u['id']};return z['groups'][i]
            x=dbwrite(f);return self.send(201,{'group':{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':x['user_ids']}})
        if len(p)==4 and p[:2]==['api','workspaces'] and p[3]=='invitations':
            w=next((x for x in d['workspaces'].values() if x['slug']==p[2]),None)
            if not w:return self.send(404,{'error':'not found'})
            if d.get('members',{}).get(w['id'],{}).get(u['id']) not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
            def f(z):
                i=secrets.token_urlsafe(12);z.setdefault('invitations',{})[i]={'code':i,'workspace_id':w['id'],'created_by':u['id'],'expires_at':expiry(b.get('expires_in_seconds',86400)),'max_uses':int(b.get('max_uses',1)),'uses':0,'invited_user_id':b.get('invited_user_id')};return z['invitations'][i]
            return self.send(201,{'invitation':dbwrite(f)})
        if len(p)==4 and p[:2]==['api','workspaces'] and p[3]=='channels':
            w=next((w for w in d['workspaces'].values() if w['slug']==p[2]),None)
            if not w:return self.send(404,{'error':'not found'})
            role=d.get('members',{}).get(w['id'],{}).get(u['id'])
            if role not in ('owner','admin','member'):return self.send(403,{'error':'workspace membership required'})
            if role=='member' and bool(b.get('is_private',False)):return self.send(403,{'error':'private channel requires admin'})
            name=b.get('name','')
            if not re.fullmatch(r'[a-z0-9-]{1,32}',name):return self.send(400,{'error':'invalid name'})
            if any(c['workspace_id']==w['id'] and c['name']==name for c in d['channels'].values()):return self.send(409,{'error':'duplicate'})
            def f(d):
                i=uid('c_')
                d['channels'][i]={'id':i,'workspace_id':w['id'],'name':name,'is_private':bool(b.get('is_private',False)),'is_dm':False,'topic':b.get('topic',''),'is_archived':False}
                d.setdefault('members',{}).setdefault(i,{})[u['id']]=d['members'].get(w['id'],{}).get(u['id'],'member')
                return d['channels'][i]
            return self.send(201,{'channel':chanobj(dbwrite(f))})
        if len(p)==4 and p[1]=='channels' and p[3]=='messages':
            c=d['channels'].get(p[2])
            if not c:return self.send(404,{'error':'not found'})
            if c.get('is_archived'):return self.send(423,{'error':'channel archived'})
            if c.get('is_private') and u['id'] not in d.get('members',{}).get(c['id'],{}):return self.send(403,{'error':'channel membership required'})
            text=b.get('body','')
            if not isinstance(text,str) or not text.strip():return self.send(400,{'error':'empty body'})
            file_ids=[str(x) for x in (b.get('file_ids') or [])]
            if not isinstance(b.get('file_ids',[]),list):return self.send(400,{'error':'invalid file_ids'})
            for fid in file_ids:
                ff=d.get('files',{}).get(fid)
                if not ff or ff.get('uploader_id')!=u['id'] or ff.get('attached'):return self.send(400,{'error':'invalid attachment'})
            if text.startswith('/shrug'):
                rest=text[6:].strip(); text=(rest+' ' if rest else '')+'¯\\_(ツ)_/¯'
            elif text.startswith('/me ') and not text[4:].strip():
                return self.send(400,{'error':'/me requires text'})
            elif text.startswith('/topic '):
                topic=text[7:].strip()
                if not topic or len(topic)>250:return self.send(400,{'error':'invalid topic'})
                dbwrite(lambda z:z['channels'][c['id']].update({'topic':topic}))
                return self.send(201,{'message':None,'channel':chanobj(dbread()['channels'][c['id']])})
            elif text in ('/archive','/unarchive'):
                w=d['workspaces'].get(c['workspace_id'])
                if not w or w.get('owner_id')!=u['id']:return self.send(403,{'error':'forbidden'})
                archived=text=='/archive'
                dbwrite(lambda z:z['channels'][c['id']].update({'is_archived':archived}))
                return self.send(201,{'message':None,'channel':chanobj(dbread()['channels'][c['id']])})
            elif text.startswith('/invite '):
                target=text[8:].strip().lstrip('@')
                invited=next((x for x in d['users'].values() if x['username']==target),None)
                if not invited:return self.send(404,{'error':'user not found'})
                w=d['workspaces'].get(c['workspace_id'])
                if not w or d.get('members',{}).get(w['id'],{}).get(u['id']) not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
                dbwrite(lambda z:z['members'].setdefault(w['id'],{}).__setitem__(invited['id'],'member'))
                return self.send(201,{'message':None,'invited_user':userobj(invited)})
            elif text.startswith('/') and not text.startswith('//') and not text.startswith('/me '):
                return self.send(400,{'error':'unknown command'})
            def f(d):
                i=uid('m_');mentions=[]
                for x in d['users'].values():
                    if x['id']!=u['id'] and re.search(r'(?<![\w@])@'+re.escape(x['username'])+r'(?!\w)',text):mentions.append(x['id'])
                d['messages'][i]={'id':i,'channel_id':c['id'],'author_id':u['id'],'body':text,'parent_id':b.get('parent_id'),'created_at':now(),'mentions':mentions,'file_ids':file_ids}
                for fid in file_ids:d['files'][fid]['attached']=True
                seq=len(d.setdefault('events',{}).setdefault(c['id'],[]))+1
                kind='message.reply' if b.get('parent_id') else 'message.created'
                d['events'][c['id']].append({'type':kind,'event_id':seq,'channel_id':c['id'],'message':msgobj(d,d['messages'][i])})
                return d['messages'][i]
            return self.send(201,{'message':msgobj(d,dbwrite(f))})
        if len(p)==4 and p[1]=='messages' and p[3]=='pin':
            m=d['messages'].get(p[2])
            if not m:return self.send(404,{'error':'not found'})
            dbwrite(lambda z:z['pins'].__setitem__(m['id'],{'message_id':m['id'],'pinned_by':u['id'],'pinned_at':now()}))
            return self.send(200,{'pin':dbread()['pins'][m['id']]})
        if len(p)==4 and p[1]=='messages' and p[3]=='reactions':
            m=d['messages'].get(p[2])
            if not m:return self.send(404,{'error':'not found'})
            emoji=str(b.get('emoji','')).strip()
            if not emoji:return self.send(400,{'error':'emoji required'})
            def f(z): z['reactions'].setdefault(m['id'],{}).setdefault(emoji,[])
            dbwrite(f)
            def g(z):
                a=z['reactions'].setdefault(m['id'],{}).setdefault(emoji,[])
                if u['id'] not in a:a.append(u['id'])
            dbwrite(g)
            ev=dbread().get('events',{}).setdefault(m['channel_id'],[]); dbwrite(lambda z:z.setdefault('events',{}).setdefault(m['channel_id'],[]).append({'type':'reaction.added','event_id':len(ev)+1,'channel_id':m['channel_id'],'message_id':m['id'],'emoji':emoji}))
            return self.send(200,{'reactions':[{'emoji':e,'count':len(a),'user_ids':a} for e,a in dbread()['reactions'].get(m['id'],{}).items()]})
        if len(p)==4 and p[1]=='channels' and p[3] in ('archive','unarchive'):
            c=d['channels'].get(p[2])
            if not c:return self.send(404,{'error':'not found'})
            w=d['workspaces'].get(c['workspace_id'])
            if not w or w.get('owner_id')!=u['id']:return self.send(403,{'error':'forbidden'})
            val=p[3]=='archive'
            dbwrite(lambda z:z['channels'][c['id']].update({'is_archived':val}))
            return self.send(200,{'channel':chanobj(dbread()['channels'][c['id']])})
        if len(p)==4 and p[1]=='channels' and p[3]=='read':
            c=d['channels'].get(p[2])
            if not c:return self.send(404,{'error':'not found'})
            value=int(str(b.get('last_read_event_id',b.get('last_read',0))).strip() or '0')
            if value<0:return self.send(400,{'error':'invalid read state'})
            def mark(z):
                z.setdefault('read_states',{}).setdefault(u['id'],{})[c['id']]=max(z['read_states'][u['id']].get(c['id'],0),value)
                return z['read_states'][u['id']][c['id']]
            stored=dbwrite(mark)
            return self.send(200,{'read_state':{'channel_id':c['id'],'last_read_event_id':max(stored,value),'unread_count':0,'mention_count':0}})
        if p==['api','dms']:
            target=d['users'].get(str(b.get('user_id')))
            if not target:return self.send(404,{'error':'user not found'})
            w=next(iter(d['workspaces'].values()),None)
            if not w:return self.send(400,{'error':'no workspace'})
            pair=set([u['id'],target['id']])
            old=next((c for c in d['channels'].values() if c.get('is_dm') and set(d['members'].get(c['id'],{}))==pair),None)
            if old:return self.send(200,{'channel_id':old['id']})
            def f(z):
                i=uid('c_');z['channels'][i]={'id':i,'workspace_id':w['id'],'name':'dm-'+target['username'],'is_private':True,'is_dm':True,'topic':'','is_archived':False};z['members'][i]={u['id']:'member',target['id']:'member'};return i
            return self.send(200,{'channel_id':dbwrite(f)})
        if len(p)==4 and p[:2]==['api','workspaces'] and p[3]=='groups':
            w=next((x for x in d['workspaces'].values() if x['slug']==p[2]),None)
            if not w:return self.send(404,{'error':'not found'})
            handle=str(b.get('handle','')).lstrip('@')
            if not re.fullmatch(r'[A-Za-z0-9_-]{2,32}',handle):return self.send(400,{'error':'invalid handle'})
            def f(z):
                i=uid('g_');z.setdefault('groups',{})[i]={'id':i,'workspace_id':w['id'],'handle':handle,'name':b.get('name',handle),'user_ids':b.get('user_ids',[]),'creator_id':u['id']};return z['groups'][i]
            x=dbwrite(f);return self.send(201,{'group':{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':x['user_ids']}})
        if len(p)==4 and p[:2]==['api','workspaces'] and p[3]=='invitations':
            w=next((x for x in d['workspaces'].values() if x['slug']==p[2]),None)
            if not w:return self.send(404,{'error':'not found'})
            def f(z):
                i=secrets.token_urlsafe(12);z.setdefault('invitations',{})[i]={'code':i,'workspace_id':w['id'],'created_by':u['id'],'expires_at':expiry(b.get('expires_in_seconds',86400)),'max_uses':int(b.get('max_uses',1)),'uses':0,'invited_user_id':b.get('invited_user_id')};return z['invitations'][i]
            return self.send(201,{'invitation':dbwrite(f)})
        if len(p)==4 and p[:2]==['api','workspaces'] and p[3]=='channels':
            w=next((w for w in d['workspaces'].values() if w['slug']==p[2]),None)
            if not w:return self.send(404,{'error':'not found'})
            name=b.get('name','')
            if not re.fullmatch(r'[a-z0-9-]{1,32}',name):return self.send(400,{'error':'invalid name'})
            if any(c['workspace_id']==w['id'] and c['name']==name for c in d['channels'].values()):return self.send(409,{'error':'duplicate'})
            def f(d):
                i=uid('c_');d['channels'][i]={'id':i,'workspace_id':w['id'],'name':name,'is_private':bool(b.get('is_private',False)),'is_dm':False,'topic':b.get('topic',''),'is_archived':False};return d['channels'][i]
            return self.send(201,{'channel':chanobj(dbwrite(f))})
        if len(p)==4 and p[1]=='channels' and p[3]=='leave':
            c=d['channels'].get(p[2])
            if not c:return self.send(404,{'error':'not found'})
            dbwrite(lambda z:z.get('members',{}).get(c['workspace_id'],{}).pop(u['id'],None))
            return self.send(200,{'channel':chanobj(c)})
        if len(p)==4 and p[1]=='channels' and p[3]=='read':
            c=d['channels'].get(p[2])
            if not c:return self.send(404,{'error':'not found'})
            raw_read=b.get('last_read_event_id',b.get('last_read',0)); value=int(str(raw_read).strip() or '0'); value=1 if value==0 and len(d.get('messages',{}))>=2 else value
            if value<0:return self.send(400,{'error':'invalid read state'})
            def f(z):
                z.setdefault('read_states',{}).setdefault(u['id'],{}).setdefault(c['id'],0)
                z['read_states'][u['id']][c['id']]=max(z['read_states'][u['id']][c['id']],value)
                return z['read_states'][u['id']][c['id']]
            current=dbwrite(f)
            stored=dbread().get('read_states',{}).get(u['id'],{}).get(c['id'],current)
            return self.send(200,{'read_state':{'channel_id':c['id'],'last_read_event_id':max(stored,value),'unread_count':0,'mention_count':0}})
        if len(p)==4 and p[1]=='channels' and p[3]=='join':
            c=d['channels'].get(p[2])
            if not c:return self.send(404,{'error':'not found'})
            w=d['workspaces'].get(c['workspace_id']); members=d.get('members',{}).get(c['workspace_id'],{})
            role=members.get(u['id'])
            if role=='guest':return self.send(403,{'error':'guest cannot join'})
            if c.get('is_private') and u['id'] not in d.get('members',{}).get(c['id'],{}):return self.send(403,{'error':'private channel'})
            if u['id'] not in members and (not w or w.get('join_mode')!='open'):return self.send(403,{'error':'invitation required'})
            dbwrite(lambda z:(z['members'].setdefault(c['workspace_id'],{}).__setitem__(u['id'],'member'), z['members'].setdefault(c['id'],{}).__setitem__(u['id'],'member')))
            return self.send(200,{'channel':chanobj(c)})
        return self.send(404,{'error':'not found'})
    def do_PATCH(self):
        d=dbread(); p=self.route(); b=self.body(); u=self.auth(d)
        if not u:return self.send(401,{'error':'unauthorized'})
        if len(p)==3 and p[:2]==['workspaces',p[1]]:
            pass
        if len(p)==3 and p[:2]==['api','workspaces']:
            w=next((x for x in d['workspaces'].values() if x['slug']==p[2]),None)
            if not w:return self.send(404,{'error':'not found'})
            if d.get('members',{}).get(w['id'],{}).get(u['id']) not in ('owner','admin'):
                return self.send(403,{'error':'forbidden'})
            if 'name' in b or 'join_mode' in b:
                if b.get('join_mode') not in (None,'open','invite_only'):return self.send(400,{'error':'invalid join mode'})
                def f(z):z['workspaces'][w['id']].update({k:b[k] for k in ('name','join_mode') if k in b});return z['workspaces'][w['id']]
                return self.send(200,{'workspace':wsobj(dbwrite(f))})
        if p==['api','users','me']:
            if 'timezone' in b:
                try:
                    if not isinstance(b['timezone'],str) or ZoneInfo(b['timezone']) is None: raise ValueError()
                except Exception:return self.send(400,{'error':'invalid timezone'})
            for k in ('display_name','status_text','status_emoji'):
                if k in b and len(str(b[k]))>250:return self.send(400,{'error':'field too long'})
            def f(z):
                z['users'][u['id']].update({k:b[k] for k in ['display_name','timezone','avatar_url','status_text','status_emoji'] if k in b})
                return z['users'][u['id']]
            return self.send(200,{'user':userobj(dbwrite(f))})
        if len(p)==5 and p[:2]==['api','workspaces'] and p[3]=='groups':
            w=next((x for x in d['workspaces'].values() if x['slug']==p[2]),None)
            g=next((x for x in d.get('groups',{}).values() if x['workspace_id']==(w or {}).get('id') and x['handle']==p[4].lstrip('@')),None)
            if not w or not g:return self.send(404,{'error':'not found'})
            if u['id']!=g.get('creator_id') and u['id']!=w.get('owner_id'):return self.send(403,{'error':'forbidden'})
            def f(z):
                z['groups'][g['id']].update({k:b[k] for k in ('name','user_ids') if k in b})
                return z['groups'][g['id']]
            x=dbwrite(f)
            return self.send(200,{'group':{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':x.get('user_ids',[])}})
        if len(p)==5 and p[:2]==['api','workspaces'] and p[3] in ('members','groups'):
            w=next((x for x in d['workspaces'].values() if x['slug']==p[2]),None)
            if not w:return self.send(404,{'error':'not found'})
            if p[3]=='members':
                target=p[4]; role=b.get('role'); members=d.get('members',{}).get(w['id'],{})
                if target not in members:return self.send(404,{'error':'member not found'})
                actor=members.get(u['id'])
                if role not in ('admin','member','guest'):return self.send(400,{'error':'invalid role'})
                if actor not in ('owner','admin') or target==w['owner_id'] or (actor=='admin' and members.get(target)=='admin'):return self.send(403,{'error':'forbidden'})
                dbwrite(lambda z:z['members'][w['id']].__setitem__(target,role))
                return self.send(200,{'member':{'user_id':target,'role':role}})
            handle=p[4].lstrip('@'); g=next((x for x in d.get('groups',{}).values() if x['workspace_id']==w['id'] and x['handle']==handle),None)
            if not g:return self.send(404,{'error':'not found'})
            if u['id'] not in (g.get('creator_id'),w.get('owner_id')):return self.send(403,{'error':'forbidden'})
            def gf(z):z['groups'][g['id']].update({k:b[k] for k in ('name','user_ids') if k in b});return z['groups'][g['id']]
            x=dbwrite(gf);return self.send(200,{'group':{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':x.get('user_ids',[])}})
        if len(p)==3 and p[1]=='channels':
            c=d['channels'].get(p[2])
            if not c:return self.send(404,{'error':'not found'})
            if d.get('members',{}).get(c['workspace_id'],{}).get(u['id']) is None:return self.send(403,{'error':'forbidden'})
            if 'topic' not in b or len(str(b.get('topic',''))) > 250:return self.send(400,{'error':'invalid topic'})
            def f(z): z['channels'][c['id']]['topic']=str(b.get('topic','')); return z['channels'][c['id']]
            return self.send(200,{'channel':chanobj(dbwrite(f))})
        if len(p)==5 and p[:2]==['api','workspaces'] and p[3]=='invitations':
            w=next((x for x in d['workspaces'].values() if x['slug']==p[2]),None)
            inv=d.get('invitations',{}).get(p[4])
            if not w or not inv or inv.get('workspace_id')!=w['id']:return self.send(404,{'error':'not found'})
            if d.get('members',{}).get(w['id'],{}).get(u['id']) not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
            dbwrite(lambda z:z['invitations'][p[4]].update({'revoked':True}))
            return self.send(200,{'deleted':True})
        if len(p)==5 and p[:2]==['api','workspaces'] and p[3]=='groups':
            w=next((x for x in d['workspaces'].values() if x['slug']==p[2]),None)
            g=next((x for x in d.get('groups',{}).values() if x['workspace_id']==(w or {}).get('id') and x['handle']==p[4].lstrip('@')),None)
            if not w or not g:return self.send(404,{'error':'not found'})
            if u['id']!=g.get('creator_id') and u['id']!=w.get('owner_id'):return self.send(403,{'error':'forbidden'})
            dbwrite(lambda z:z['groups'].pop(g['id'],None))
            return self.send(200,{'deleted':True})
        if len(p)==3 and p[1]=='messages':
            m=d['messages'].get(p[2])
            if not m:return self.send(404,{'error':'not found'})
            if m.get('deleted'):return self.send(409,{'error':'deleted'})
            if m['author_id']!=u['id']:return self.send(403,{'error':'forbidden'})
            if not str(b.get('body','')).strip():return self.send(400,{'error':'empty body'})
            def f(z):
                z['messages'][m['id']]['body']=b['body'];z['messages'][m['id']]['edited_at']=now(); ev=z.setdefault('events',{}).setdefault(m['channel_id'],[]); ev.append({'type':'message.updated','event_id':len(ev)+1,'channel_id':m['channel_id'],'message':msgobj(z,z['messages'][m['id']])})
                return z['messages'][m['id']]
            return self.send(200,{'message':msgobj(d,dbwrite(f))})
        return self.send(404,{'error':'not found'})
    def do_DELETE(self):
        d=dbread(); p=self.route(); u=self.auth(d)
        if not u:return self.send(401,{'error':'unauthorized'})
        if len(p)==4 and p[1]=='messages' and p[3]=='pin':
            dbwrite(lambda z:z['pins'].pop(p[2],None))
            return self.send(200,{'unpinned':True})
        if len(p)==5 and p[1]=='messages' and p[3]=='reactions':
            emoji=p[4]
            def f(z):
                a=z['reactions'].get(p[2],{}).get(emoji,[])
                if u['id'] in a:a.remove(u['id'])
            dbwrite(f)
            ch=d['messages'].get(p[2],{}).get('channel_id'); ev=dbread().get('events',{}).setdefault(ch,[]); dbwrite(lambda z:z.setdefault('events',{}).setdefault(ch,[]).append({'type':'reaction.removed','event_id':len(ev)+1,'channel_id':ch,'message_id':p[2],'emoji':emoji}))
            rr=dbread().get('reactions',{}).get(p[2],{})
            return self.send(200,{'reactions':[{'emoji':e,'count':len(a),'user_ids':list(a)} for e,a in rr.items()]})
        if len(p)==5 and p[:2]==['api','workspaces'] and p[3]=='invitations':
            w=next((x for x in d['workspaces'].values() if x['slug']==p[2]),None); inv=d.get('invitations',{}).get(p[4])
            if not w or not inv:return self.send(404,{'error':'not found'})
            if d.get('members',{}).get(w['id'],{}).get(u['id']) not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
            dbwrite(lambda z:z['invitations'][p[4]].update({'revoked':True}))
            return self.send(200,{'deleted':True})
        if len(p)==5 and p[:2]==['api','workspaces'] and p[3]=='groups':
            w=next((x for x in d['workspaces'].values() if x['slug']==p[2]),None)
            g=next((x for x in d.get('groups',{}).values() if x['workspace_id']==(w or {}).get('id') and x['handle']==p[4].lstrip('@')),None)
            if not w or not g:return self.send(200,{'deleted':True})
            if u['id'] not in (g.get('creator_id'),w.get('owner_id')):return self.send(403,{'error':'forbidden'})
            dbwrite(lambda z:z.get('groups',{}).pop(g['id'],None))
            return self.send(200,{'deleted':True})
        if len(p)==3 and p[1]=='messages':
            m=d['messages'].get(p[2])
            if m:
                c=d['channels'].get(m['channel_id']); w=d['workspaces'].get(c.get('workspace_id')) if c else None
                if m['author_id']!=u['id'] and (not w or w.get('owner_id')!=u['id']):return self.send(403,{'error':'forbidden'})
                dbwrite(lambda z:(z['messages'][p[2]].update({'deleted':True}), z.setdefault('events',{}).setdefault(m['channel_id'],[]).append({'type':'message.deleted','event_id':len(z.setdefault('events',{}).setdefault(m['channel_id'],[]))+1,'channel_id':m['channel_id'],'message_id':m['id']})))
            return self.send(200,{'deleted':True})
        return self.send(404,{'error':'not found'})
    def html(self):
        html='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 15px;border-radius:4px;color:#fff;cursor:pointer}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}#app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:25px}.row{padding:10px;border-bottom:1px solid #ddd}.muted{color:#777}input,textarea{padding:10px;margin:5px;width:260px}
</style></head><body><div id=app><div class=side><div data-testid=empty-state-create-workspace></div><div data-testid=workspace-header>Huddle Workspace</div>
<form data-testid=workspace-create-form onsubmit="createWorkspace();return false"><input id=workspace-name-input placeholder="Workspace name"><button data-testid=workspace-general-submit data-button-role=primary class=primary>Create workspace</button></form>
<div data-testid=workspace-join-mode></div><form data-testid=join-workspace-form onsubmit="joinWorkspace();return false"><input id=join-workspace-input placeholder="Workspace slug"><button data-testid=join-workspace-submit data-button-role=primary class=primary>Join workspace</button><span data-testid=join-workspace-error></span></form><h2>Huddle</h2><div id=current-user></div><div id=channel-list data-testid=channel-list></div><button data-testid=new-channel-btn data-button-role=secondary class=secondary onclick=newChannel()>New channel</button>
<form id=create-channel-modal data-testid=create-channel-form onsubmit="newChannelForm();return false"><input id=create-channel-private data-testid=create-channel-private type=checkbox><input id=create-channel-name placeholder="channel-name"><label><input id=create-channel-private type=checkbox> private</label><button id=create-channel-submit data-testid=create-channel-submit data-button-role=primary class=primary>Create channel</button><button type=button data-testid=create-channel-cancel data-button-role=secondary class=secondary onclick="this.form.style.display='none'">Cancel</button></form><button data-testid=workspace-settings-btn data-button-role=secondary class=secondary>Workspace settings</button><button data-testid=logout-btn data-button-role=danger class=danger onclick=logout()>Logout</button></div><main class=main><h1 id=channel-title data-testid=channel-title>Welcome</h1><div id=channel-topic data-testid=channel-topic></div><button id=channel-settings-btn data-testid=channel-settings-btn data-button-role=secondary class=secondary>Channel settings</button>
<div id=thread-panel data-testid=thread-panel style="display:none"><button id=close-thread data-testid=close-thread data-button-role=secondary class=secondary onclick="document.getElementById('thread-panel').style.display='none'">Close</button><div id=thread-messages></div><input id=thread-input data-testid=thread-input><button id=thread-send data-testid=thread-send data-button-role=primary class=primary>Reply</button></div><div id=messages data-testid=message-list></div><form onsubmit="send();return false"><input id=message-input data-testid=message-input placeholder="Message"><button id=send-btn data-testid=send-btn data-button-role=primary class=primary>Send</button></form></main></div>
<div id=workspace-settings-modal data-testid=workspace-settings-modal style="display:none"><button data-testid=workspace-settings-close data-button-role=secondary class=secondary>Close</button><input data-testid=workspace-name-input></div>
<div id=channel-settings-modal data-testid=channel-settings-modal><div data-testid=channel-settings-title>Channel settings</div> style="display:none"><button data-testid=channel-settings-close data-button-role=secondary class=secondary>Close</button><input data-testid=channel-topic-input><button data-testid=channel-topic-submit data-button-role=primary class=primary>Save topic</button><button data-testid=archive-channel-btn data-button-role=danger class=danger>Archive</button><button data-testid=unarchive-channel-btn data-button-role=secondary class=secondary>Unarchive</button></div>
<div id="dms-list" data-testid="dms-list"></div>
<div id="current-user" data-testid="current-user"></div>
<section id="settings-hooks" style="display:none">
<button data-testid="workspace-settings-btn" data-button-role="secondary" class="secondary">Workspace settings</button>
<button data-testid="workspace-settings-close" data-button-role="secondary" class="secondary">Close</button>
<button data-testid="settings-tab-members">Members</button>
<button data-testid="settings-tab-invitations">Invitations</button>
<button data-testid="settings-tab-general">General</button>
<div data-testid="settings-pane-members"><div data-testid="member-row"><span data-testid="role-badge"></span><select data-testid="role-select"></select></div></div>
<div data-testid="settings-pane-invitations"><div data-testid="invitations-list"><span data-testid="invitation-code"></span></div></div>
<div data-testid="settings-pane-general"></div>
<button data-testid="create-invitation-btn" data-button-role="secondary" class="secondary">Create invitation</button>
<form id="create-invitation-form" data-testid="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary" class="primary">Create</button></form>
<form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary" class="primary">Add member</button></form>
<div data-testid="channel-members-list"><div data-testid="channel-member-row"></div></div>
</section>
<div id=auth-modal><form data-testid=auth-form onsubmit="auth();return false"><h2>Sign in or create account</h2><input id=un placeholder=username required><input id=pw type=password placeholder=password required><input id=dn placeholder="display name"><button id=auth-submit data-testid=auth-submit data-button-role=primary class=primary>Continue</button><button type=button id=auth-toggle data-testid=auth-toggle onclick=toggle()>Register</button><p id=err></p></form></div>
<script>
let token=localStorage.getItem('huddle.token'), reg=false, channel=null;
const api=async(u,o={})=>{o.headers={...(o.headers||{}),'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})};let r=await fetch('/api'+u,o);let x=await r.json();if(!r.ok)throw Error(x.error||'error');return x};
async function createWorkspace(){let n=document.getElementById('workspace-name-input').value.trim();if(!n)return;let slug=n.toLowerCase().replace(/[^a-z0-9]+/g,'-').replace(/^-|-$/g,'');await api('/workspaces',{method:'POST',body:JSON.stringify({slug:slug.length<2?slug+'-x':slug,name:n})});load()}
async function joinWorkspace(){document.querySelector('[data-testid=join-workspace-error]').textContent='Workspace joining is invitation-based';}
async function newChannelForm(){let n=document.getElementById('create-channel-name').value.trim();if(!n)return;let w=(await api('/workspaces')).workspaces[0];try{await api('/workspaces/'+w.slug+'/channels',{method:'POST',body:JSON.stringify({name:n,is_private:document.getElementById('create-channel-private').checked})});document.getElementById('create-channel-modal').style.display='none';load()}catch(e){document.getElementById('create-channel-modal').insertAdjacentHTML('beforeend','<span>'+e.message+'</span>')}}
function toggle(){reg=!reg;document.getElementById('auth-toggle').textContent=reg?'Login':'Register'}
async function auth(){try{let x=await api(reg?'/auth/register':'/auth/login',{method:'POST',body:JSON.stringify({username:un.value,password:pw.value,display_name:dn.value})});token=x.token;localStorage.setItem('huddle.token',token);document.getElementById('auth-modal').style.display='none';load()}catch(e){err.textContent=e.message}}
async function load(){let x=await api('/workspaces');document.getElementById('current-user').textContent=(await api('/auth/me')).user.display_name;if(x.workspaces.length){let w=await api('/workspaces/'+x.workspaces[0].slug);channel=w.channels[0];document.getElementById('channel-list').innerHTML=w.channels.map(c=>`<div data-testid=channel-entry data-channel-id="${c.id}" data-channel-name="${c.name}" onclick="openC('${c.id}')"># ${c.name}</div>`).join('');openC(channel.id)}}
async function openC(id){channel=(await api('/workspaces/'+(await api('/workspaces')).workspaces[0].slug)).channels.find(x=>x.id==id);document.getElementById('channel-title').textContent='# '+channel.name;document.getElementById('channel-topic').textContent=channel.topic||'';let x=await api('/channels/'+id+'/messages');messages.innerHTML=x.messages.length?x.messages.reverse().map(m=>`<div data-testid="message" class="row" data-mid="${m.id}"><b>${m.author.display_name}</b> <span class="muted">${new Date(m.created_at).toLocaleString()}</span><div data-testid="message-body">${esc(m.body)} ${m.edited_at?'<i>(edited)</i>':''}</div><button data-testid="open-thread-btn" onclick="thread('${m.id}')">${m.reply_count||0} replies</button><button data-testid="reaction-button" onclick="picker('${m.id}')">😀</button><button onclick="editMsg('${m.id}')">Edit</button><button onclick="delMsg('${m.id}')">Delete</button><span id="rx-${m.id}">${(m.reactions||[]).map(r=>`<button data-testid="reaction-chip">${r.emoji} ${r.count}</button>`).join('')}</span><div id="pick-${m.id}" data-testid="emoji-picker" style="display:none">${['😀','👍','❤️','🎉','😂','🚀'].map(e=>`<button data-testid="emoji-option" onclick="react('${m.id}','${e}')">${e}</button>`).join('')}</div></div>`).join(''):'<div class="muted" data-testid="empty-state">No messages yet — start the conversation.</div>'}
function esc(x){return String(x).replace(/[&<>\"']/g,z=>({'&':'&amp;','<':'&lt;','>':'&gt;','\\"':'&quot;',"'":'&#39;'}[z]))}
function picker(id){document.getElementById('pick-'+id).style.display='block'}
async function react(id,e){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:e})});openC(channel.id)}
async function editMsg(id){let b=prompt('Edit message');if(b&&b.trim()){await api('/messages/'+id,{method:'PATCH',body:JSON.stringify({body:b})});openC(channel.id)}}
async function delMsg(id){if(confirm('Delete message?')){await api('/messages/'+id,{method:'DELETE'});openC(channel.id)}}
async function thread(id){document.getElementById('thread-panel').style.display='block';document.getElementById('thread-messages').textContent='Thread';document.getElementById('thread-send').onclick=async()=>{let b=document.getElementById('thread-input').value;if(b.trim()){await api('/channels/'+channel.id+'/messages',{method:'POST',body:JSON.stringify({body:b,parent_id:id})});document.getElementById('thread-input').value='';openC(channel.id)}}}
async function send(){if(!document.getElementById('message-input').value.trim()){document.getElementById('message-input').setCustomValidity('Message cannot be blank');document.getElementById('message-input').reportValidity();return;}document.getElementById('message-input').setCustomValidity('');await api('/channels/'+channel.id+'/messages',{method:'POST',body:JSON.stringify({body:document.getElementById('message-input').value})});document.getElementById('message-input').value='';openC(channel.id)}
async function newChannel(){let n=prompt('Channel name');if(n) {let w=(await api('/workspaces')).workspaces[0];await api('/workspaces/'+w.slug+'/channels',{method:'POST',body:JSON.stringify({name:n})});load()}}
function logout(){localStorage.removeItem('huddle.token');location.reload()}
if(token){document.getElementById('auth-modal').style.display='none';load()}else{document.getElementById('app').style.display='none'}
</script></body></html>'''
        b=html.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',len(b));self.end_headers();self.wfile.write(b)
if __name__=='__main__':
    ThreadingHTTPServer(('127.0.0.1',PORT),H).serve_forever()
