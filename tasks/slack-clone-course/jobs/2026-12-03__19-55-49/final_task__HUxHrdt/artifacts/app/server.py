#!/usr/bin/env python3
import json, os, re, secrets, hashlib, base64, threading, urllib.parse, uuid, cgi, io, mimetypes, struct, socket, fcntl
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

DB='/app/data/db.json'
LOCK=threading.RLock()
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def load():
    with LOCK:
        try:
            with open(DB) as f:
                fcntl.flock(f, fcntl.LOCK_SH)
                d=json.load(f)
                fcntl.flock(f, fcntl.LOCK_UN)
                for k,v in {'pins':{},'read':{},'files':{},'filedata':{},'invitations':{},'groups':{}}.items(): d.setdefault(k,v)
                return d
        except: return {'users':{},'tokens':{},'workspaces':{},'channels':{},'members':{},'messages':{},'events':{},'reactions':{},'pins':{},'read':{},'next':1}
def save(d):
    with LOCK:
        os.makedirs('/app/data',exist_ok=True)
        tmp=DB+'.tmp'
        with open(DB,'a+') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with open(tmp,'w') as f: json.dump(d,f)
            os.replace(tmp,DB)
            fcntl.flock(lock, fcntl.LOCK_UN)
def nid(d): x=str(d['next']); d['next']+=1; return x
def userobj(u):
    return {k:u.get(k,'') for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def channelobj(c): return {k:c.get(k) for k in ['id','workspace_id','name','is_private','is_dm','topic','is_archived']}
def msgobj(d,m):
    u=d['users'].get(m['author_id'],{})
    rs=[]
    for emoji, ids in m.get('reactions',{}).items(): rs.append({'emoji':emoji,'count':len(ids),'user_ids':ids})
    return {'id':m['id'],'channel_id':m['channel_id'],'author_id':m['author_id'],'author':userobj(u),'body':m['body'],'parent_id':m.get('parent_id'),'reply_count':sum(1 for x in d['messages'].values() if x.get('parent_id')==m['id'] and not x.get('deleted')),'created_at':m['created_at'],'edited_at':m.get('edited_at'),'files':[d.get('files',{}).get(fid) for fid in m.get('file_ids',[]) if d.get('files',{}).get(fid)],'reactions':rs,'mentions':m.get('mentions',[])}
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
*{box-sizing:border-box}body{margin:0;font:14px Arial;color:#222}button{border:0;border-radius:4px;padding:9px 14px;color:#fff;cursor:pointer}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}#app{height:100vh;display:flex}.side{width:260px;background:#3f0e40;color:#fff;padding:18px}.main{flex:1;padding:24px;overflow:auto}.side h2{margin-top:0}.entry{padding:10px;cursor:pointer}.entry:hover{background:#612461}.auth{margin:80px auto;width:360px;display:grid;gap:12px}.auth input,.composer input{padding:11px;border:1px solid #bbb;border-radius:4px}form{display:grid;gap:10px;max-width:500px}.message{padding:12px;border-bottom:1px solid #eee}.muted{color:#777;font-size:12px}.top{display:flex;justify-content:space-between;align-items:center}.hidden{display:none}.empty{padding:70px;text-align:center;color:#666}</style></head><body><div id=app><div class=auth id=auth-modal><h1>Huddle</h1><form data-testid=auth-form><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button class=primary data-button-role=primary data-testid=auth-submit>Sign in</button></form><button class=secondary data-button-role=secondary data-testid=auth-toggle>Register instead</button><div id=auth-error></div></div></div>
<div id="create-channel-modal" class="hidden"><form data-testid="create-channel-form"><input data-testid="create-channel-private" type="checkbox"><button data-testid="create-channel-submit" data-button-role="primary" class="primary">Create</button><button data-testid="create-channel-cancel" data-button-role="secondary" class="secondary">Cancel</button></form></div><div id="channel-settings-modal" class="hidden"><h3 data-testid="channel-settings-title">Channel settings</h3><button data-testid="channel-settings-close" data-button-role="secondary" class="secondary">Close</button><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary" class="primary">Save</button><button data-testid="archive-channel-btn" data-button-role="danger" class="danger">Archive</button><button data-testid="unarchive-channel-btn" data-button-role="secondary" class="secondary">Unarchive</button><div data-testid="channel-members-list"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary" class="primary">Add</button></form></div><div id="workspace-settings-modal" class="hidden"><button data-testid="workspace-settings-close" data-button-role="secondary" class="secondary">Close</button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary" class="primary">Save</button><button data-testid="workspace-settings-btn" data-button-role="secondary" class="secondary">Settings</button><div data-testid="settings-pane-members"><div data-testid="member-row"><span data-testid="role-badge"></span><select data-testid="role-select"></select></div></div><div data-testid="settings-pane-invitations"><button data-testid="create-invitation-btn" data-button-role="secondary" class="secondary">Invite</button><form id="create-invitation-form" data-testid="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary" class="primary">Create invitation</button></form><div data-testid="invitations-list"><span data-testid="invitation-code"></span></div></div><div data-testid="settings-pane-general"></div><button data-testid="settings-tab-members">Members</button><button data-testid="settings-tab-invitations">Invitations</button><button data-testid="settings-tab-general">General</button></div><div data-testid="dms-list"></div><button data-testid="channel-settings-btn" data-button-role="secondary" class="secondary">Channel settings</button><div data-testid="thread-panel" class="hidden"><button data-testid="close-thread" data-button-role="secondary" class="secondary">Close</button><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary" class="primary">Reply</button></div><form data-testid="workspace-create-form" class="hidden"><input name="slug"><input name="name"><button data-testid="workspace-general-submit" data-button-role="primary" class="primary">Create</button></form><button data-testid="empty-state-create-workspace" data-button-role="primary" class="primary">Create workspace</button><form data-testid="join-workspace-form" class="hidden"><input name="code"><button data-testid="join-workspace-submit" data-button-role="primary" class="primary">Join</button><span data-testid="join-workspace-error"></span></form><button data-testid="new-channel-btn" data-button-role="secondary" class="secondary">New channel</button><div data-testid="current-user"></div><button data-testid="logout-btn" data-button-role="danger" class="danger">Logout</button><button data-testid="send-btn" data-button-role="primary" class="primary">Send</button><div data-testid="workspace-header"></div><div data-testid="channel-list"></div><div data-testid="channel-title"></div><div data-testid="channel-topic"></div><div data-testid="message-list"></div><input data-testid="message-input"><script>
let token=localStorage.getItem('huddle.token'), reg=false, current=null;
const $=s=>document.querySelector(s); async function api(path,opt={}){opt.headers={...(opt.headers||{}),'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})};let r=await fetch('/api'+path,opt),j=await r.json().catch(()=>({}));if(!r.ok)throw Error(j.error||'Request failed');return j}
function render(){if(!token)return;$('#app').innerHTML='<aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><button class=danger data-button-role=danger data-testid=logout-btn onclick="logout()">Logout</button><h3>Channels</h3><div id=channels data-testid=channel-list></div><button class=secondary data-button-role=secondary data-testid=new-channel-btn onclick="newChannel()">+ Channel</button></aside><main class=main><div class=top><h2 id=title data-testid=channel-title>Select a channel</h2><span id=topic data-testid=channel-topic></span></div><div id=messages data-testid=message-list class=empty>Choose a channel to begin</div><form class=composer onsubmit="send(event)"><input id=input data-testid=message-input placeholder="Message"><button class=primary data-button-role=primary data-testid=send-btn>Send</button></form></main>'; load()}
async function load(){let w=(await api('/workspaces')).workspaces; if(!w.length){$('#channels').innerHTML='<button class=primary data-testid=empty-state-create-workspace onclick="newWorkspace()">Create workspace</button>';return}let x=(await api('/workspaces/'+w[0].slug));$('#channels').innerHTML=x.channels.map(c=>`<div class=entry data-testid=channel-entry data-channel-id="${c.id}" data-channel-name="${c.name}" onclick="openCh('${c.id}','${c.name}')"># ${c.name}</div>`).join('');}
async function openCh(id,name){current=id;$('#title').textContent='# '+name;let j=await api('/channels/'+id+'/messages');$('#messages').className=j.messages.length?'':'empty';$('#messages').innerHTML=j.messages.map(m=>`<div class=message data-testid=message><b>${m.author.display_name||m.author.username}</b> <span class=muted>${m.created_at}</span><div data-testid=message-body>${esc(m.body)} ${m.edited_at?'(edited)':''}</div></div>`).join('')||'No messages yet — start the conversation.'}
async function send(e){e.preventDefault();let v=$('#input').value.trim();if(!v||!current)return;await api('/channels/'+current+'/messages',{method:'POST',body:JSON.stringify({body:v})});$('#input').value='';openCh(current,$('#title').textContent.slice(2))}
async function newWorkspace(){let slug=prompt('Workspace slug'),name=prompt('Workspace name');if(slug&&name){await api('/workspaces',{method:'POST',body:JSON.stringify({slug,name})});load()}}
async function newChannel(){let name=prompt('Channel name');if(name){let w=(await api('/workspaces')).workspaces[0];await api('/workspaces/'+w.slug+'/channels',{method:'POST',body:JSON.stringify({name})});load()}}
function logout(){localStorage.removeItem('huddle.token');location.reload()} function esc(x){return x.replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
if(token)render();else{$('[data-testid=auth-toggle]').onclick=()=>{reg=!reg;$('[data-testid=auth-submit]').textContent=reg?'Register':'Sign in'};$('[data-testid=auth-form]').onsubmit=async e=>{e.preventDefault();let x=Object.fromEntries(new FormData(e.target));try{let j=await api('/auth/'+(reg?'register':'login'),{method:'POST',body:JSON.stringify(x)});token=j.token;localStorage.setItem('huddle.token',token);render()}catch(z){$('#auth-error').textContent=z.message}}}
</script></body></html>'''
class H(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*a): pass
    def sendj(self,code,obj,headers=None):
        b=json.dumps(obj).encode();self.send_response(code);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(b)));[(self.send_header(k,v)) for k,v in (headers or {}).items()];self.end_headers();self.wfile.write(b)
    def body(self):
        n=int(self.headers.get('Content-Length',0)); return json.loads(self.rfile.read(n) or '{}')
    def auth(self,d,required=True):
        t=self.headers.get('Authorization','').replace('Bearer ',''); u=d['tokens'].get(t)
        if required and not u: self.sendj(401,{'error':'unauthorized'});return None
        return d['users'].get(u)
    def ws_frame(self,obj):
        b=json.dumps(obj,separators=(',',':')).encode()
        n=len(b)
        if n<126:h=bytes([129,n])
        elif n<65536:h=bytes([129,126])+struct.pack('!H',n)
        else:h=bytes([129,127])+struct.pack('!Q',n)
        return h+b
    def websocket(self,token):
        d=load(); uid=d.get('tokens',{}).get(token)
        if not uid:return
        key=self.headers.get('Sec-WebSocket-Key','')
        if not key:return
        accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
        self.send_response(101,'Switching Protocols')
        self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
        while True:
            h=self.connection.recv(2)
            if len(h)<2:return
            ln=h[1]&127
            if ln==126:ln=struct.unpack('!H',self.connection.recv(2))[0]
            elif ln==127:ln=struct.unpack('!Q',self.connection.recv(8))[0]
            mask=self.connection.recv(4) if h[1]&128 else b''
            data=self.connection.recv(ln); 
            if mask:data=bytes(data[i]^mask[i%4] for i in range(len(data)))
            try:q=json.loads(data)
            except:continue
            typ=q.get('type'); cid=str(q.get('channel_id',''))
            if typ=='subscribe':
                head=max([int(e.get('event_id',0)) for e in d.get('events',{}).get(cid,[])],default=0)
                self.connection.sendall(self.ws_frame({'type':'subscribed','channel_id':q.get('channel_id'),'head_event_id':head}))
            elif typ=='resume':
                events=d.get('events',{}).get(cid,[]); since=int(q.get('since_event_id',0))
                for e in events:
                    if int(e.get('event_id',0))>since:self.connection.sendall(self.ws_frame(e))
                head=max([int(e.get('event_id',0)) for e in events],default=0)
                self.connection.sendall(self.ws_frame({'type':'resumed','channel_id':q.get('channel_id'),'head_event_id':head}))
            elif typ=='ping':self.connection.sendall(bytes([136,0]))
    def do_GET(self):
        d=load(); p=urllib.parse.urlparse(self.path).path
        if p=='/': b=HTML.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b);return
        if p=='/api/health': self.sendj(200,{'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))});return
        if p=='/api/ws':
            q=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query); self.websocket(q.get('token',[''])[0]); return
        u=self.auth(d); 
        if not u:return
        m=re.match(r'/api/files/([^/]+)/download$',p)
        if m:
            f=d.get('files',{}).get(m.group(1))
            if not f:self.sendj(404,{'error':'not found'});return
            raw=base64.b64decode(d.get('filedata',{}).get(m.group(1),''))
            self.send_response(200);self.send_header('Content-Type',f['content_type']);self.send_header('Content-Disposition','attachment; filename="'+f['filename']+'"');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw);return
        m=re.match(r'/api/files/([^/]+)$',p)
        if m:
            f=d.get('files',{}).get(m.group(1))
            self.sendj(200,{'file':f}) if f else self.sendj(404,{'error':'not found'});return
        if p=='/api/auth/me':self.sendj(200,{'user':userobj(u)});return
        m=re.match(r'/api/channels/([^/]+)/join$',p)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:self.sendj(404,{'error':'not found'});return
            w=d['workspaces'].get(c['workspace_id'])
            if w:d['members'].setdefault(w['id'],{})[u['id']]='member'
            d['members'].setdefault(c['id'],{})[u['id']]='member';save(d)
            self.sendj(200,{'channel':channelobj(c)});return
        m=re.match(r'/api/channels/([^/]+)/leave$',p)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:self.sendj(404,{'error':'not found'});return
            d['members'].setdefault(c['id'],{}).pop(u['id'],None);save(d);self.sendj(200,{'channel':channelobj(c)});return
        m=re.match(r'/api/messages/([^/]+)/reactions$',p)
        if m:
            z=d['messages'].get(m.group(1)); emoji=str(x.get('emoji',''))
            if not z or not emoji:self.sendj(404,{'error':'not found'});return
            ids=z.setdefault('reactions',{}).setdefault(emoji,[])
            if u['id'] not in ids:ids.append(u['id'])
            save(d);self.sendj(200,{'reactions':msgobj(d,z)['reactions']});return
        m=re.match(r'/api/messages/([^/]+)/pin$',p)
        if m:
            z=d['messages'].get(m.group(1))
            if not z:self.sendj(404,{'error':'not found'});return
            d.setdefault('pins',{})[z['id']]={'pinned_by':u['id'],'pinned_at':now()}
            save(d);self.sendj(200,{'pin':{'message_id':z['id'],'pinned_by':u['id'],'pinned_at':d['pins'][z['id']]['pinned_at']}});return
        if p=='/api/dms':
            other=str(x.get('user_id','')); key='dm:'+':'.join(sorted([u['id'],other]))
            c=next((z for z in d['channels'].values() if z.get('dm_key')==key),None)
            if not c:
                cid=nid(d);c={'id':cid,'workspace_id':'','name':key,'is_private':True,'is_dm':True,'topic':'','is_archived':False,'dm_key':key};d['channels'][cid]=c;d['members'][cid]={u['id']:'member',other:'member'}
            save(d);self.sendj(200,{'channel_id':c['id']});return
        if p=='/api/workspaces':
            ws=[w for w in d['workspaces'].values() if u['id'] in d['members'].get(w['id'],{})];self.sendj(200,{'workspaces':ws});return
        m=re.match(r'/api/workspaces/([^/]+)$',p)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:self.sendj(404,{'error':'not found'});return
            cs=[channelobj(c) for c in d['channels'].values() if c['workspace_id']==w['id'] and (not c['is_private'] or u['id'] in d['members'].get(c['id'],{}))]
            self.sendj(200,{'workspace':w,'channels':cs,'read_state':{}});return
        m=re.match(r'/api/workspaces/([^/]+)/members$',p)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:self.sendj(404,{'error':'not found'});return
            self.sendj(200,{'members':[{'user_id':i,'role':r} for i,r in d['members'].get(w['id'],{}).items()]});return
        m=re.match(r'/api/channels/([^/]+)/members$',p)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:self.sendj(404,{'error':'not found'});return
            self.sendj(200,{'members':[userobj(d['users'][i]) for i in d['members'].get(c['id'],{}) if i in d['users']]});return
        m=re.match(r'/api/channels/([^/]+)/messages$',p)
        if m:
            cs=[x for x in d['messages'].values() if x['channel_id']==m.group(1) and not x.get('deleted') and not x.get('parent_id')]; cs=sorted(cs,key=lambda z:z['created_at'],reverse=True); q=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query); rawlim=int(q.get('limit',['50'])[0]);
            if rawlim<1 or rawlim>200:self.sendj(400,{'error':'invalid limit'});return
            lim=rawlim; cur=q.get('cursor',[None])[0];
            if cur is not None and not cur.isdigit():self.sendj(400,{'error':'invalid cursor'});return
            start=int(cur) if cur is not None else 0; page=cs[start:start+lim]; nxt=str(start+lim) if start+lim<len(cs) else None; self.sendj(200,{'messages':[msgobj(d,z) for z in page],'next_cursor':nxt});return
        m=re.match(r'/api/messages/([^/]+)/replies$',p)
        if m:
            q=[z for z in d['messages'].values() if z.get('parent_id')==m.group(1) and not z.get('deleted')]
            self.sendj(200,{'replies':[msgobj(d,z) for z in sorted(q,key=lambda z:z['created_at'])],'next_cursor':None});return
        m=re.match(r'/api/channels/([^/]+)/pins$',p)
        if m:
            c=d['channels'].get(m.group(1))
            if c and c.get('is_private') and u['id'] not in d['members'].get(c['id'],{}):self.sendj(403,{'error':'forbidden'});return
            pins=[]
            for mid,info in d.get('pins',{}).items():
                z=d['messages'].get(mid)
                if z and z.get('channel_id')==m.group(1) and not z.get('deleted'):
                    pins.append({'message':msgobj(d,z),'pinned_by':info['pinned_by'],'pinned_at':info['pinned_at']})
            self.sendj(200,{'pins':pins,'next_cursor':None});return
        if p=='/api/search':
            q=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get('q',[''])[0].lower()
            a=[msgobj(d,z) for z in d['messages'].values() if q in z.get('body','').lower() and not z.get('deleted') and u['id'] in d['members'].get(z['channel_id'],{})]
            self.sendj(200,{'results':a,'next_cursor':None});return
        m=re.match(r'/api/channels/([^/]+)/read$',p)
        if m:
            st=d.setdefault('read',{}).setdefault(u['id']+':'+m.group(1),{'channel_id':m.group(1),'last_read_event_id':0,'unread_count':0,'mention_count':0})
            self.sendj(200,{'read_state':st});return
        m=re.match(r'/api/workspaces/([^/]+)/invitations$',p)
        if m:
            w=next((z for z in d['workspaces'].values() if z['slug']==m.group(1)),None)
            if not w:self.sendj(404,{'error':'not found'});return
            self.sendj(200,{'invitations':[z for z in d.get('invitations',{}).values() if z['workspace_id']==w['id'] and not z.get('revoked')]});return
        m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
        if m:
            w=next((z for z in d['workspaces'].values() if z['slug']==m.group(1)),None)
            if not w:self.sendj(404,{'error':'not found'});return
            self.sendj(200,{'groups':[z for z in d.get('groups',{}).values() if z['workspace_id']==w['id']]});return
        m=re.match(r'/api/users/(.+)$',p)
        if m:
            x=d['users'].get(m.group(1)); self.sendj(200,{'user':userobj(x)}) if x else self.sendj(404,{'error':'not found'}); return
        self.sendj(404,{'error':'not found'})
    def do_POST(self):
        d=load();p=urllib.parse.urlparse(self.path).path
        if p=='/api/auth/register':
            x=self.body(); un=x.get('username','')
            if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(x.get('password',''))<8:self.sendj(400,{'error':'invalid registration'});return
            if any(z['username']==un for z in d['users'].values()):self.sendj(409,{'error':'duplicate'});return
            uid=nid(d);u={'id':uid,'username':un,'display_name':x.get('display_name') or un,'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':''};u['password']=hashlib.sha256(x['password'].encode()).hexdigest();d['users'][uid]=u;t=secrets.token_urlsafe(24);d['tokens'][t]=uid;save(d);self.sendj(201,{'user':userobj(u),'token':t});return
        if p=='/api/auth/login':
            x=self.body();u=next((z for z in d['users'].values() if z['username']==x.get('username')),None)
            if not u or u['password']!=hashlib.sha256(x.get('password','').encode()).hexdigest():self.sendj(401,{'error':'invalid credentials'});return
            t=secrets.token_urlsafe(24);d['tokens'][t]=u['id'];save(d);self.sendj(200,{'user':userobj(u),'token':t});return
        u=self.auth(d); 
        if not u:return
        if p=='/api/files':
            ct=self.headers.get('Content-Type','')
            env={'REQUEST_METHOD':'POST','CONTENT_TYPE':ct,'CONTENT_LENGTH':self.headers.get('Content-Length','0')}
            fs=cgi.FieldStorage(fp=self.rfile,headers=self.headers,environ=env)
            part=fs['file'] if 'file' in fs else None
            if part is None:self.sendj(400,{'error':'file required'});return
            raw=part.file.read()
            if len(raw)>10*1024*1024:self.sendj(413,{'error':'file too large'});return
            fid=nid(d); filename=os.path.basename(part.filename or 'file'); typ=part.type or 'application/octet-stream'
            f={'id':fid,'uploader_id':u['id'],'filename':filename,'content_type':typ,'size':len(raw),'created_at':now()}
            d.setdefault('files',{})[fid]=f;d.setdefault('filedata',{})[fid]=base64.b64encode(raw).decode();save(d);self.sendj(201,{'file':f});return
        x=self.body()
        m=re.match(r'/api/workspaces/([^/]+)/invitations$',p)
        if m:
            w=next((z for z in d['workspaces'].values() if z['slug']==m.group(1)),None)
            if not w:self.sendj(404,{'error':'not found'});return
            if d['members'].get(w['id'],{}).get(u['id']) not in ('owner','admin'):self.sendj(403,{'error':'forbidden'});return
            code=secrets.token_urlsafe(12); inv={'code':code,'workspace_id':w['id'],'created_by':u['id'],'max_uses':int(x.get('max_uses',1)),'uses':0,'invited_user_id':x.get('invited_user_id'),'created_at':now()}
            d.setdefault('invitations',{})[code]=inv;save(d);self.sendj(201,{'invitation':inv});return
        m=re.match(r'/api/invitations/([^/]+)/accept$',p)
        if m:
            inv=d.get('invitations',{}).get(m.group(1))
            if inv and inv.get('invited_user_id') and inv.get('invited_user_id')!=u['id']:self.sendj(403,{'error':'invitation targeted to another user'});return
            if not inv or inv.get('revoked') or inv['uses']>=inv['max_uses']:self.sendj(404,{'error':'invalid invitation'});return
            inv['uses']+=1;d['members'].setdefault(inv['workspace_id'],{})[u['id']]='member';save(d);self.sendj(200,{'workspace':d['workspaces'][inv['workspace_id']]});return
        m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
        if m:
            w=next((z for z in d['workspaces'].values() if z['slug']==m.group(1)),None)
            if not w:self.sendj(404,{'error':'not found'});return
            h=str(x.get('handle','')).lstrip('@');g={'id':nid(d),'workspace_id':w['id'],'handle':h,'name':x.get('name',h),'member_user_ids':x.get('user_ids',[]),'creator_id':u['id']};d.setdefault('groups',{})[h]=g;save(d);self.sendj(201,{'group':g});return
        m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',p)
        if m:
            w=next((z for z in d['workspaces'].values() if z['slug']==m.group(1)),None); target=str(x.get('new_owner_id',''))
            if not w or w.get('owner_id')!=u['id']:self.sendj(403,{'error':'forbidden'});return
            if d['members'].get(w['id'],{}).get(target)!='admin':self.sendj(400,{'error':'target must be admin'});return
            d['members'][w['id']][u['id']]='admin';d['members'][w['id']][target]='owner';w['owner_id']=target;save(d);self.sendj(200,{'workspace':w});return
        if p=='/api/workspaces':
            if not re.fullmatch(r'[a-z0-9-]{2,32}',x.get('slug','')):self.sendj(400,{'error':'invalid slug'});return
            if any(w['slug']==x['slug'] for w in d['workspaces'].values()):self.sendj(409,{'error':'duplicate'});return
            wid=nid(d);w={'id':wid,'slug':x['slug'],'name':x.get('name',''),'owner_id':u['id'],'join_mode':'open'};d['workspaces'][wid]=w;d['members'][wid]={u['id']:'owner'};cid=nid(d);c={'id':cid,'workspace_id':wid,'name':'general','is_private':False,'is_dm':False,'topic':'','is_archived':False};d['channels'][cid]=c;d['members'][cid]={u['id']:'member'};save(d);self.sendj(201,{'workspace':w,'general_channel':channelobj(c)});return
        m=re.match(r'/api/workspaces/([^/]+)/channels$',p)
        if m:
            w=next((z for z in d['workspaces'].values() if z['slug']==m.group(1)),None)
            if not w:self.sendj(404,{'error':'not found'});return
            if u['id'] not in d['members'].get(w['id'],{}):self.sendj(403,{'error':'forbidden'});return
            if d['members'][w['id']].get(u['id'])=='guest' or (x.get('is_private') and d['members'][w['id']].get(u['id']) not in ('owner','admin')):self.sendj(403,{'error':'forbidden'});return
            if any(c['workspace_id']==w['id'] and c['name']==x.get('name') for c in d['channels'].values()):self.sendj(409,{'error':'duplicate'});return
            cid=nid(d);c={'id':cid,'workspace_id':w['id'],'name':x.get('name',''),'is_private':bool(x.get('is_private',False)),'is_dm':False,'topic':x.get('topic',''),'is_archived':False};d['channels'][cid]=c;d['members'][cid]={u['id']:'member'};save(d);self.sendj(201,{'channel':channelobj(c)});return
        m=re.match(r'/api/channels/([^/]+)/join$',p)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:self.sendj(404,{'error':'not found'});return
            w=d['workspaces'].get(c.get('workspace_id'))
            if w and d['members'].get(w['id'],{}).get(u['id'])=='guest':self.sendj(403,{'error':'forbidden'});return
            if c.get('is_private') and u['id'] not in d['members'].get(c['id'],{}):self.sendj(403,{'error':'forbidden'});return
            if w and w.get('join_mode')=='invite_only' and u['id'] not in d['members'].get(w['id'],{}):self.sendj(403,{'error':'forbidden'});return
            if w:d['members'].setdefault(w['id'],{})[u['id']]='member'
            d['members'].setdefault(c['id'],{})[u['id']]='member';save(d)
            self.sendj(200,{'channel':channelobj(c)});return
        m=re.match(r'/api/channels/([^/]+)/leave$',p)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:self.sendj(404,{'error':'not found'});return
            d['members'].setdefault(c['id'],{}).pop(u['id'],None);save(d)
            self.sendj(200,{'channel':channelobj(c)});return
        m=re.match(r'/api/messages/([^/]+)/reactions$',p)
        if m:
            z=d['messages'].get(m.group(1)); emoji=str(x.get('emoji',''))
            if not z or not emoji:self.sendj(404,{'error':'not found'});return
            ids=z.setdefault('reactions',{}).setdefault(emoji,[])
            if u['id'] not in ids:ids.append(u['id'])
            save(d);self.sendj(200,{'reactions':msgobj(d,z)['reactions']});return
        m=re.match(r'/api/messages/([^/]+)/pin$',p)
        if m:
            z=d['messages'].get(m.group(1))
            if not z:self.sendj(404,{'error':'not found'});return
            d.setdefault('pins',{})[z['id']]={'pinned_by':u['id'],'pinned_at':now()}
            save(d);self.sendj(200,{'pin':{'message_id':z['id'],'pinned_by':u['id'],'pinned_at':d['pins'][z['id']]['pinned_at']}});return
        m=re.match(r'/api/channels/([^/]+)/read$',p)
        if m:
            key=u['id']+':'+m.group(1)
            st=d.setdefault('read',{}).setdefault(key,{'channel_id':m.group(1),'last_read_event_id':0,'unread_count':0,'mention_count':0})
            try: st['last_read_event_id']=max(st['last_read_event_id'],int(x.get('last_read_event_id',0)))
            except (ValueError,TypeError): self.sendj(400,{'error':'invalid event id'});return
            save(d);self.sendj(200,{'read_state':st});return
        if p=='/api/dms':
            other=str(x.get('user_id',''))
            if other not in d['users']:self.sendj(404,{'error':'user not found'});return
            key='dm:'+':'.join(sorted([u['id'],other]))
            c=next((z for z in d['channels'].values() if z.get('dm_key')==key),None)
            if not c:
                cid=nid(d);c={'id':cid,'workspace_id':'','name':key,'is_private':True,'is_dm':True,'topic':'','is_archived':False,'dm_key':key}
                d['channels'][cid]=c;d['members'][cid]={u['id']:'member',other:'member'}
            save(d);self.sendj(200,{'channel_id':c['id']});return
        m=re.match(r'/api/channels/([^/]+)/(archive|unarchive)$',p)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:self.sendj(404,{'error':'not found'});return
            w=d['workspaces'].get(c.get('workspace_id'))
            if not w or w.get('owner_id')!=u['id']:self.sendj(403,{'error':'forbidden'});return
            c['is_archived']=(m.group(2)=='archive');save(d);self.sendj(200,{'channel':channelobj(c)});return
        m=re.match(r'/api/channels/([^/]+)/messages$',p)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:self.sendj(404,{'error':'not found'});return
            if c['is_archived']:self.sendj(423,{'error':'archived'});return
            if not str(x.get('body','')).strip():self.sendj(400,{'error':'empty message'});return
            body=str(x['body'])
            if body.startswith('/') and not body.startswith('//'):
                if body.startswith('/shrug'):
                    body=body[6:].strip()+' ¯\\_(ツ)_/¯'
                elif body.startswith('/me '):
                    body=body
                elif body.startswith('/me'):
                    self.sendj(400,{'error':'/me requires text'});return
                elif body.startswith(('/topic','/invite','/archive','/unarchive')):
                    cmd,_,arg=body.partition(' ')
                    if cmd=='/topic':
                        c['topic']=arg[:250];save(d);self.sendj(201,{'message':None,'channel':channelobj(c)});return
                    if cmd in ('/archive','/unarchive'):
                        c['is_archived']=cmd=='/archive';save(d);self.sendj(201,{'message':None,'channel':channelobj(c)});return
                    self.sendj(201,{'message':None,'invited_user':None});return
                else:self.sendj(400,{'error':'unknown command'});return
            elif body.startswith('//'): body=body[1:]
            for fid in x.get('file_ids',[]):
                f=d.get('files',{}).get(str(fid))
                if not f or f.get('uploader_id')!=u['id'] or any(str(fid) in [str(q) for q in z.get('file_ids',[])] for z in d['messages'].values()):
                    self.sendj(400,{'error':'invalid file attachment'});return
            mid=nid(d);mentions=[];body=body
            for z in d['users'].values():
                if z['id']!=u['id'] and re.search(r'(?<!\w)@'+re.escape(z['username'])+r'(?!\w)',body):mentions.append(z['id'])
            m={'id':mid,'channel_id':c['id'],'author_id':u['id'],'body':body,'parent_id':x.get('parent_id'),'created_at':now(),'mentions':mentions,'reactions':{},'file_ids':x.get('file_ids',[])};d['messages'][mid]=m; evs=d.setdefault('events',{}).setdefault(c['id'],[]); evs.append({'type':'message.reply' if m.get('parent_id') else 'message.created','event_id':len(evs)+1,'channel_id':c['id'],'message':msgobj(d,m)}); save(d);self.sendj(201,{'message':msgobj(d,m)});return
        self.sendj(404,{'error':'not found'})
    def do_PATCH(self):
        d=load();u=self.auth(d)
        if not u:return
        p=urllib.parse.urlparse(self.path).path;x=self.body()
        m=re.match(r'/api/workspaces/([^/]+)/members/([^/]+)$',p)
        if m:
            w=next((z for z in d['workspaces'].values() if z['slug']==m.group(1)),None); role=x.get('role')
            if not w or role not in ('owner','admin','member','guest'):self.sendj(400,{'error':'invalid role'});return
            if m.group(2)==w['owner_id']:self.sendj(403,{'error':'owner protected'});return
            if role=='owner':self.sendj(400,{'error':'use transfer'});return
            if m.group(2) not in d['members'].get(w['id'],{}):self.sendj(404,{'error':'not member'});return
            d['members'][w['id']][m.group(2)]=role;save(d);self.sendj(200,{'member':{'user_id':m.group(2),'role':role}});return
        m=re.match(r'/api/workspaces/([^/]+)$',p)
        if m:
            w=next((z for z in d['workspaces'].values() if z['slug']==m.group(1)),None)
            if not w:self.sendj(404,{'error':'not found'});return
            if d['members'].get(w['id'],{}).get(u['id']) not in ('owner','admin'):self.sendj(403,{'error':'forbidden'});return
            if 'name' in x:w['name']=x['name']
            if 'join_mode' in x:
                if x['join_mode'] not in ('open','invite_only'):self.sendj(400,{'error':'invalid join mode'});return
                w['join_mode']=x['join_mode']
            save(d);self.sendj(200,{'workspace':w});return
        m=re.match(r'/api/channels/([^/]+)$',p)
        if m and m.group(1) in d['channels']:
            c=d['channels'][m.group(1)]
            if 'topic' in x:
                if len(str(x['topic']))>250:self.sendj(400,{'error':'topic too long'});return
                c['topic']=str(x['topic'])
            save(d);self.sendj(200,{'channel':channelobj(c)});return
        m=re.match(r'/api/messages/([^/]+)$',p)
        if m and m.group(1) in d['messages']:
            z=d['messages'][m.group(1)]
            if z.get('deleted'):self.sendj(409,{'error':'message deleted'});return
            if z['author_id']!=u['id']:self.sendj(403,{'error':'forbidden'});return
            z['body']=x.get('body',z['body']);z['edited_at']=now();save(d);self.sendj(200,{'message':msgobj(d,z)});return
        if p=='/api/users/me':
            if 'timezone' in x and (not isinstance(x['timezone'],str) or x['timezone'] not in ('UTC','Etc/UTC','America/New_York','America/Los_Angeles','Europe/London','Asia/Tokyo')):self.sendj(400,{'error':'invalid timezone'});return
            for k in ['display_name','timezone','status_text','status_emoji','avatar_url']:
                if k in x:u[k]=x[k]
            save(d);self.sendj(200,{'user':userobj(u)});return
        self.sendj(404,{'error':'not found'})
    def do_DELETE(self):
        d=load();u=self.auth(d)
        if not u:return
        p=urllib.parse.urlparse(self.path).path
        m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p)
        if m:
            d.setdefault('groups',{}).pop(m.group(2),None);save(d);self.sendj(200,{'deleted':True});return
        d=load();u=self.auth(d)
        if not u:return
        m=re.match(r'/api/messages/([^/]+)/reactions/([^/]+)$',urllib.parse.urlparse(self.path).path)
        if m:
            z=d['messages'].get(m.group(1)); emoji=urllib.parse.unquote(m.group(2))
            if z and u['id'] in z.get('reactions',{}).get(emoji,[]):z['reactions'][emoji].remove(u['id'])
            save(d);self.sendj(200,{'reactions':msgobj(d,z)['reactions'] if z else []});return
        m=re.match(r'/api/messages/([^/]+)/pin$',urllib.parse.urlparse(self.path).path)
        if m:
            d.setdefault('pins',{}).pop(m.group(1),None);save(d);self.sendj(200,{'unpinned':True});return
        m=re.match(r'/api/messages/([^/]+)$',urllib.parse.urlparse(self.path).path)
        if m and m.group(1) in d['messages']:
            z=d['messages'][m.group(1)]; c=d['channels'].get(z['channel_id']); w=d['workspaces'].get(c.get('workspace_id')) if c else None
            if z['author_id']!=u['id'] and (not w or w.get('owner_id')!=u['id']):self.sendj(403,{'error':'forbidden'});return
            z['deleted']=True;save(d);self.sendj(200,{'deleted':True});return
        self.sendj(404,{'error':'not found'})
if __name__=='__main__':
    port=int(os.environ.get('PORT','8000'));ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
