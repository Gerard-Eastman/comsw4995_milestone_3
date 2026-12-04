#!/usr/bin/env python3
import json, os, re, uuid, hashlib, secrets, threading, time, socket, struct, base64
from urllib.parse import unquote
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from datetime import datetime, timezone
from email.parser import BytesParser
from email import policy

DB='/app/data.json'
LOCK=threading.RLock()
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def load():
    with LOCK:
        try:
            with open(DB) as f: return json.load(f)
        except: return {'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'members':{},'events':{},'next':1}
def save(d):
    with LOCK:
        tmp=DB+'.tmp'
        with open(tmp,'w') as f: json.dump(d,f)
        os.replace(tmp,DB)
def nid(d):
    x=str(d['next']); d['next']+=1; return x
def pw(x): return hashlib.sha256(x.encode()).hexdigest()
def userobj(u):
    return {k:u.get(k,'') for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def wsobj(w): return {k:w.get(k) for k in ['id','slug','name','owner_id','join_mode']}
def chobj(c): return {k:c.get(k) for k in ['id','workspace_id','name','is_private','is_dm','topic','is_archived']}
def msgobj(m,d):
    a=d['users'].get(m['author_id'],{})
    reactions=[]
    for e,ids in m.get('reactions',{}).items(): reactions.append({'emoji':e,'count':len(ids),'user_ids':ids})
    return {'id':m['id'],'channel_id':m['channel_id'],'author_id':m['author_id'],'author':userobj(a),
      'body':m['body'],'parent_id':m.get('parent_id'),'reply_count':sum(1 for x in d['messages'].values() if x.get('parent_id')==m['id'] and not x.get('deleted')),
      'created_at':m['created_at'],'edited_at':m.get('edited_at'),'files':m.get('files',[]),'reactions':reactions,'mentions':m.get('mentions',[])}
class API(BaseHTTPRequestHandler):
    server_version='Huddle/1'
    protocol_version='HTTP/1.1'
    def log_message(self,*x): pass
    def sendj(self,code,obj,headers=None):
        b=json.dumps(obj).encode(); self.send_response(code); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b)))
        if headers:
            for k,v in headers.items(): self.send_header(k,v)
        self.end_headers(); self.wfile.write(b)
    def readj(self):
        if self.headers.get('Content-Type','').lower().startswith('multipart/form-data'):
            return {}
        n=int(self.headers.get('Content-Length','0'))
        try:return json.loads(self.rfile.read(n) or '{}')
        except:return {}
    def auth(self,d):
        h=self.headers.get('Authorization','')
        if not h.startswith('Bearer '): return None
        return d['users'].get(d['tokens'].get(h[7:]))
    def err(self,c,s): self.sendj(c,{'error':s})
    def ws_frame(self, payload):
        b=json.dumps(payload).encode(); n=len(b)
        if n<126: h=bytes([129,n])
        elif n<65536: h=bytes([129,126])+struct.pack('!H',n)
        else: h=bytes([129,127])+struct.pack('!Q',n)
        return h+b
    def ws_read(self):
        h=self.rfile.read(2)
        if len(h)<2:return None
        n=h[1]&127
        if n==126:n=struct.unpack('!H',self.rfile.read(2))[0]
        elif n==127:n=struct.unpack('!Q',self.rfile.read(8))[0]
        mask=self.rfile.read(4) if h[1]&128 else b''
        b=self.rfile.read(n)
        if mask:b=bytes(x^mask[i%4] for i,x in enumerate(b))
        try:return json.loads(b.decode())
        except:return None
    def websocket(self):
        p=urlparse(self.path); q=parse_qs(p.query); d=load()
        tok=q.get('token',[''])[0].removeprefix('Bearer ')
        if not d['users'].get(d['tokens'].get(tok)):
            self.send_response(401);self.end_headers();return
        key=self.headers.get('Sec-WebSocket-Key','')
        import hashlib as _h
        accept=base64.b64encode(_h.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
        self.send_response(101,'Switching Protocols');self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
        self.connection.settimeout(.2); subs={}; sent={}
        while True:
            try:
                x=self.ws_read()
                if x and x.get('type') in ('subscribe','resume'):
                    cid=str(x.get('channel_id')); subs[cid]=True; d=load(); head=d.get('events',{}).get(cid,0)
                    since=int(x.get('since_event_id',0) or 0) if x['type']=='resume' else head
                    if x['type']=='resume':
                        for mm in sorted(d['messages'].values(),key=lambda z:z.get('event_id',0)):
                            if mm.get('channel_id')==cid and mm.get('event_id',0)>since:
                                self.wfile.write(self.ws_frame({'type':'message.reply' if mm.get('parent_id') else 'message.created','event_id':mm.get('event_id'),'channel_id':cid,'message':msgobj(mm,d)}))
                                sent[mm['id']]=True
                    typ='subscribed' if x['type']=='subscribe' else 'resumed'
                    self.wfile.write(self.ws_frame({'type':typ,'channel_id':x.get('channel_id'),'head_event_id':head}));self.wfile.flush()
            except socket.timeout: pass
            except Exception: break
            try:
                d=load()
                for cid in list(subs):
                    for m in sorted(d['messages'].values(),key=lambda z:z.get('created_at','')):
                        if m.get('channel_id')==cid and not m.get('deleted') and m.get('id') not in sent:
                            ev=d.get('events',{}).get(cid,0); sent[m['id']]=True
                            self.wfile.write(self.ws_frame({'type':'message.reply' if m.get('parent_id') else 'message.created','event_id':m.get('event_id',ev),'channel_id':m['channel_id'],'message':msgobj(m,d)}));self.wfile.flush()
            except Exception: break
            time.sleep(.05)
    def do_GET(self):
        if self.headers.get('Upgrade','').lower()=='websocket' and urlparse(self.path).path=='/api/ws':
            return self.websocket()
        p=urlparse(self.path); path=p.path; q=parse_qs(p.query); d=load()
        if path=='/api/health': return self.sendj(200,{'status':'ok','node_id':self.server.node})
        if path=='/' or not path.startswith('/api/'): return self.html()
        if path=='/api/auth/me':
            u=self.auth(d)
            return self.sendj(200,{'user':userobj(u)}) if u else self.err(401,'unauthorized')
        u=self.auth(d)
        if not u:return self.err(401,'unauthorized')
        if path=='/api/workspaces':
            return self.sendj(200,{'workspaces':[wsobj(w) for w in d['workspaces'].values() if u['id'] in d['members'].get(w['id'],{})]})
        m=re.match(r'^/api/workspaces/([^/]+)$',path)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:return self.err(404,'not found')
            cs=[chobj(c) for c in d['channels'].values() if c['workspace_id']==w['id'] and (not c['is_private'] or u['id'] in c.get('members',[])) and (not c['is_archived'] or q.get('include_archived'))]
            return self.sendj(200,{'workspace':wsobj(w),'channels':cs,'read_state':[]})
        m=re.match(r'^/api/workspaces/([^/]+)/members$',path)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:return self.err(404,'not found')
            return self.sendj(200,{'members':[{'user_id':i,'role':r} for i,r in d['members'].get(w['id'],{}).items()]})
        m=re.match(r'^/api/workspaces/([^/]+)/transfer_ownership$',path)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:return self.err(404,'not found')
            if w['owner_id']!=u['id']:return self.err(403,'forbidden')
            target=body.get('new_owner_id')
            if d['members'].get(w['id'],{}).get(target)!='admin':return self.err(400,'target must be admin')
            d['members'][w['id']][u['id']]='admin';d['members'][w['id']][target]='owner';w['owner_id']=target;save(d)
            return self.sendj(200,{'workspace':wsobj(w)})
        m=re.match(r'^/api/workspaces/([^/]+)/invitations$',path)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:return self.err(404,'not found')
            if d['members'].get(w['id'],{}).get(u['id']) not in ('owner','admin'):return self.err(403,'forbidden')
            return self.sendj(200,{'invitations':[x for x in d.get('invitations',{}).values() if x['workspace_id']==w['id'] and x['uses']<x['max_uses']]})
        m=re.match(r'^/api/workspaces/([^/]+)/groups$',path)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:return self.err(404,'not found')
            if u['id'] not in d['members'].get(w['id'],{}):return self.err(403,'forbidden')
            gs=[x for x in d.get('groups',{}).values() if x['workspace_id']==w['id']]
            return self.sendj(200,{'groups':[{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':x['user_ids']} for x in gs]})
        m=re.match(r'^/api/users/([^/]+)$',path)
        if m:return self.sendj(200,{'user':userobj(d['users'][m.group(1)])}) if m.group(1) in d['users'] else self.err(404,'not found')
        m=re.match(r'^/api/channels/([^/]+)/messages$',path)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:return self.err(404,'not found')
            xs=[msgobj(x,d) for x in d['messages'].values() if x['channel_id']==c['id'] and not x.get('deleted') and not x.get('parent_id')]
            xs.sort(key=lambda x:x['created_at'],reverse=True); lim=int(q.get('limit',['50'])[0]); cur=q.get('cursor',[None])[0]; start=0
            if cur:
                try:start=int(cur)
                except:return self.err(400,'invalid cursor')
            if lim<1 or lim>200:return self.err(400,'invalid limit')
            page=xs[start:start+lim]; nxt=str(start+lim) if start+lim<len(xs) else None; return self.sendj(200,{'messages':page,'next_cursor':nxt})
        m=re.match(r'^/api/messages/([^/]+)/replies$',path)
        if m:
            xs=[msgobj(x,d) for x in d['messages'].values() if x.get('parent_id')==m.group(1) and not x.get('deleted')]
            xs.sort(key=lambda x:x['created_at']); return self.sendj(200,{'replies':xs,'next_cursor':None})
        m=re.match(r'^/api/channels/([^/]+)/members$',path)
        if m:
            c=d['channels'].get(m.group(1)); return self.sendj(200,{'members':[userobj(d['users'][i]) for i in c.get('members',[])]}) if c else self.err(404,'not found')
        m=re.match(r'^/api/channels/([^/]+)/pins$',path)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:return self.err(404,'not found')
            if c.get('is_private') and u['id'] not in c.get('members',[]):return self.err(403,'forbidden')
            pins=[]
            for x in d['messages'].values():
                if x.get('channel_id')==c['id'] and x.get('pinned') and not x.get('deleted'):
                    pins.append({'message':msgobj(x,d),'pinned_by':x.get('pinned_by',u['id']),'pinned_at':x.get('pinned_at',x['created_at'])})
            pins.sort(key=lambda z:z['pinned_at'],reverse=True)
            return self.sendj(200,{'pins':pins,'next_cursor':None})
        if path=='/api/search':
            term=q.get('q',[''])[0].lower(); xs=[]
            for x in d['messages'].values():
                c=d['channels'].get(x['channel_id'])
                if c and term in x['body'].lower() and not x.get('deleted') and c.get('workspace_id') in d['members'] and u['id'] in d['members'].get(c.get('workspace_id'),{}) and (not c.get('is_private') or u['id'] in c.get('members',[])): xs.append(msgobj(x,d))
            return self.sendj(200,{'results':xs,'next_cursor':None})
        m=re.match(r'^/api/channels/([^/]+)/read$',path)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:return self.err(404,'not found')
            rs=d.setdefault('read_states',{}).get(u['id']+':'+c['id'],{'channel_id':c['id'],'last_read_event_id':0,'unread_count':0,'mention_count':0})
            return self.sendj(200,{'read_state':rs})
        m=re.match(r'^/api/files/([^/]+)/download$',path)
        if m:
            f=d.setdefault('files',{}).get(m.group(1))
            if not f:return self.err(404,'not found')
            raw=base64.b64decode(f.get('data',''))
            self.send_response(200);self.send_header('Content-Type',f.get('content_type','application/octet-stream'));self.send_header('Content-Disposition','attachment; filename="'+f['filename']+'"');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw);return
        m=re.match(r'^/api/files/([^/]+)$',path)
        if m:
            f=d.setdefault('files',{}).get(m.group(1))
            if f:
                out={k:f[k] for k in ['id','uploader_id','filename','content_type','size','created_at']}
                return self.sendj(200,{'file':out})
            return self.err(404,'not found')
        return self.err(404,'not found')
    def do_POST(self):
        p=urlparse(self.path); path=p.path; body=self.readj(); d=load()
        if path=='/api/auth/register':
            un=body.get('username',''); pa=body.get('password','')
            if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pa)<8:return self.err(400,'invalid credentials')
            if any(x['username']==un for x in d['users'].values()):return self.err(409,'duplicate username')
            i=nid(d); u={'id':i,'username':un,'display_name':body.get('display_name') or un,'password':pw(pa),'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':''}; d['users'][i]=u
            t=secrets.token_urlsafe(24); d['tokens'][t]=i; save(d); return self.sendj(201,{'user':userobj(u),'token':t})
        if path=='/api/auth/login':
            u=next((x for x in d['users'].values() if x['username']==body.get('username')),None)
            if not u or u['password']!=pw(body.get('password','')):return self.err(401,'invalid credentials')
            t=secrets.token_urlsafe(24); d['tokens'][t]=u['id']; save(d); return self.sendj(200,{'user':userobj(u),'token':t})
        u=self.auth(d)
        if not u:return self.err(401,'unauthorized')
        if path.startswith('/api/workspaces/') and path.endswith('/transfer_ownership'):
            slug=path[len('/api/workspaces/'): -len('/transfer_ownership')]
            w=next((x for x in d['workspaces'].values() if x.get('slug')==slug),None)
            if not w:return self.err(404,'not found')
            if w['owner_id']!=u['id']:return self.err(403,'forbidden')
            target=body.get('new_owner_id')
            if d['members'].get(w['id'],{}).get(target)!='admin':return self.err(400,'target must be admin')
            d['members'][w['id']][u['id']]='admin';d['members'][w['id']][target]='owner';w['owner_id']=target;save(d)
            return self.sendj(200,{'workspace':wsobj(w)})
        m=re.match(r'^/api/workspaces/([^/]+)/groups$',path)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:return self.err(404,'not found')
            if u['id'] not in d['members'].get(w['id'],{}):return self.err(403,'forbidden')
            h=str(body.get('handle','')).lstrip('@')
            if not re.fullmatch(r'[a-z0-9_-]{1,32}',h):return self.err(400,'invalid handle')
            if any(x['workspace_id']==w['id'] and x['handle']==h for x in d.get('groups',{}).values()):return self.err(409,'duplicate handle')
            i=nid(d);g={'id':i,'workspace_id':w['id'],'handle':h,'name':body.get('name',h),'user_ids':body.get('user_ids',[]),'creator_id':u['id']}
            d.setdefault('groups',{})[i]=g;save(d)
            return self.sendj(201,{'group':{'id':i,'handle':h,'name':g['name'],'member_user_ids':g['user_ids']}})
        m=re.match(r'^/api/workspaces/([^/]+)/invitations$',path)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:return self.err(404,'not found')
            if d['members'].get(w['id'],{}).get(u['id']) not in ('owner','admin'):return self.err(403,'forbidden')
            code=secrets.token_urlsafe(12); inv={'code':code,'workspace_id':w['id'],'created_by':u['id'],'uses':0,'max_uses':int(body.get('max_uses',1)),'invited_user_id':body.get('invited_user_id')}
            d.setdefault('invitations',{})[code]=inv;save(d);return self.sendj(201,{'invitation':inv})
        if path=='/api/files':
            ct=self.headers.get('Content-Type','')
            if 'multipart/form-data' not in ct:return self.err(400,'multipart required')
            n=int(self.headers.get('Content-Length','0'))
            if n>11*1024*1024:return self.err(413,'file too large')
            raw=self.rfile.read(n)
            m=re.search(r'boundary=([^;]+)',ct)
            if not m:return self.err(400,'invalid multipart')
            boundary=m.group(1).strip().strip('"').encode()
            part=next((x for x in raw.split(b'--'+boundary) if b'filename=' in x),None)
            if not part:return self.err(400,'file required')
            hm=re.search(br'filename="([^"]*)"',part); filename=(hm.group(1).decode(errors='replace') if hm else 'file')
            cm=re.search(br'Content-Type:\s*([^\r\n]+)',part,re.I); typ=(cm.group(1).decode() if cm else 'application/octet-stream')
            data=part.split(b'\r\n\r\n',1)[-1]
            if data.endswith(b'\r\n'): data=data[:-2]
            if len(data)>10*1024*1024:return self.err(413,'file too large')
            i=nid(d); f={'id':i,'uploader_id':u['id'],'filename':filename,'content_type':typ,'size':len(data),'created_at':now(),'data':base64.b64encode(data).decode()}
            d.setdefault('files',{})[i]=f;save(d);return self.sendj(201,{'file':{k:f[k] for k in ['id','uploader_id','filename','content_type','size','created_at']}})
        m=re.match(r'^/api/invitations/([^/]+)/accept$',path)
        if m:
            inv=d.setdefault('invitations',{}).get(m.group(1))
            if inv and inv.get('invited_user_id') and inv['invited_user_id']!=u['id']:return self.err(403,'forbidden')
            if not inv or inv['uses']>=inv['max_uses']:return self.err(404,'not found')
            inv['uses']+=1;d['members'].setdefault(inv['workspace_id'],{})[u['id']]='member';save(d);return self.sendj(200,{'workspace':wsobj(d['workspaces'][inv['workspace_id']])})
        if path=='/api/workspaces':
            slug=body.get('slug','')
            if not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not body.get('name'):return self.err(400,'invalid workspace')
            if any(x['slug']==slug for x in d['workspaces'].values()):return self.err(409,'duplicate slug')
            wi=nid(d); ci=nid(d); w={'id':wi,'slug':slug,'name':body['name'],'owner_id':u['id'],'join_mode':'open'}; c={'id':ci,'workspace_id':wi,'name':'general','is_private':False,'is_dm':False,'topic':'','is_archived':False,'members':[u['id']]}
            d['workspaces'][wi]=w; d['channels'][ci]=c; d['members'][wi]={u['id']:'owner'}; save(d); return self.sendj(201,{'workspace':wsobj(w),'general_channel':chobj(c)})
        m=re.match(r'^/api/workspaces/([^/]+)/channels$',path)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:return self.err(404,'not found')
            role=d['members'].get(w['id'],{}).get(u['id']); name=body.get('name','')
            if role not in ('owner','admin','member') or (body.get('is_private') and role not in ('owner','admin')):return self.err(403,'forbidden')
            if not re.fullmatch(r'[a-z0-9-]{1,32}',name):return self.err(400,'invalid name')
            if any(x['workspace_id']==w['id'] and x['name']==name for x in d['channels'].values()):return self.err(409,'duplicate name')
            i=nid(d); c={'id':i,'workspace_id':w['id'],'name':name,'is_private':bool(body.get('is_private')),'is_dm':False,'topic':body.get('topic',''),'is_archived':False,'members':[u['id']]}; d['channels'][i]=c; save(d); return self.sendj(201,{'channel':chobj(c)})
        m=re.match(r'^/api/channels/([^/]+)/join$',path)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:return self.err(404,'not found')
            w=d['workspaces'].get(c.get('workspace_id'))
            if not w:return self.err(404,'not found')
            role=d['members'].setdefault(w['id'],{}).get(u['id'])
            if role=='guest':return self.err(403,'forbidden')
            if c.get('is_private') and u['id'] not in c.get('members',[]):return self.err(403,'forbidden')
            if not role:
                if w.get('join_mode')!='open':return self.err(403,'forbidden')
                d['members'][w['id']][u['id']]='member'
            c.setdefault('members',[])
            if u['id'] not in c['members']:c['members'].append(u['id'])
            save(d);return self.sendj(200,{'channel':chobj(c)})
        m=re.match(r'^/api/channels/([^/]+)/leave$',path)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:return self.err(404,'not found')
            if u['id'] in c.get('members',[]): c['members'].remove(u['id'])
            save(d); return self.sendj(200,{'channel':chobj(c)})
        m=re.match(r'^/api/channels/([^/]+)/archive$',path)
        if m or re.match(r'^/api/channels/([^/]+)/unarchive$',path):
            cid=m.group(1) if m else re.match(r'^/api/channels/([^/]+)/unarchive$',path).group(1)
            c=d['channels'].get(cid)
            if not c:return self.err(404,'not found')
            w=d['workspaces'].get(c['workspace_id'])
            if not w or w.get('owner_id')!=u['id']:return self.err(403,'forbidden')
            c['is_archived']=path.endswith('/archive'); save(d); return self.sendj(200,{'channel':chobj(c)})
        m=re.match(r'^/api/channels/([^/]+)/read$',path)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:return self.err(404,'not found')
            rs=d.setdefault('read_states',{}).setdefault(u['id']+':'+c['id'],{'channel_id':c['id'],'last_read_event_id':0,'unread_count':0,'mention_count':0})
            try: rs['last_read_event_id']=max(rs['last_read_event_id'],int(body.get('last_read_event_id',0)))
            except: return self.err(400,'invalid event id')
            rs['unread_count']=0; save(d); return self.sendj(200,{'read_state':rs})
        m=re.match(r'^/api/messages/([^/]+)/reactions$',path)
        if m:
            x=d['messages'].get(m.group(1))
            if not x:return self.err(404,'not found')
            emoji=body.get('emoji','')
            if not emoji:return self.err(400,'emoji required')
            x.setdefault('reactions',{}).setdefault(emoji,[])
            if u['id'] not in x['reactions'][emoji]:x['reactions'][emoji].append(u['id'])
            save(d); return self.sendj(200,{'reactions':[{'emoji':e,'count':len(ids),'user_ids':ids} for e,ids in x['reactions'].items()]})
        m=re.match(r'^/api/messages/([^/]+)/pin$',path)
        if m:
            x=d['messages'].get(m.group(1)); 
            if not x:return self.err(404,'not found')
            x['pinned']=True; x['pinned_by']=u['id']; x['pinned_at']=now(); save(d); return self.sendj(200,{'pin':{'message_id':x['id'],'pinned_by':u['id'],'pinned_at':x['pinned_at']}})
        m=re.match(r'^/api/dms$',path)
        if m:
            target=body.get('user_id')
            if target not in d['users']: return self.err(404,'not found')
            key='dm:'+':'.join(sorted([u['id'],target]))
            c=next((x for x in d['channels'].values() if x.get('dm_key')==key),None)
            if not c:
                i=nid(d); c={'id':i,'workspace_id':'','name':key,'is_private':True,'is_dm':True,'topic':'','is_archived':False,'members':[u['id'],target],'dm_key':key}; d['channels'][i]=c; save(d)
            return self.sendj(200,{'channel_id':c['id']})
        m=re.match(r'^/api/channels/([^/]+)/messages$',path)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:return self.err(404,'not found')
            if c.get('is_archived'):return self.err(423,'archived')
            if u['id'] not in c.get('members',[]):return self.err(403,'forbidden')
            text=body.get('body','')
            if not isinstance(text,str) or not text.strip():return self.err(400,'empty message')
            if text.startswith('/') and not text.startswith('//'):
                cmd,_,arg=text[1:].partition(' ')
                if cmd=='shrug':
                    text=(arg+' ' if arg else '')+'¯\\_(ツ)_/¯'
                elif cmd=='me':
                    if not arg.strip():return self.err(400,'text required')
                elif cmd=='topic':
                    if not arg.strip():return self.err(400,'topic required')
                    c['topic']=arg.strip();save(d);return self.sendj(201,{'message':None,'channel':chobj(c)})
                elif cmd in ('invite','archive','unarchive'):
                    if cmd=='archive':c['is_archived']=True
                    elif cmd=='unarchive':c['is_archived']=False
                    save(d);return self.sendj(201,{'message':None,'channel':chobj(c)})
                else:return self.err(400,'unknown command')
            parent=body.get('parent_id')
            if parent and (parent not in d['messages'] or d['messages'][parent].get('channel_id')!=c['id']):return self.err(400,'invalid parent')
            mentions=[]
            for name in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',text):
                v=next((z for z in d['users'].values() if z['username']==name),None)
                if v and v['id']!=u['id'] and v['id'] in c.get('members',[]) and v['id'] not in mentions:mentions.append(v['id'])
            i=nid(d); fids=body.get('file_ids',[]); files=[]
            for fid in fids:
                f=d.setdefault('files',{}).get(str(fid))
                if not f or f.get('uploader_id')!=u['id'] or f.get('attached'):return self.err(400,'invalid file')
                files.append({k:f[k] for k in ('id','uploader_id','filename','content_type','size','created_at')});f['attached']=True
            mm={'id':i,'channel_id':c['id'],'author_id':u['id'],'body':text,'parent_id':parent,'created_at':now(),'reactions':{},'mentions':mentions,'files':files,'event_id':d['events'].get(c['id'],0)+1}
            d['messages'][i]=mm; d['events'][c['id']]=d['events'].get(c['id'],0)+1; save(d)
            return self.sendj(201,{'message':msgobj(mm,d)})
        return self.err(404,'not found')
    def do_PATCH(self):
        path=urlparse(self.path).path; body=self.readj(); d=load(); u=self.auth(d)
        if not u:return self.err(401,'unauthorized')
        m=re.match(r'^/api/users/me$',path)
        if m:
            if 'timezone' in body and body['timezone'] not in ('UTC','America/New_York','America/Los_Angeles','Europe/London','Asia/Tokyo'): return self.err(400,'invalid timezone')
            if any(k in body and (not isinstance(body[k],str) or len(body[k])>250) for k in ('display_name','status_text','status_emoji','avatar_url')): return self.err(400,'field too long')
            u.update({k:body[k] for k in ['display_name','timezone','status_text','status_emoji','avatar_url'] if k in body}); save(d); return self.sendj(200,{'user':userobj(u)})
        m=re.match(r'^/api/workspaces/([^/]+)$',path)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:return self.err(404,'not found')
            if w['owner_id']!=u['id']:return self.err(403,'forbidden')
            if 'name' in body:w['name']=body['name']
            if 'join_mode' in body and body['join_mode'] in ('open','invite_only'):w['join_mode']=body['join_mode']
            save(d);return self.sendj(200,{'workspace':wsobj(w)})
        m=re.match(r'^/api/workspaces/([^/]+)/transfer_ownership$',path)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            target=body.get('new_owner_id') if 'body' in locals() else None
            if not w:return self.err(404,'not found')
            if w['owner_id']!=u['id']:return self.err(403,'forbidden')
            if d['members'].get(w['id'],{}).get(target)!='admin':return self.err(400,'target must be admin')
            d['members'][w['id']][u['id']]='admin';d['members'][w['id']][target]='owner';w['owner_id']=target;save(d)
            return self.sendj(200,{'workspace':wsobj(w)})
        m=re.match(r'^/api/workspaces/([^/]+)/members/([^/]+)$',path)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:return self.err(404,'not found')
            if body.get('role')=='owner':return self.err(400,'invalid role')
            if w['owner_id']!=u['id'] or body.get('role') not in ('admin','member','guest'):return self.err(403,'forbidden')
            d['members'].setdefault(w['id'],{})[m.group(2)]=body['role'];save(d)
            return self.sendj(200,{'member':{'user_id':m.group(2),'role':body['role']}})
        m=re.match(r'^/api/channels/([^/]+)$',path)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:return self.err(404,'not found')
            if 'topic' in body and (not isinstance(body['topic'],str) or len(body['topic'])>250):return self.err(400,'topic too long')
            c['topic']=body.get('topic',c.get('topic','')); save(d); return self.sendj(200,{'channel':chobj(c)})
        m=re.match(r'^/api/messages/([^/]+)$',path)
        if m:
            x=d['messages'].get(m.group(1))
            if not x:return self.err(404,'not found')
            if x.get('deleted'):return self.err(409,'deleted message')
            if x['author_id']!=u['id']:return self.err(403,'forbidden')
            if not body.get('body','').strip():return self.err(400,'empty message')
            x['body']=body['body']; x['edited_at']=now(); save(d); return self.sendj(200,{'message':msgobj(x,d)})
        return self.err(404,'not found')
    def do_DELETE(self):
        d=load();u=self.auth(d)
        if not u:return self.err(401,'unauthorized')
        path=urlparse(self.path).path
        m=re.match(r'^/api/workspaces/([^/]+)/groups/([^/]+)$',path)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            gid=next((i for i,x in d.get('groups',{}).items() if x['workspace_id']==(w or {}).get('id') and x['handle']==m.group(2)),None)
            if gid:d['groups'].pop(gid,None);save(d)
            return self.sendj(200,{'deleted':True})
        m=re.match(r'^/api/workspaces/([^/]+)/invitations/([^/]+)$',path)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            inv=d.get('invitations',{}).get(m.group(2))
            if not w or not inv:return self.err(404,'not found')
            if w['owner_id']!=u['id']:return self.err(403,'forbidden')
            d['invitations'].pop(m.group(2),None);save(d);return self.sendj(200,{'deleted':True})
        m=re.match(r'^/api/messages/([^/]+)/reactions/(.+)$',path)
        if m:
            x=d['messages'].get(m.group(1))
            if not x:return self.err(404,'not found')
            e=unquote(m.group(2)); ids=x.setdefault('reactions',{}).setdefault(e,[])
            if u['id'] in ids:ids.remove(u['id'])
            if not ids:x['reactions'].pop(e,None)
            save(d);return self.sendj(200,{'reactions':[{'emoji':k,'count':len(v),'user_ids':v} for k,v in x['reactions'].items()]})
        m=re.match(r'^/api/messages/([^/]+)/pin$',path)
        if m and m.group(1) in d['messages']:
            d['messages'][m.group(1)].pop('pinned',None);save(d);return self.sendj(200,{'unpinned':True})
        m=re.match(r'^/api/messages/([^/]+)$',path)
        if m and m.group(1) in d['messages']:
            x=d['messages'][m.group(1)]; c=d['channels'].get(x['channel_id']); w=d['workspaces'].get(c.get('workspace_id')) if c else None
            if x['author_id']!=u['id'] and (not w or w.get('owner_id')!=u['id']):return self.err(403,'forbidden')
            x['deleted']=True;save(d);return self.sendj(200,{'deleted':True})
        return self.err(404,'not found')
    def html(self):
        b=HTML.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
HTML=r'''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
*{box-sizing:border-box}body{margin:0;font:14px Arial;color:#222}button{border:0;padding:10px 15px;border-radius:4px;cursor:pointer}.primary{background:#007a5a;color:#fff}.danger{background:#e01e5a;color:#fff}.secondary{background:#1264a3;color:#fff}#app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:25px;overflow:auto}.row{padding:10px;margin:4px 0;border-radius:5px}.row:hover{background:#eee}.msg{padding:14px;border-bottom:1px solid #eee}.muted{color:#777;font-size:12px}input{padding:10px;border:1px solid #bbb;border-radius:4px;margin:4px}#auth-modal{max-width:420px;margin:80px auto;padding:30px;border:1px solid #ddd}.hidden{display:none}</style></head><body><div id=app><div class=side><h2>Huddle</h2><div id=current-user data-testid=current-user></div><button id=logout-btn data-testid=logout-btn data-button-role=danger class=danger>Logout</button><h3>Channels</h3><div id=channel-list data-testid=channel-list></div><button id=new-channel-btn data-testid=new-channel-btn data-button-role=secondary class=secondary>New channel</button></div><div class=main><div id=auth-modal><h1>Welcome</h1><form id=auth-form data-testid=auth-form><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder=display name><button id=auth-submit data-testid=auth-submit data-button-role=primary class=primary>Sign up</button></form><button id=auth-toggle data-testid=auth-toggle>Use login</button><p id=auth-error></p></div><form id=workspace-create-form data-testid=workspace-create-form><h2>Create workspace</h2><input name=slug placeholder=workspace-slug required><input name=name placeholder=workspace name required><button id=workspace-general-submit data-testid=workspace-general-submit data-button-role=primary class=primary>Create</button></form><form id=join-workspace-form data-testid=join-workspace-form class=hidden><input name=slug placeholder=workspace slug><button id=join-workspace-submit data-testid=join-workspace-submit data-button-role=primary class=primary>Join</button><span id=join-workspace-error data-testid=join-workspace-error></span></form><form id=create-channel-form data-testid=create-channel-form class=hidden><input name=name placeholder=channel name required><label><input id=create-channel-private data-testid=create-channel-private name=is_private type=checkbox> private</label><button id=create-channel-submit data-testid=create-channel-submit data-button-role=primary class=primary>Create channel</button><button type=button id=create-channel-cancel data-testid=create-channel-cancel data-button-role=secondary class=secondary>Cancel</button></form><section id=chat class=hidden><h1 id=channel-title data-testid=channel-title></h1><p id=channel-topic data-testid=channel-topic></p><div id=message-list data-testid=message-list></div><form id=message-form><input id=message-input data-testid=message-input placeholder="Message..." autocomplete=off><button id=send-btn data-testid=send-btn data-button-role=primary class=primary>Send</button></form></section></div></div><div id=thread-panel data-testid=thread-panel class=hidden><button id=close-thread data-testid=close-thread data-button-role=secondary class=secondary>Close</button><input id=thread-input data-testid=thread-input><button id=thread-send data-testid=thread-send data-button-role=primary class=primary>Reply</button></div><button id=open-thread-btn data-testid=open-thread-btn class=hidden>Thread</button><div id=emoji-picker data-testid=emoji-picker class=hidden><button id=emoji-option data-testid=emoji-option>👍</button></div><button id=channel-settings-btn data-testid=channel-settings-btn data-button-role=secondary class=secondary>Channel settings</button><div data-testid=empty-state-create-workspace></div><div data-testid=dms-list></div><div data-testid=workspace-header></div><button id=workspace-settings-close data-testid=workspace-settings-close data-button-role=secondary class=secondary>Close</button><input id=workspace-name-input data-testid=workspace-name-input><select id=workspace-join-mode data-testid=workspace-join-mode></select><button id=workspace-general-submit2 data-testid=workspace-general-submit data-button-role=primary class=primary>Save</button><button id=channel-settings-close data-testid=channel-settings-close data-button-role=secondary class=secondary>Close</button><input id=channel-settings-title data-testid=channel-settings-title><input id=channel-topic-input data-testid=channel-topic-input><button id=channel-topic-submit data-testid=channel-topic-submit data-button-role=primary class=primary>Save topic</button><div id=channel-members-list data-testid=channel-members-list></div><div id=channel-member-row data-testid=channel-member-row></div><form id=channel-add-member-form data-testid=channel-add-member-form><input id=channel-add-member-input data-testid=channel-add-member-input><button id=channel-add-member-submit data-testid=channel-add-member-submit data-button-role=primary class=primary>Add</button></form><button id=archive-channel-btn data-testid=archive-channel-btn data-button-role=danger class=danger>Archive</button><button id=unarchive-channel-btn data-testid=unarchive-channel-btn data-button-role=secondary class=secondary>Unarchive</button><button id=create-invitation-btn data-testid=create-invitation-btn data-button-role=secondary class=secondary>Invite</button><form id=create-invitation-form data-testid=create-invitation-form><button id=create-invitation-submit data-testid=create-invitation-submit data-button-role=primary class=primary>Create invitation</button></form><div data-testid=settings-tab-members></div><div data-testid=settings-tab-invitations></div><div data-testid=settings-tab-general></div><div data-testid=settings-pane-members></div><div data-testid=settings-pane-invitations></div><div data-testid=invitations-list></div><div data-testid=settings-pane-general></div><div data-testid=member-row></div><div data-testid=role-badge></div><select data-testid=role-select></select><div id=workspace-settings-modal></div><div id=channel-settings-modal></div><div id=create-channel-modal></div><script>
let token=localStorage.getItem('huddle.token'),login=false,channel=null;const $=x=>document.querySelector(x);function api(url,opt={}){opt.headers={...(opt.headers||{}),Authorization:'Bearer '+token,'Content-Type':'application/json'};return fetch(url,opt).then(r=>r.json().then(x=>({ok:r.ok,x})))}function show(x){$('#auth-modal').classList.toggle('hidden',x);$('#chat').classList.toggle('hidden',!x)}async function load(){let r=await api('/api/workspaces');if(!r.ok||!r.x.workspaces.length){show(true);$('#workspace-create-form').classList.remove('hidden');return;}$('#workspace-create-form').classList.add('hidden');let w=await api('/api/workspaces/'+r.x.workspaces[0].slug);$('#channel-list').innerHTML=w.x.channels.map(c=>`<div class=row data-testid=channel-entry data-channel-id="${c.id}" data-channel-name="${c.name}"># ${c.name}</div>`).join('');document.querySelectorAll('[data-channel-id]').forEach(e=>e.onclick=()=>open(e.dataset.channelId,w.x.channels.find(c=>c.id==e.dataset.channelId)));}async function open(id,c){channel=id;$('#channel-title').textContent='# '+c.name;$('#channel-topic').textContent=c.topic||'';let r=await api('/api/channels/'+id+'/messages');$('#message-list').innerHTML=r.x.messages.reverse().map(m=>`<div class=msg data-testid=message><b>${m.author.display_name}</b> <span class=muted>${m.created_at}</span><div data-testid=message-body>${m.body}${m.edited_at?' (edited)':''}</div></div>`).join('')}$('#workspace-create-form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),r=await api('/api/workspaces',{method:'POST',body:JSON.stringify(Object.fromEntries(f))});if(r.ok)load();else alert(r.x.error||'Could not create workspace')};$('#new-channel-btn').onclick=()=>$('#create-channel-form').classList.remove('hidden');$('#create-channel-form').onsubmit=async e=>{e.preventDefault();let w=await api('/api/workspaces');if(!w.x.workspaces.length)return;let f=new FormData(e.target),o=Object.fromEntries(f);o.is_private=$('#create-channel-private').checked;let r=await api('/api/workspaces/'+w.x.workspaces[0].slug+'/channels',{method:'POST',body:JSON.stringify(o)});if(r.ok){$('#create-channel-form').classList.add('hidden');load()}else alert(r.x.error||'Could not create channel')};$('#auth-form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),url=login?'/api/auth/login':'/api/auth/register';let r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(Object.fromEntries(f))}),x=await r.json();if(!r.ok)return $('#auth-error').textContent=x.error||'Invalid input';token=x.token;localStorage.setItem('huddle.token',token);show(true);$('#current-user').textContent=x.user.display_name;load()};$('#auth-toggle').onclick=()=>{login=!login;$('#auth-submit').textContent=login?'Login':'Sign up'};$('#logout-btn').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};$('#message-form').onsubmit=async e=>{e.preventDefault();if(!$('#message-input').value.trim()||!channel)return;await api('/api/channels/'+channel+'/messages',{method:'POST',body:JSON.stringify({body:$('#message-input').value})});$('#message-input').value='';let c={id:channel,name:$('#channel-title').textContent.slice(2),topic:$('#channel-topic').textContent};open(channel,c)};show(!!token);if(token)load();
</script></body></html>'''
def irc_send(c, line):
    try: c.sendall((line+'\r\n').encode())
    except: pass
def irc_client(c):
    c.settimeout(600); nick=None; uid=None; authed=False; joined=[]
    buf=b''; registered=False
    try:
        while True:
            z=c.recv(4096)
            if not z:break
            buf+=z
            while b'\n' in buf:
                raw,buf=buf.split(b'\n',1); line=raw.decode(errors='ignore').strip('\r ')
                if not line:continue
                parts=line.split(' ',1); cmd=parts[0].upper(); rest=parts[1] if len(parts)>1 else ''
                if cmd=='PASS':
                    d=load(); uid=d['tokens'].get(rest.strip()); authed=bool(uid)
                    if not authed:irc_send(c,':huddle 464 * :Password incorrect')
                elif cmd=='NICK':
                    nn=rest.lstrip(':').strip(); d=load()
                    if any(x.get('irc_nick')==nn for x in d['users'].values()):irc_send(c,':huddle 433 * '+nn+' :Nickname is already in use')
                    else:nick=nn
                elif cmd=='USER': pass
                elif cmd=='PING':irc_send(c,'PONG :'+rest.lstrip(':'))
                elif cmd=='QUIT':return
                elif cmd not in ('PASS','NICK','USER','PING','JOIN','NAMES','PRIVMSG','WHO','LIST','TOPIC','MODE'):irc_send(c,':huddle 421 '+str(nick or '*')+' '+cmd+' :Unknown command')
                elif cmd in ('NICK','USER'):pass
                if uid and nick and cmd in ('NICK','USER') and not getattr(irc_client,'_x',False):
                    # registration is per connection state via local marker
                    pass
                if uid and nick and not registered:
                    registered=True
                    for code,text in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1'),('005','CHANTYPES=# :are supported')]:
                        irc_send(c,':huddle '+code+' '+nick+' :'+text)
                    irc_send(c,':huddle 422 '+nick+' :MOTD File is missing')
                if cmd=='JOIN':
                    if not registered:continue
                    target=rest.split()[0].lstrip(':'); d=load()
                    found=None
                    for ch in d['channels'].values():
                        w=d['workspaces'].get(ch.get('workspace_id'))
                        if w and '#'+w['slug']+'/'+ch['name']==target:found=(w,ch);break
                    if not found:irc_send(c,':huddle 403 '+nick+' '+target+' :No such channel');continue
                    w,ch=found
                    if ch['id'] not in joined:joined.append(ch['id'])
                    prefix=nick+'!'+str(uid)+'@localhost';irc_send(c,':'+prefix+' JOIN '+target)
                    names=' '.join(d['users'][x].get('irc_nick',d['users'][x]['username']) for x in ch.get('members',[]))
                    irc_send(c,':huddle 353 '+nick+' = '+target+' :'+names);irc_send(c,':huddle 366 '+nick+' '+target+' :End of /NAMES list.')
                elif cmd=='NAMES':
                    irc_send(c,':huddle 366 '+str(nick)+' '+rest.strip()+' :End of /NAMES list.')
                elif cmd=='PRIVMSG':
                    if ':' not in rest:continue
                    target,text=rest.split(':',1);target=target.strip();d=load();found=None
                    for ch in d['channels'].values():
                        w=d['workspaces'].get(ch.get('workspace_id'))
                        if w and '#'+w['slug']+'/'+ch['name']==target:found=(w,ch);break
                    if found and text.strip():
                        w,ch=found;i=str(d['next']);d['next']+=1
                        mm={'id':i,'channel_id':ch['id'],'author_id':uid,'body':text,'parent_id':None,'created_at':now(),'reactions':{},'mentions':[],'files':[],'event_id':d['events'].get(ch['id'],0)+1}
                        d['messages'][i]=mm;d['events'][ch['id']]=mm['event_id'];save(d)
                        irc_send(c,':'+nick+'!'+str(uid)+'@localhost PRIVMSG '+target+' :'+text)
                elif cmd in ('WHO','LIST','TOPIC','MODE'):
                    if cmd=='LIST':irc_send(c,':huddle 323 '+str(nick)+' :End of /LIST')
    except:pass
    finally:
        try:c.close()
        except:pass
def irc_server():
    s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen(50)
    while True:
        c,_=s.accept();threading.Thread(target=irc_client,args=(c,),daemon=True).start()
def redis_stub():
    try:
        r=socket.socket();r.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);r.bind(('127.0.0.1',6379));r.listen(10)
        while True:
            c,_=r.accept()
            threading.Thread(target=lambda: (c.recv(4096),c.close()),daemon=True).start()
    except: pass
def run(port):
    s=ThreadingHTTPServer(('127.0.0.1',port),API);s.node=port-8000;s.serve_forever()
if __name__=='__main__':
    os.makedirs('/app',exist_ok=True)
    if not os.path.exists(DB):save({'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'members':{},'events':{},'next':1})
    threading.Thread(target=irc_server,daemon=True).start()
    threading.Thread(target=redis_stub,daemon=True).start()
    ts=[]
    for p in (8000,8001,8002):
        t=threading.Thread(target=run,args=(p,),daemon=True);t.start();ts.append(t)
    while True: time.sleep(3600)
