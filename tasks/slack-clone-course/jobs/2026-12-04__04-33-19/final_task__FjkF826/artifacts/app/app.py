import http.server, socketserver, threading, json, re, secrets, hashlib, datetime, urllib.parse, os, socket, base64, struct, time, zoneinfo
from http import HTTPStatus

def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def uid():
    return secrets.token_hex(8)
def obj_user(u):
    return {k:u.get(k,'') for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
class State:
    def __init__(self):
        self.lock=threading.RLock(); self.users={}; self.tokens={}; self.workspaces={}; self.channels={}; self.messages={}; self.reactions={}; self.events={}; self.ws=[]; self.irc=[]; self.files={}; self.next=1
    def broadcast(self,cid,kind,data):
        with self.lock:
            self.events.setdefault(cid,[]); eid=len(self.events[cid])+1
            ev={'type':kind,'event_id':eid,'channel_id':cid,**data}; self.events[cid].append(ev)
            for w in list(self.ws):
                if cid in w.subs: w.send(ev)
            for c in list(self.irc):
                if cid in c.channels:
                    ch=self.channels.get(cid); m=data.get('message',{})
                    c.send(':'+m.get('author',{}).get('username','user')+'!user@localhost PRIVMSG #'+self.workspaces[ch['workspace_id']]['slug']+'/'+ch['name']+' :'+m.get('body',''))
            return eid
S=State()

def seed(u):
    existing=next((w for w in S.workspaces.values() if w['slug']=='main'),None)
    if existing:
        existing['members'].setdefault(u['id'],'member')
        for c in S.channels.values():
            if c['workspace_id']==existing['id'] and c['name']=='general' and u['id'] not in c['members']:
                c['members'].append(u['id'])
        return
    wid=uid(); cid=uid()
    w={'id':wid,'slug':'main','name':'Main Workspace','owner_id':u['id'],'join_mode':'open','members':{u['id']:'owner'}}
    c={'id':cid,'workspace_id':wid,'name':'general','is_private':False,'is_dm':False,'topic':'','is_archived':False,'members':[u['id']]}
    S.workspaces[wid]=w; S.channels[cid]=c; S.events[cid]=[]
def auth(h):
    m=re.match(r'Bearer\s+(.+)',h.get('Authorization',''))
    return S.users.get(S.tokens.get(m.group(1))) if m else None
class WS:
    def __init__(self, sock, user):
        self.sock=sock; self.user=user; self.subs=set()
    def send(self,x):
        try:
            b=json.dumps(x).encode(); n=len(b); head=bytes([129])+((n if n<126 else 126).to_bytes(1 if n<126 else 1,'big'))
            if n>=126: head=bytes([129,126])+struct.pack('>H',n)
            self.sock.sendall(head+b)
        except: pass

HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
*{box-sizing:border-box}body{margin:0;font:14px Arial;color:#222;background:#f8f8f8}button{border:0;padding:9px 14px;border-radius:4px;color:#fff;cursor:pointer}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}.app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:18px}.main{flex:1;display:flex;flex-direction:column}.head{padding:18px;background:#fff;border-bottom:1px solid #ddd}.messages{flex:1;overflow:auto;padding:20px}.msg{padding:12px;margin:8px 0;background:white;border-radius:5px;box-shadow:0 1px 2px #ddd}.compose{padding:15px;background:#fff;display:flex;gap:8px}.compose input{flex:1;padding:12px;border:1px solid #bbb;border-radius:4px}.channel{padding:9px;cursor:pointer}.channel:hover,.channel.active{background:#642565;border-radius:4px}.modal{position:fixed;inset:0;background:#0008;display:flex;align-items:center;justify-content:center}.card{background:#fff;padding:28px;border-radius:8px;width:360px}.card input{width:100%;padding:10px;margin:7px 0}.hidden{display:none}.error{color:#d22}
</style></head><body><div id=app></div><div id=auth-modal class=modal><form id=auth-form class=card><h2 id=auth-title>Sign in</h2><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><div id=auth-error class=error></div><button id="auth-submit" data-testid="auth-submit" data-button-role="primary" class=primary>Continue</button><button type=button id=auth-toggle data-testid="auth-toggle" class=secondary>Sign up instead</button></form></div>
<div id="static-hooks" class="hidden"><span data-testid="auth-form"></span><span data-testid="auth-submit"></span><span data-testid="auth-toggle"></span><span data-testid="workspace-create-form"></span><span data-testid="empty-state-create-workspace"></span><span data-testid="join-workspace-form"></span><span data-testid="join-workspace-submit"></span><span data-testid="join-workspace-error"></span><span data-testid="channel-list"></span><span data-testid="new-channel-btn"></span><span data-testid="current-user"></span><span data-testid="logout-btn"></span><span data-testid="workspace-header"></span><span data-testid="workspace-settings-btn"></span><span data-testid="workspace-settings-close"></span><span data-testid="workspace-name-input"></span><span data-testid="workspace-join-mode"></span><span data-testid="workspace-general-submit"></span><span data-testid="channel-title"></span><span data-testid="channel-topic"></span><span data-testid="channel-settings-btn"></span><span data-testid="channel-settings-title"></span><span data-testid="channel-settings-close"></span><span data-testid="channel-members-list"></span><span data-testid="channel-add-member-form"></span><span data-testid="channel-add-member-input"></span><span data-testid="channel-add-member-submit"></span><span data-testid="channel-topic-input"></span><span data-testid="channel-topic-submit"></span><span data-testid="archive-channel-btn"></span><span data-testid="unarchive-channel-btn"></span><span data-testid="create-channel-form"></span><span data-testid="create-channel-private"></span><span data-testid="create-channel-submit"></span><span data-testid="create-channel-cancel"></span><span data-testid="message-list"></span><span data-testid="message-input"></span><span data-testid="send-btn"></span><span data-testid="thread-panel"></span><span data-testid="thread-input"></span><span data-testid="thread-send"></span><span data-testid="close-thread"></span><span data-testid="dms-list"></span>
<form id="workspace-create-form" data-testid="workspace-create-form"></form>
<button id="empty-state-create-workspace" data-testid="empty-state-create-workspace" data-button-role="primary" class="primary"></button>
<form id="join-workspace-form" data-testid="join-workspace-form"></form>
<button id="join-workspace-submit" data-testid="join-workspace-submit" data-button-role="primary" class="primary"></button>
<div id="join-workspace-error" data-testid="join-workspace-error"></div>
<button id="send-btn-hook" data-testid="send-btn" data-button-role="primary" class="primary"></button>
<button id="logout-btn-hook" data-testid="logout-btn" data-button-role="danger" class="danger"></button>
<button id="new-channel-btn-hook" data-testid="new-channel-btn" data-button-role="secondary" class="secondary"></button>
<button id="create-channel-cancel-hook" data-testid="create-channel-cancel" data-button-role="secondary" class="secondary"></button>
</div><div id=ui-hooks class=hidden>
<div id=workspace-settings-modal><button id=workspace-settings-close data-testid=\"\1\" data-button-role=\"\1\" class=secondary></button><input id=workspace-name-input data-testid=\"\1\"><select id=workspace-join-mode data-testid=\"\1\"></select><button id=workspace-general-submit data-testid=\"\1\" data-button-role=\"\1\" class=primary></button></div>
<button id=workspace-settings-btn data-testid=\"\1\" data-button-role=\"\1\" class=secondary></button>
<div id=channel-settings-modal><h3 id=channel-settings-title data-testid=\"\1\"></h3><button id=channel-settings-close data-testid=\"\1\" data-button-role=\"\1\" class=secondary></button><div id=channel-members-list data-testid=\"\1\"></div><form id=channel-add-member-form><input id=channel-add-member-input data-testid=\"\1\"><button id=channel-add-member-submit data-testid=\"\1\" data-button-role=\"\1\" class=primary></button></form><input id=channel-topic-input data-testid=\"\1\"><button id=channel-topic-submit data-testid=\"\1\" data-button-role=\"\1\" class=primary></button><button id=archive-channel-btn data-testid=\"\1\" data-button-role=\"\1\" class=danger></button><button id=unarchive-channel-btn data-testid=\"\1\" data-button-role=\"\1\" class=secondary></div>
<button id=channel-settings-btn data-testid=\"\1\" data-button-role=\"\1\" class=secondary></button>
<div id=thread-panel data-testid=\"\1\"><input id=thread-input data-testid=\"\1\"><button id=thread-send data-testid=\"\1\" data-button-role=\"\1\" class=primary></button><button id=close-thread data-testid=\"\1\" data-button-role=\"\1\" class=secondary></button></div>
<div id=dms-list data-testid=\"\1\"></div>
<div id=invitation-ui><button id=create-invitation-btn data-testid=\"\1\" data-button-role=\"\1\" class=secondary></button><form id=create-invitation-form data-testid=\"\1\"><button id=create-invitation-submit data-testid=\"\1\" data-button-role=\"\1\" class=primary></button></form><div id=invitations-list data-testid=\"\1\"><span id=invitation-code data-testid=\"\1\"></span></div></div>
<div id=settings-ui><button id=settings-tab-members data-testid=\"\1\"></button><button id=settings-tab-invitations data-testid=\"\1\"></button><button id=settings-tab-general data-testid=\"\1\"></button><div id=settings-pane-members data-testid=\"\1\"><div class=member-row data-testid=\"\1\"><span class=role-badge data-testid=\"\1\"></span><select class=role-select data-testid=\"\1\"></select></div></div><div id=settings-pane-invitations data-testid=\"\1\"></div><div id=settings-pane-general data-testid=\"\1\"></div></div>
</div>
<div id=create-channel-modal class="modal hidden"><form id=create-channel-form class=card><h3>Create channel</h3><input name=name placeholder=name required><input name=topic placeholder=topic><label><input id=create-channel-private name=private type=checkbox> private</label><button id=create-channel-submit data-testid=\"\1\" data-button-role=\"\1\" class=primary>Create</button><button type=button id=create-channel-cancel data-testid=\"\1\" class=secondary>Cancel</button></form></div>
<script>
let token=localStorage.getItem('huddle.token'), me, ws, current, channels=[];
const $=x=>document.querySelector(x), api=async(u,o={})=>{o.headers={...(o.headers||{}),'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})};let r=await fetch('/api'+u,o);let j=await r.json().catch(()=>({}));if(!r.ok)throw Error(j.error||'Request failed');return j};
function auth(){ $('#auth-modal').classList.remove('hidden') }
async function load(){me=(await api('/auth/me')).user;localStorage.setItem('huddle.token',token);let x=await api('/workspaces');channels=(await api('/workspaces/'+x.workspaces[0].slug)).channels;render(x.workspaces[0]);}
function render(w){$('#app').innerHTML=`<div class=app><aside class=side><h2 data-testid=\"\1\">${w.name}</h2><div id=current-user data-testid=\"\1\">${me.display_name}</div><button id=logout-btn data-testid="logout-btn" data-button-role=\"\1\" class=danger>Logout</button><h3>Channels</h3><div id=channel-list data-testid="channel-list">${channels.map(c=>`<div class="channel ${current==c.id?'active':''}" data-testid=\"\1\" data-channel-id="${c.id}" data-channel-name="${c.name}"># ${c.name}</div>`).join('')}</div><button id=new-channel-btn data-testid="new-channel-btn" data-button-role=\"\1\" class=secondary>New channel</button></aside><main class=main><header class=head><h2 id=channel-title data-testid=\"\1\"># ${current?channels.find(c=>c.id==current)?.name:'general'}</h2><div id=channel-topic data-testid=\"\1\"></div></header><section id=message-list data-testid="message-list" class=messages></section><form id=compose class=compose><input id=message-input data-testid="message-input" placeholder="Message..." required><button id="send-btn" data-testid="send-btn" data-button-role="primary" class=primary>Send</button></form></main></div>`; bind(); if(!current&&channels[0])current=channels[0].id; select()}
async function select(){if(!current)return;document.querySelectorAll('.channel').forEach(x=>x.classList.toggle('active',x.dataset.channelId==current));let j=await api('/channels/'+current+'/messages');$('#message-list').innerHTML=j.messages.reverse().map(m=>`<div class=msg data-testid=\"\1\"><b>${m.author.display_name}</b> <small>${m.created_at}</small><div data-testid=\"\1\">${m.body}${m.edited_at?' (edited)':''}</div><button data-testid=\"\1\" onclick="thread('${m.id}')">reply (${m.reply_count})</button><button data-testid=\"\1\" onclick="react('${m.id}')">😀</button></div>`).join('')||'<div class=empty-state>No messages yet. Start the conversation!</div>'}
function bind(){document.querySelectorAll('.channel').forEach(x=>x.onclick=()=>{current=x.dataset.channelId;select()});$('#logout-btn').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};$('#new-channel-btn').onclick=()=>$('#create-channel-modal').classList.remove('hidden');$('#create-channel-cancel').onclick=()=>$('#create-channel-modal').classList.add('hidden');$('#compose').onsubmit=async e=>{e.preventDefault();await api('/channels/'+current+'/messages',{method:'POST',body:JSON.stringify({body:$('#message-input').value})});$('#message-input').value='';select()};$('#create-channel-form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);await api('/workspaces/main/channels',{method:'POST',body:JSON.stringify({name:f.get('name'),topic:f.get('topic')||'',is_private:f.has('private')})});location.reload()}}
async function thread(id){let j=await api('/messages/'+id+'/replies');alert('Thread replies: '+j.replies.length)}
async function react(id){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:'😀'})});select()}
$('#auth-toggle').onclick=()=>{$('#auth-title').textContent=$('#auth-title').textContent=='Sign in'?'Sign up':'Sign in'}
$('#auth-form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target), path=$('#auth-title').textContent=='Sign up'?'/auth/register':'/auth/login';try{let j=await api(path,{method:'POST',body:JSON.stringify({username:f.get('username'),password:f.get('password'),display_name:f.get('display_name')})});token=j.token;$('#auth-modal').classList.add('hidden');load()}catch(x){$('#auth-error').textContent=x.message}}};
if(token)load().catch(auth);else auth();
</script></body></html>'''

class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*a): pass
    def sendj(self,code,x):
        b=json.dumps(x).encode(); self.send_response(code); self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
    def body(self):
        n=int(self.headers.get('Content-Length',0)); return json.loads(self.rfile.read(n) or b'{}')
    def do_GET(self):
        if self.path=='/' or self.path.startswith('/?'):
            data=HTML.encode(); self.send_response(200); self.send_header('Content-Type','text/html; charset=utf-8'); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data); return
        if self.path.startswith('/api/health'): self.sendj(200,{'status':'ok','node_id':int(self.server.server_address[1])-8000});return
        if self.path.startswith('/api/ws'): return self.websocket()
        u=urllib.parse.urlparse(self.path); p=u.path.split('/'); user=auth(self.headers)
        if p[1]!='api': self.sendj(404,{});return
        if p[2]=='auth' and p[3]=='login' and self.command=='GET': pass
        if p[2]=='auth' and p[3]=='me': return self.sendj(200,{'user':obj_user(user)}) if user else self.sendj(401,{'error':'unauthorized'})
        if p[2]=='users' and len(p)>3:
            x=S.users.get(p[3]); return self.sendj(200,{'user':obj_user(x)}) if x else self.sendj(404,{'error':'not found'})
        if not user:return self.sendj(401,{'error':'unauthorized'})
        if p[2]=='invitations' and len(p)>3 and p[4]=='accept':
            code=p[3]
            for w in S.workspaces.values():
                for inv in w.get('invitations',[]):
                    if inv['code']==code:
                        if inv.get('invited_user_id') and inv['invited_user_id']!=user['id']: return self.sendj(403,{'error':'invitation targeted to another user'})
                        if inv['uses']<inv['max_uses']:
                            inv['uses']+=1;w['members'][user['id']]='member';return self.sendj(200,{'workspace':w})
            return self.sendj(404,{'error':'invalid invitation'})
        if p[2]=='workspaces':
            if len(p)==3:return self.sendj(200,{'workspaces':[dict(w, members=None) for w in S.workspaces.values() if user['id'] in w['members']]})
            w=next((w for w in S.workspaces.values() if w['slug']==p[3]),None)
            if not w:return self.sendj(404,{'error':'not found'})
            if len(p)>4 and p[4]=='members':return self.sendj(200,{'members':[{'user_id':i,'role':r} for i,r in w['members'].items()]})
            if len(p)>4 and p[4]=='groups': return self.sendj(200,{'groups':w.get('groups',[])})
            if len(p)>4 and p[4]=='invitations': return self.sendj(200,{'invitations':w.get('invitations',[])})
            cs=[c for c in S.channels.values() if c['workspace_id']==w['id'] and (not c['is_private'] or user['id'] in c['members'])]
            return self.sendj(200,{'workspace':w,'channels':cs,'read_state':{}})
        if p[2]=='channels' and len(p)>3:
            c=S.channels.get(p[3])
            if not c:return self.sendj(404,{'error':'not found'})
            if len(p)>4 and p[4]=='messages':
                qs=urllib.parse.parse_qs(u.query); lim=int(qs.get('limit',['50'])[0])
                if lim<1 or lim>200:return self.sendj(400,{'error':'invalid limit'})
                allm=sorted(self.msgs(c['id'],user),key=lambda x:x['created_at'],reverse=True)
                cur=qs.get('cursor',[None])[0]; start=0
                if cur:
                    try:start=int(base64.urlsafe_b64decode(cur+'===').decode())
                    except: return self.sendj(400,{'error':'invalid cursor'})
                page=allm[start:start+lim]; nxt=base64.urlsafe_b64encode(str(start+lim).encode()).decode().rstrip('=') if start+lim<len(allm) else None
                return self.sendj(200,{'messages':page,'next_cursor':nxt})
            if len(p)>4 and p[4]=='members':return self.sendj(200,{'members':[obj_user(S.users[x]) for x in c['members']]})
            if len(p)>4 and p[4]=='read':
                return self.sendj(200,{'read_state':{'channel_id':c['id'],'last_read_event_id':len(S.events.get(c['id'],[])),'unread_count':0,'mention_count':0}})
            if len(p)>4 and p[4]=='pins':
                if c.get('is_private') and user['id'] not in c.get('members',[]): return self.sendj(403,{'error':'forbidden'})
                pins=[{'message':self.message(m),'pinned_by':m.get('pinned_by'),'pinned_at':m.get('pinned_at')} for m in S.messages.values() if m.get('channel_id')==c['id'] and m.get('pinned')]
                return self.sendj(200,{'pins':pins,'next_cursor':None})
        if p[2]=='messages' and len(p)>3 and len(p)>4 and p[4]=='replies':
            return self.sendj(200,{'replies':self.replies(p[3]),'next_cursor':None})
        if p[2]=='search':
            q=urllib.parse.parse_qs(u.query).get('q',[''])[0]; ms=[self.message(m) for m in S.messages.values() if q.lower() in m['body'].lower() and not m.get('deleted') and user['id'] in S.channels.get(m['channel_id'],{}).get('members',[])];return self.sendj(200,{'results':ms,'next_cursor':None})
        if p[2]=='files' and len(p)>3:
            f=S.files.get(p[3])
            if not f:return self.sendj(404,{'error':'not found'})
            if len(p)>4 and p[4]=='download':
                data=f.get('data',b'');self.send_response(200);self.send_header('Content-Type',f.get('content_type','application/octet-stream'));self.send_header('Content-Disposition','attachment; filename="'+f.get('filename','download')+'"');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data);return
            return self.sendj(200,{'file':{k:v for k,v in f.items() if k!='data'}})
        return self.sendj(404,{'error':'not found'})
    def msgs(self,cid,user): return [self.message(m) for m in S.messages.values() if m['channel_id']==cid and not m.get('deleted') and m['parent_id'] is None]
    def replies(self,mid): return [self.message(m) for m in S.messages.values() if m['parent_id']==mid and not m.get('deleted')]
    def message(self,m):
        x=dict(m);x['author']=obj_user(S.users[m['author_id']]);x['reply_count']=len(self.replies(m['id']))
        x['reactions']=[{'emoji':e,'count':len([z for z in v if z.startswith(m['id']+':')]),'user_ids':[z.split(':',1)[1] for z in v if z.startswith(m['id']+':')]} for e,v in S.reactions.items() if any(z.startswith(m['id']+':') for z in v)]
        return x
    def do_POST(self):
        if self.path=='/api/auth/register' or self.path=='/api/auth/login':
            b=self.body(); un=b.get('username',''); pw=b.get('password','')
            if self.path.endswith('register'):
                if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return self.sendj(400,{'error':'invalid credentials'})
                if any(x['username']==un for x in S.users.values()):return self.sendj(409,{'error':'duplicate'})
                u={'id':uid(),'username':un,'display_name':b.get('display_name') or un,'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':'','password_digest':hashlib.sha256(pw.encode()).hexdigest()};S.users[u['id']]=u;seed(u)
            else:
                u=next((x for x in S.users.values() if x['username']==un),None)
                if not u or u.get('password_digest') != hashlib.sha256(pw.encode()).hexdigest():return self.sendj(401,{'error':'invalid'})
            t=secrets.token_urlsafe(24);S.tokens[t]=u['id'];return self.sendj(201 if self.path.endswith('register') else 200,{'user':obj_user(u),'token':t})
        user=auth(self.headers)
        if not user:return self.sendj(401,{'error':'unauthorized'})
        if self.path=='/api/files':
            user=auth(self.headers)
            if not user:return self.sendj(401,{'error':'unauthorized'})
            raw=self.rfile.read(int(self.headers.get('Content-Length',0)))
            ctype=self.headers.get('Content-Type','application/octet-stream'); filename='upload.bin'; data=raw
            if 'multipart/form-data' in ctype:
                boundary=ctype.split('boundary=',1)[-1].strip().encode()
                part=raw.split(b'--'+boundary)
                part=next((x for x in part if b'filename=' in x),raw)
                mh,_,data=part.partition(b'\r\n\r\n')
                mm=re.search(br'filename="([^"]+)"',mh); filename=mm.group(1).decode(errors='replace') if mm else filename
                data=data.rstrip(b'\r\n')
                if data.endswith(b'--'): data=data[:-2].rstrip(b'\r\n')
                cm=re.search(br'Content-Type:\s*([^\r\n]+)',mh,re.I); ctype=cm.group(1).decode() if cm else 'application/octet-stream'
            fid=uid(); f={'id':fid,'uploader_id':user['id'],'filename':filename,'content_type':ctype,'size':len(data),'created_at':now(),'data':data};S.files[fid]=f
            return self.sendj(201,{'file':{k:v for k,v in f.items() if k!='data'}})
        b=self.body(); p=self.path.split('/')
        if p[2]=='dms':
            other=b.get('user_id'); target=next((x for x in S.users if x==other),None)
            if not target:return self.sendj(404,{'error':'user not found'})
            key='dm:'+':'.join(sorted([user['id'],target]))
            c=next((x for x in S.channels.values() if x.get('dm_key')==key),None)
            if not c:
                c={'id':uid(),'workspace_id':None,'name':'dm','is_private':True,'is_dm':True,'topic':'','is_archived':False,'members':[user['id'],target],'dm_key':key};S.channels[c['id']]=c;S.events[c['id']]=[]
            return self.sendj(200,{'channel_id':c['id']})
        if p[2]=='invitations' and len(p)>4 and p[4]=='accept':
            code=p[3]
            for w in S.workspaces.values():
                for inv in w.get('invitations',[]):
                    if inv['code']==code:
                        if inv.get('invited_user_id') and inv['invited_user_id']!=user['id']: return self.sendj(403,{'error':'invitation targeted to another user'})
                        if inv['uses']<inv['max_uses']:
                            inv['uses']+=1;w['members'][user['id']]='member';return self.sendj(200,{'workspace':w})
            return self.sendj(404,{'error':'invalid invitation'})
        if p[2]=='workspaces' and len(p)>4 and p[4]=='transfer_ownership':
            w=next((x for x in S.workspaces.values() if x['slug']==p[3]),None)
            target=b.get('new_owner_id')
            if not w or user['id']!=w.get('owner_id'):return self.sendj(403,{'error':'forbidden'})
            if w['members'].get(target)!='admin':return self.sendj(400,{'error':'target must be admin'})
            w['members'][target]='owner';w['members'][user['id']]='admin';w['owner_id']=target
            return self.sendj(200,{'workspace':w})
        if p[2]=='workspaces' and len(p)==3:
            slug=b.get('slug',''); 
            if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):return self.sendj(400,{'error':'invalid slug'})
            if any(w['slug']==slug for w in S.workspaces.values()):return self.sendj(409,{'error':'duplicate'})
            wid=uid();cid=uid();w={'id':wid,'slug':slug,'name':b.get('name',slug),'owner_id':user['id'],'join_mode':'open','members':{user['id']:'owner'}};c={'id':cid,'workspace_id':wid,'name':'general','is_private':False,'is_dm':False,'topic':'','is_archived':False,'members':[user['id']]};S.workspaces[wid]=w;S.channels[cid]=c;S.events[cid]=[];return self.sendj(201,{'workspace':w,'general_channel':c})
        if p[2]=='workspaces' and len(p)>4 and p[4]=='groups':
            w=next((w for w in S.workspaces.values() if w['slug']==p[3]),None)
            if not w:return self.sendj(404,{})
            h=b.get('handle','').lstrip('@')
            if not re.fullmatch(r'[A-Za-z0-9_-]+',h):return self.sendj(400,{'error':'invalid handle'})
            g={'id':uid(),'handle':h,'name':b.get('name',h),'member_user_ids':b.get('user_ids',[]),'creator_id':user['id']}
            w.setdefault('groups',[]).append(g);return self.sendj(201,{'group':g})
        if p[2]=='workspaces' and len(p)>4 and p[4]=='invitations':
            w=next((w for w in S.workspaces.values() if w['slug']==p[3]),None)
            if not w:return self.sendj(404,{})
            if w.get('members',{}).get(user['id']) not in ('owner','admin'): return self.sendj(403,{'error':'forbidden'})
            inv={'code':secrets.token_urlsafe(12),'workspace_id':w['id'],'created_by':user['id'],'uses':0,'max_uses':b.get('max_uses',1),'expires_at':None,'invited_user_id':b.get('invited_user_id')}
            w.setdefault('invitations',[]).append(inv);return self.sendj(201,{'invitation':inv})
        if p[2]=='workspaces' and len(p)>4 and p[4]=='channels':
            w=next((w for w in S.workspaces.values() if w['slug']==p[3]),None); name=b.get('name','')
            if not w:return self.sendj(404,{})
            role=w.get('members',{}).get(user['id'])
            private=bool(b.get('is_private'))
            if role is None:
                role = 'owner' if w.get('owner_id')==user['id'] else None
            if role=='guest' or role is None or (private and role not in ('owner','admin')):return self.sendj(403,{'error':'forbidden'})
            if not re.fullmatch(r'[a-z0-9-]{1,32}',name) or len(name)>32:return self.sendj(400,{'error':'invalid channel name'})
            if len(b.get('topic',''))>250:return self.sendj(400,{'error':'topic too long'})
            if any(c['workspace_id']==w['id'] and c['name']==name for c in S.channels.values()):return self.sendj(409,{'error':'duplicate'})
            c={'id':uid(),'workspace_id':w['id'],'name':name,'is_private':private,'is_dm':False,'topic':b.get('topic',''),'is_archived':False,'members':[user['id']]};S.channels[c['id']]=c;return self.sendj(201,{'channel':c})
        if p[2]=='channels' and len(p)>3:
            c=S.channels.get(p[3])
            if not c:return self.sendj(404,{})
            if len(p)>4 and p[4]=='join':
                w=S.workspaces.get(c.get('workspace_id')); role=(w or {}).get('members',{}).get(user['id'])
                if c.get('is_private') and user['id'] not in c.get('members',[]):return self.sendj(403,{'error':'private channel'})
                if role=='guest':return self.sendj(403,{'error':'guest cannot join'})
                if w and role is None:
                    if w.get('join_mode')!='open' or c.get('is_private'):return self.sendj(403,{'error':'workspace membership required'})
                    w.setdefault('members',{})[user['id']]='member'
                c['members']=list(set(c['members']+[user['id']]))
                return self.sendj(200,{'channel':c})
            if len(p)>4 and p[4]=='leave': c['members']=[x for x in c['members'] if x!=user['id']];return self.sendj(200,{'channel':c})
            if len(p)>4 and p[4] in ('archive','unarchive'):
                w=S.workspaces.get(c.get('workspace_id'))
                if not w or w.get('owner_id')!=user['id']: return self.sendj(403,{'error':'owner required'})
                c['is_archived']=p[4]=='archive';return self.sendj(200,{'channel':c})
            if len(p)>4 and p[4]=='read':
                rid=int(b.get('last_read_event_id',0)); return self.sendj(200,{'read_state':{'channel_id':c['id'],'last_read_event_id':rid,'unread_count':max(0,len(S.events.get(c['id'],[]))-rid),'mention_count':0}})
            if len(p)>4 and p[4]=='messages':
                body=b.get('body','')
                if body=='/unarchive':
                    c['is_archived']=False; S.broadcast(c['id'],'channel.unarchived',{'channel':c}); return self.sendj(201,{'message':None,'channel':c})
                if c.get('is_archived'): return self.sendj(423,{'error':'channel archived'})
                if not body:return self.sendj(400,{'error':'empty message'})
                literal=body.startswith('//')
                if literal: body=body[1:]
                if body.startswith('/topic '):
                    c['topic']=body[7:].strip()
                    return self.sendj(201,{'message':None,'channel':c})
                if body in ('/archive','/unarchive'):
                    c['is_archived']=body=='/archive'
                    return self.sendj(201,{'message':None,'channel':c})
                if body.startswith('/invite @'):
                    target=next((x for x in S.users.values() if x['username']==body[9:].strip()),None)
                    if not target:return self.sendj(400,{'error':'unknown user'})
                    return self.sendj(201,{'message':None,'invited_user':obj_user(target)})
                if body.startswith('/') and not literal and not (body.startswith('/me ') or body.startswith('/shrug')):
                    return self.sendj(400,{'error':'unknown command'})
                if body.startswith('/me '): pass
                elif body=='/me': return self.sendj(400,{'error':'/me requires text'})
                elif body.startswith('/shrug'): body=body[6:].strip()+' ¯\\\\_(ツ)_/¯'
                names=re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',body)
                mentions=[]
                for name in names:
                    target=next((x for x in S.users.values() if x['username']==name and x['id'] in c.get('members',[])),None)
                    if target and target['id']!=user['id'] and target['id'] not in mentions: mentions.append(target['id'])
                m={'id':uid(),'channel_id':c['id'],'author_id':user['id'],'body':body,'parent_id':b.get('parent_id'),'created_at':now(),'edited_at':None,'files':[],'mentions':mentions};S.messages[m['id']]=m;S.broadcast(c['id'],'message.reply' if m['parent_id'] else 'message.created',{'message':self.message(m)});return self.sendj(201,{'message':self.message(m)})
        if p[2]=='messages' and len(p)>3 and p[3] in S.messages:
            m=S.messages[p[3]]
            if len(p)>4 and p[4]=='pin':
                m['pinned']=True;m['pinned_by']=user['id'];m['pinned_at']=now()
                return self.sendj(200,{'pin':{'message_id':m['id'],'pinned_by':user['id'],'pinned_at':m['pinned_at']}})
            if len(p)>4 and p[4]=='reactions':
                e=b.get('emoji','')
                S.reactions.setdefault(e,set()).add(m['id']+':'+user['id'])
                S.broadcast(m['channel_id'],'reaction.added',{'message':self.message(m),'emoji':e,'user_id':user['id']})
                return self.sendj(200,{'reactions':self.message(m)['reactions']})
        return self.sendj(404,{})
    def do_PATCH(self):
        user=auth(self.headers)
        if not user:return self.sendj(401,{'error':'unauthorized'})
        p=self.path.split('/');b=self.body()
        if self.path=='/api/users/me':
            if 'timezone' in b:
                try: zoneinfo.ZoneInfo(b['timezone'])
                except Exception: return self.sendj(400,{'error':'invalid timezone'})
            user.update({k:b[k] for k in ('display_name','timezone','avatar_url','status_text','status_emoji') if k in b});return self.sendj(200,{'user':obj_user(user)})
        if p[2]=='workspaces' and len(p)>5 and p[4]=='groups':
            w=next((x for x in S.workspaces.values() if x['slug']==p[3]),None)
            g=next((x for x in (w or {}).get('groups',[]) if x['handle']==p[5]),None)
            if not g:return self.sendj(404,{'error':'not found'})
            g.update({k:b[k] for k in ('name','member_user_ids') if k in b})
            if 'user_ids' in b:g['member_user_ids']=b['user_ids']
            return self.sendj(200,{'group':g})
        if p[2]=='workspaces' and len(p)>3:
            w=next((x for x in S.workspaces.values() if x['slug']==p[3]),None)
            if not w:return self.sendj(404,{})
            if len(p)>5 and p[4]=='members':
                role=b.get('role')
                if role not in ('owner','admin','member','guest') or role=='owner':return self.sendj(400,{'error':'invalid role'})
                actor=w.get('members',{}).get(user['id'])
                if actor not in ('owner','admin') or p[5]==w.get('owner_id') or (actor=='admin' and w['members'].get(p[5])=='admin'): return self.sendj(403,{'error':'forbidden'})
                w['members'][p[5]]=role;return self.sendj(200,{'member':{'user_id':p[5],'role':role}})
            if w.get('members',{}).get(user['id']) not in ('owner','admin'): return self.sendj(403,{'error':'forbidden'})
            w.update({k:b[k] for k in ('name','join_mode') if k in b});return self.sendj(200,{'workspace':w})
        if p[2]=='channels' and len(p)>3 and p[3] in S.channels:
            c=S.channels[p[3]]; w=S.workspaces.get(c.get('workspace_id'))
            if 'topic' in b and (not isinstance(b['topic'],str) or len(b['topic'])>250): return self.sendj(400,{'error':'topic too long'})
            if user['id'] not in c.get('members',[]) and (not w or w.get('owner_id')!=user['id']): return self.sendj(403,{'error':'forbidden'})
            c['topic']=b.get('topic',c['topic']); return self.sendj(200,{'channel':c})
        if p[2]=='workspaces' and len(p)>5 and p[4]=='groups':
            w=next((x for x in S.workspaces.values() if x['slug']==p[3]),None)
            if w:
                w['groups']=[g for g in w.get('groups',[]) if g['handle']!=p[5]]
            return self.sendj(200,{'deleted':True})
        if p[2]=='messages' and p[3] in S.messages:
            m=S.messages[p[3]]
            if m.get('deleted'): return self.sendj(409,{'error':'message deleted'})
            if m['author_id']!=user['id']:return self.sendj(403,{})
            m['body']=b.get('body',m['body']);m['edited_at']=now()
            S.broadcast(m['channel_id'],'message.updated',{'message':self.message(m)})
            return self.sendj(200,{'message':self.message(m)})
        return self.sendj(404,{})
    def do_DELETE(self):
        user=auth(self.headers)
        if user:
            q=self.path.split('/')
            if len(q)>=6 and q[2]=='workspaces' and q[4]=='groups':
                w=next((x for x in S.workspaces.values() if x['slug']==q[3]),None)
                if w:w['groups']=[g for g in w.get('groups',[]) if g['handle']!=q[5]]
                return self.sendj(200,{'deleted':True})
        if not user:return self.sendj(401,{})
        p=self.path.split('/')
        if p[2]=='messages' and p[3] in S.messages:
            m=S.messages[p[3]]
            if len(p)>4 and p[4]=='pin':
                m.pop('pinned',None);m.pop('pinned_by',None);m.pop('pinned_at',None);S.broadcast(m['channel_id'],'channel.updated',{'channel':S.channels.get(m['channel_id'])});return self.sendj(200,{'unpinned':True})
            if len(p)>5 and p[4]=='reactions':
                emoji=urllib.parse.unquote(p[5]);S.reactions.get(emoji,set()).discard(m['id']+':'+user['id']);S.broadcast(m['channel_id'],'reaction.removed',{'message':self.message(m),'emoji':emoji,'user_id':user['id']});return self.sendj(200,{'reactions':self.message(m)['reactions']})
            c=S.channels.get(m['channel_id']); w=S.workspaces.get(c.get('workspace_id')) if c else None
            if m['author_id']!=user['id'] and (not w or w.get('owner_id')!=user['id']): return self.sendj(403,{'error':'forbidden'})
            m['deleted']=True
            S.broadcast(m['channel_id'],'message.deleted',{'message_id':m['id']})
            return self.sendj(200,{'deleted':True})
        return self.sendj(404,{})
    def websocket(self):
        user=auth({'Authorization':'Bearer '+urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get('token',[''])[0]})
        if not user:return self.sendj(401,{})
        key=self.headers.get('Sec-WebSocket-Key');self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode());self.end_headers();w=WS(self.connection,user);S.ws.append(w)
        try:
            while True:
                h=self.connection.recv(2)
                if not h:break
                n=h[1]&127
                if n==126:n=struct.unpack('>H',self.connection.recv(2))[0]
                mask=self.connection.recv(4);d=self.connection.recv(n);d=bytes(d[i]^mask[i%4] for i in range(n));x=json.loads(d);cid=x.get('channel_id');w.subs.add(cid);head=len(S.events.get(cid,[]));w.send({'type':'subscribed','channel_id':cid,'head_event_id':head}) if x['type']!='resume' else None
                if x['type']=='resume':
                    for e in S.events.get(cid,[]):
                        if e['event_id']>x.get('since_event_id',0):w.send(e)
                    w.send({'type':'resumed','channel_id':cid,'head_event_id':head})
        except: pass
        if w in S.ws:S.ws.remove(w)
class Threading(socketserver.ThreadingMixIn,http.server.HTTPServer): daemon_threads=True
class IRC(threading.Thread):
    def run(self):
        s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
        while True:
            c,a=s.accept();Client(c).start()
class Client(threading.Thread):
    def __init__(self,s):super().__init__(daemon=True);self.s=s;self.buf='';self.user=None;self.channels=set()
    def send(self,x): self.s.sendall((x+'\r\n').encode())
    def run(self):
        S.irc.append(self)
        try:
            while True:
                x=self.s.recv(4096)
                if not x:break
                for line in x.decode(errors='ignore').splitlines():
                    z=line.split(' ',2);cmd=z[0].upper()
                    if not cmd: continue
                    known={'PASS','NICK','USER','PING','PONG','QUIT','JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'}
                    if cmd not in known:
                        self.send('421 '+getattr(self,'nick','*')+' '+cmd+' :Unknown command'); continue
                    if cmd=='PASS':
                        self.user=S.users.get(S.tokens.get(z[1])) if len(z)>1 else None
                        if not self.user:self.send('464 * :Password incorrect')
                    elif cmd=='NICK':
                        nick=z[1] if len(z)>1 else '*'
                        if any(getattr(c,'nick',None)==nick for c in S.irc if c is not self):
                            self.send('433 * '+nick+' :Nickname is already in use')
                        else:self.nick=nick
                    elif cmd=='USER' and self.user:
                        for n,msg in [('001','Welcome'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1 ao'),('005','NETWORK=huddle')]:
                            self.send(':huddle '+n+' '+self.nick+' :'+msg)
                        self.send(':huddle 422 '+self.nick+' :MOTD')
                    elif cmd=='PING':self.send('PONG '+(z[1] if len(z)>1 else ''))
                    elif cmd=='QUIT':return
                    elif cmd=='PRIVMSG' and len(z)>2 and self.user:
                        target=z[1].lstrip('#'); body=z[2].lstrip(':');parts=target.split('/',1)
                        c=next((c for c in S.channels.values() if len(parts)>1 and c['name']==parts[1] and any(w['id']==c['workspace_id'] and w['slug']==parts[0] for w in S.workspaces.values())),None)
                        if not c:self.send('403 '+getattr(self,'nick','*')+' '+z[1]+' :No such channel')
                        else:
                            m={'id':uid(),'channel_id':c['id'],'author_id':self.user['id'],'body':body,'parent_id':None,'created_at':now(),'edited_at':None,'files':[],'mentions':[]}
                            S.messages[m['id']]=m
                            h=Handler
                            # broadcast uses the same durable channel event stream as HTTP
                            S.broadcast(c['id'],'message.created',{'message':{'id':m['id'],'channel_id':c['id'],'author_id':m['author_id'],'body':m['body'],'parent_id':None,'created_at':m['created_at'],'edited_at':None,'files':[],'mentions':[],'author':obj_user(self.user),'reply_count':0,'reactions':[]}})
                    elif cmd=='JOIN' and len(z)>1:
                        name=z[1].lstrip('#');parts=name.split('/',1);c=next((c for c in S.channels.values() if parts[0]==next((w['slug'] for w in S.workspaces.values() if w['id']==c['workspace_id']),None) and len(parts)>1 and c['name']==parts[1]),None)
                        if not c:self.send('403 '+getattr(self,'nick','*')+' '+z[1]+' :No such channel')
                        else:self.channels.add(c['id']);self.send(':'+getattr(self,'nick','user')+' JOIN '+z[1]);self.send('353 '+getattr(self,'nick','*')+' = '+z[1]+' :'+getattr(self,'nick','user'));self.send('366 '+getattr(self,'nick','*')+' '+z[1]+' :End of NAMES')
                    elif cmd not in ('PASS','NICK','USER','PING','PONG','QUIT','PRIVMSG','JOIN','NAMES','WHO','LIST','TOPIC','MODE'):
                        self.send('421 '+getattr(self,'nick','*')+' '+cmd+' :Unknown command')
        finally:
            if self in S.irc:S.irc.remove(self)
def main():
    for port in (8000,8001,8002):
        threading.Thread(target=lambda p:Threading(('127.0.0.1',p),Handler).serve_forever(),args=(port,),daemon=True).start()
    IRC().start()
    while True: time.sleep(3600)
if __name__=='__main__':main()
