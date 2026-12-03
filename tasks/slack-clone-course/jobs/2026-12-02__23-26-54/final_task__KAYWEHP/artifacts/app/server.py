#!/usr/bin/env python3
import os,json,re,hashlib,secrets,threading,time,datetime,base64,struct,socket,traceback
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
from email.parser import BytesParser
from email.policy import default

DB='/app/data.json'; LOCK=threading.RLock(); WS=[]; IRC=[]

def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def load():
    with LOCK:
        try:
            with open(DB) as f:return json.load(f)
        except:return {'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'events':{},'files':{},'dms':{}}
def save(d):
    with LOCK:
        os.makedirs('/app',exist_ok=True); tmp=DB+'.tmp'
        with open(tmp,'w') as f: json.dump(d,f)
        os.replace(tmp,DB)
def uid(): return secrets.token_hex(8)
def objuser(u):
    return {k:u.get(k,'') for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def err(h,c,msg): h.send_json({'error':msg},c)
def channel_obj(c): return {k:c.get(k) for k in ('id','workspace_id','name','is_private','is_dm','topic','is_archived')}
def auth(h,d):
    x=h.headers.get('Authorization','')
    if x.startswith('Bearer '):
        tid=x[7:]
    else:
        tid=parse_qs(urlparse(h.path).query).get('token',[''])[0]
        if tid.startswith('Bearer '): tid=tid[7:]
    u=d['tokens'].get(tid); return d['users'].get(u) if u else None
def members(d,c):
    w=next((x for x in d['workspaces'].values() if x['id']==c['workspace_id']),None)
    return c.setdefault('members',list(w['members'])) if w else c.setdefault('members',[])
def ismember(d,c,u): return u['id'] in members(d,c)
def msg_obj(d,m):
    au=d['users'].get(m['author_id'],{})
    rx=[]
    for emoji,ids in m.get('reactions',{}).items(): rx.append({'emoji':emoji,'count':len(ids),'user_ids':ids})
    return {**m,'author':objuser(au),'reactions':rx,'files':[d['files'][x] for x in m.get('file_ids',[]) if x in d['files']]}
def broadcast(d,cid,kind,payload):
    ev=d['events'].setdefault(cid,[]); eid=len(ev)+1
    frame={'type':kind,'event_id':eid,'channel_id':cid,**payload}; ev.append(frame); save(d)
    raw=json.dumps(frame)
    for w in list(WS):
        try:
            if cid in w['subs']: ws_send(w['sock'],raw); w.setdefault('last',{})[cid]=eid
        except: pass
    for x in list(IRC):
        try:
            if cid in x['subs']:
                c=d['channels'].get(cid); w=next((v for v in d['workspaces'].values() if v['id']==c.get('workspace_id')),None) if c else None
                mm=payload.get('message',{}); au=d['users'].get(mm.get('author_id'),{})
                target='#'+w['slug']+'/'+c['name'] if w and c else '#channel'
                line=f":{au.get('username','server')}!{au.get('username','user')}@host PRIVMSG {target} :{mm.get('body','')}\r\n"
                x['sock'].sendall(line.encode())
        except: pass
    return frame
def ws_send(s,text):
    b=text.encode(); h=bytes([129])
    if len(b)<126:h+=bytes([len(b)])
    elif len(b)<65536:h+=bytes([126])+struct.pack('>H',len(b))
    else:h+=bytes([127])+struct.pack('>Q',len(b))
    s.sendall(h+b)
def ws_recv(s):
    h=s.recv(2)
    if len(h)<2:return None
    n=h[1]&127
    if n==126:n=struct.unpack('>H',s.recv(2))[0]
    elif n==127:n=struct.unpack('>Q',s.recv(8))[0]
    mask=s.recv(4); b=bytearray(s.recv(n))
    for i in range(n):b[i]^=mask[i%4]
    return b.decode()
class H(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    server_version='Huddle/1'
    def log_message(self,*a):pass
    def send_json(self,x,c=200):
        b=json.dumps(x).encode(); self.send_response(c); self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
    def body(self):
        n=int(self.headers.get('Content-Length','0')); b=self.rfile.read(n)
        try:return json.loads(b or '{}')
        except:return {}
    def route(self):
        p=urlparse(self.path); return p.path,parse_qs(p.query)
    def do_GET(self):
        p,q=self.route()
        if p=='/api/health':return self.send_json({'status':'ok','node_id':self.server.node})
        if p=='/': return self.send_ui()
        d=load(); u=auth(self,d)
        if p=='/api/auth/me':
            if not u:return err(self,401,'unauthorized')
            return self.send_json({'user':objuser(u)})
        if p.startswith('/api/ws'): return self.websocket(d,u)
        if not u:return err(self,401,'unauthorized')
        if p=='/api/workspaces':
            return self.send_json({'workspaces':[w for w in d['workspaces'].values() if u['id'] in w['members']]})
        m=re.match(r'/api/users/([^/]+)$',p)
        if m:
            x=d['users'].get(m.group(1)); return self.send_json({'user':objuser(x)},200) if x else err(self,404,'not found')
        if p=='/api/workspaces/'+p.split('/')[-1] and p.count('/')==3:
            slug=p.split('/')[-1]; w=d['workspaces'].get(slug)
            if not w:return err(self,404,'not found')
            cs=[channel_obj(c) for c in d['channels'].values() if c['workspace_id']==w['id'] and (not c['is_private'] or u['id'] in c['members'])]
            return self.send_json({'workspace':w,'channels':cs,'read_state':[]})
        m=re.match(r'/api/channels/([^/]+)/messages$',p)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:return err(self,404,'not found')
            ms=[msg_obj(d,x) for x in d['messages'].values() if x['channel_id']==c['id'] and not x.get('deleted') and not x.get('parent_id')]
            ms.sort(key=lambda x:x['created_at'],reverse=True); lim=int(q.get('limit',['50'])[0]); cur=q.get('cursor',[None])[0]
            if lim<1 or lim>200 or (cur is not None and (not cur.isdigit())):return err(self,400,'invalid pagination')
            start=int(cur) if cur else 0; page=ms[start:start+lim]; return self.send_json({'messages':page,'next_cursor':str(start+lim) if start+lim<len(ms) else None})
        m=re.match(r'/api/messages/([^/]+)/replies$',p)
        if m:
            ms=[msg_obj(d,x) for x in d['messages'].values() if x.get('parent_id')==m.group(1) and not x.get('deleted')]
            ms.sort(key=lambda x:x['created_at']);return self.send_json({'replies':ms,'next_cursor':None})
        m=re.match(r'/api/workspaces/([^/]+)/members$',p)
        if m:
            w=d['workspaces'].get(m.group(1))
            if not w:return err(self,404,'not found')
            return self.send_json({'members':[{'user_id':x,'role':'owner' if x==w['owner_id'] else 'member'} for x in w['members']]})
        m=re.match(r'/api/channels/([^/]+)/members$',p)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:return err(self,404,'not found')
            return self.send_json({'members':[objuser(d['users'][x]) for x in c.get('members',[]) if x in d['users']]})
        m=re.match(r'/api/channels/([^/]+)/pins$',p)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:return err(self,404,'not found')
            if c.get('is_private') and u['id'] not in c.get('members',[]):return err(self,403,'forbidden')
            pins=[x for x in d.get('pins',{}).values() if x['channel_id']==c['id']]
            pins.sort(key=lambda x:x['pinned_at'],reverse=True)
            return self.send_json({'pins':[{'message':msg_obj(d,d['messages'][x['message_id']]),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in pins],'next_cursor':None})
        m=re.match(r'/api/channels/([^/]+)/read$',p)
        if m:
            return self.send_json({'read_state':{'channel_id':m.group(1),'last_read_event_id':0,'unread_count':0,'mention_count':0}})
        m=re.match(r'/api/workspaces/([^/]+)/invitations$',p)
        if m:
            w=d['workspaces'].get(m.group(1))
            if not w:return err(self,404,'not found')
            return self.send_json({'invitations':list(d.get('invitations',{}).values())})
        m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
        if m:
            w=d['workspaces'].get(m.group(1))
            if not w:return err(self,404,'not found')
            return self.send_json({'groups':[ {k:v for k,v in g.items() if k!='creator_id'} for g in d.get('groups',{}).get(w['id'],{}).values()]})
        if p=='/api/search':
            term=q.get('q',[''])[0].lower(); allowed={c['id'] for c in d['channels'].values() if u['id'] in c.get('members',[])}; ms=[msg_obj(d,x) for x in d['messages'].values() if x['channel_id'] in allowed and term in x['body'].lower() and not x.get('deleted')]
            return self.send_json({'results':ms,'next_cursor':None})
        m=re.match(r'/api/files/([^/]+)(/download)?$',p)
        if m and m.group(1) in d['files']:
            f=d['files'][m.group(1)]
            if m.group(2):
                b=base64.b64decode(f['data']);self.send_response(200);self.send_header('Content-Type',f['content_type']);self.send_header('Content-Disposition','attachment; filename="'+f['filename']+'"');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b);return
            return self.send_json({'file':{k:v for k,v in f.items() if k!='data'}})
        return err(self,404,'not found')
    def do_POST(self):
        p,q=self.route(); d=load()
        if p=='/api/auth/register':
            x=self.body(); un=x.get('username','')
            if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(x.get('password',''))<8:return err(self,400,'invalid registration')
            if any(v['username']==un for v in d['users'].values()):return err(self,409,'duplicate')
            u={'id':uid(),'username':un,'display_name':x.get('display_name',un),'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':''}
            d['users'][u['id']]={**u,'password':hashlib.sha256(x['password'].encode()).hexdigest()}; t=secrets.token_urlsafe(24);d['tokens'][t]=u['id'];save(d);return self.send_json({'user':objuser(u),'token':t},201)
        if p=='/api/auth/login':
            x=self.body(); z=next((u for u in d['users'].values() if u['username']==x.get('username')),None)
            if not z or z['password']!=hashlib.sha256(x.get('password','').encode()).hexdigest():return err(self,401,'invalid credentials')
            t=secrets.token_urlsafe(24);d['tokens'][t]=z['id'];save(d);return self.send_json({'user':objuser(z),'token':t})
        u=auth(self,d)
        if not u:return err(self,401,'unauthorized')
        if p=='/api/workspaces':
            x=self.body(); slug=x.get('slug','')
            if not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or slug in d['workspaces']:return err(self,409 if slug in d['workspaces'] else 400,'invalid or duplicate slug')
            wid=uid(); w={'id':wid,'slug':slug,'name':x.get('name',slug),'owner_id':u['id'],'join_mode':'open','members':[u['id']]}
            d['workspaces'][slug]=w; cid=uid(); d['channels'][cid]={'id':cid,'workspace_id':wid,'name':'general','is_private':False,'is_dm':False,'topic':'','is_archived':False,'members':[u['id']]};save(d)
            return self.send_json({'workspace':w,'general_channel':channel_obj(d['channels'][cid])},201)
        if p=='/api/files':
            ct=self.headers.get('Content-Type',''); n=int(self.headers.get('Content-Length','0'))
            if 'multipart/form-data' not in ct:return err(self,400,'multipart required')
            if n>10*1024*1024:return err(self,413,'file too large')
            raw=self.rfile.read(n)
            parsed=BytesParser(policy=default).parsebytes(b'Content-Type: '+ct.encode()+b'\r\n\r\n'+raw)
            part=next((z for z in parsed.walk() if z.get_filename()),None)
            if not part:return err(self,400,'file required')
            data=part.get_payload(decode=True) or b'';fid=uid()
            f={'id':fid,'uploader_id':u['id'],'filename':part.get_filename(),'content_type':part.get_content_type(),'size':len(data),'created_at':now(),'data':base64.b64encode(data).decode()}
            d['files'][fid]=f;save(d);return self.send_json({'file':{k:v for k,v in f.items() if k!='data'}},201)
        x=self.body()
        m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',p)
        if m:
            w=d['workspaces'].get(m.group(1)); target=x.get('new_owner_id')
            if not w or u['id']!=w['owner_id']:return err(self,403,'forbidden')
            if w.get('roles',{}).get(target)!='admin':return err(self,400,'target must be admin')
            w['owner_id']=target;w.setdefault('roles',{})[u['id']]='admin';save(d);return self.send_json({'workspace':w})
        m=re.match(r'/api/workspaces/([^/]+)/invitations$',p)
        if m:
            w=d['workspaces'].get(m.group(1))
            if not w or (u['id']!=w['owner_id'] and w.get('roles',{}).get(u['id'])!='admin'):return err(self,403,'forbidden')
            inv={'code':secrets.token_urlsafe(12),'workspace_id':w['id'],'created_by':u['id'],'uses':0,'max_uses':int(x.get('max_uses',1)),'expires_at':time.time()+int(x.get('expires_in_seconds',86400)),'invited_user_id':x.get('invited_user_id')}
            d.setdefault('invitations',{})[inv['code']]=inv;save(d);return self.send_json({'invitation':inv},201)
        m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
        if m:
            w=d['workspaces'].get(m.group(1))
            if not w or u['id'] not in w.get('members',[]):return err(self,403,'forbidden')
            g={'id':uid(),'handle':x.get('handle',''),'name':x.get('name',''),'member_user_ids':x.get('user_ids',[]),'creator_id':u['id']}
            d.setdefault('groups',{}).setdefault(w['id'],{})[g['handle']]=g;save(d);return self.send_json({'group':{k:v for k,v in g.items() if k!='creator_id'}},201)
        m=re.match(r'/api/invitations/([^/]+)/accept$',p)
        if m:
            inv=d.get('invitations',{}).get(m.group(1))
            if not inv or inv['uses']>=inv['max_uses'] or inv['expires_at']<time.time():return err(self,404,'invalid invitation')
            if inv.get('invited_user_id') and inv['invited_user_id']!=u['id']:return err(self,403,'wrong invitee')
            w=next((v for v in d['workspaces'].values() if v['id']==inv['workspace_id']),None)
            if not w:return err(self,404,'not found')
            if u['id'] not in w['members']:w['members'].append(u['id'])
            inv['uses']+=1;save(d);return self.send_json({'workspace':w})
        m=re.match(r'/api/workspaces/([^/]+)/channels$',p)
        if m:
            w=d['workspaces'].get(m.group(1))
            if not w or u['id'] not in w['members']:return err(self,403,'forbidden')
            role=w.get('roles',{}).get(u['id'],'owner' if u['id']==w['owner_id'] else 'member')
            if role=='guest' or (x.get('is_private') and role not in ('owner','admin')):return err(self,403,'forbidden')
            if any(c['workspace_id']==w['id'] and c['name']==x.get('name') for c in d['channels'].values()):return err(self,409,'duplicate')
            c={'id':uid(),'workspace_id':w['id'],'name':x.get('name',''),'is_private':bool(x.get('is_private',False)),'is_dm':False,'topic':x.get('topic',''),'is_archived':False,'members':[u['id']]}
            d['channels'][c['id']]=c;save(d);return self.send_json({'channel':channel_obj(c)},201)
        m=re.match(r'/api/channels/([^/]+)/join$',p)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:return err(self,404,'not found')
            w=next((v for v in d['workspaces'].values() if v['id']==c['workspace_id']),None)
            if c.get('is_private') and u['id'] not in c.get('members',[]):return err(self,403,'private channel')
            if w and u['id'] not in w.get('members',[]) and w.get('join_mode')=='invite_only':return err(self,403,'invite required')
            role=w.get('roles',{}).get(u['id'],'member') if w else 'member'
            if role=='guest':return err(self,403,'guest forbidden')
            if u['id'] not in c['members']:
                c['members'].append(u['id'])
                if w and u['id'] not in w['members']:w['members'].append(u['id'])
                save(d)
            return self.send_json({'channel':channel_obj(c)})
        m=re.match(r'/api/channels/([^/]+)/messages$',p)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:return err(self,404,'not found')
            if c.get('is_archived'):return err(self,423,'archived')
            if not ismember(d,c,u):return err(self,403,'not a member')
            body=x.get('body','')
            if not body:return err(self,400,'empty message')
            if body.startswith('/') and not body.startswith('//'):
                if body.startswith('/shrug'): body=body[6:].strip()+' ¯\\_(ツ)_/¯'
                elif body.startswith('/me') and len(body.strip())<4:return err(self,400,'text required')
                elif body.startswith('/topic'):
                    c['topic']=body[6:].strip();save(d);return self.send_json({'message':None,'channel':channel_obj(c)},201)
                elif body.startswith('/') and not (body.startswith('/me') or body.startswith('/shrug')): return err(self,400,'unknown command')
            mid=uid(); mt={'id':mid,'channel_id':c['id'],'author_id':u['id'],'body':body,'parent_id':x.get('parent_id'),'created_at':now(),'edited_at':None,'reply_count':0,'file_ids':[fid for fid in x.get('file_ids',[]) if fid in d.get('files',{}) and d['files'][fid].get('uploader_id')==u['id']],'reactions':{},'mentions':list(dict.fromkeys([vv['id'] for name in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',body) for vv in d['users'].values() if vv['username']==name and vv['id'] in c.get('members',[]) and vv['id']!=u['id']])) }
            d['messages'][mid]=mt
            if mt['parent_id'] in d['messages']:d['messages'][mt['parent_id']]['reply_count']+=1
            broadcast(d,c['id'],'message.reply' if mt['parent_id'] else 'message.created',{'message':msg_obj(d,mt)})
            return self.send_json({'message':msg_obj(d,mt)},201)
        m=re.match(r'/api/messages/([^/]+)/reactions$',p)
        if m:
            z=d['messages'].get(m.group(1)); emoji=x.get('emoji','')
            if not z or not emoji:return err(self,400,'invalid reaction')
            z.setdefault('reactions',{}).setdefault(emoji,[])
            if u['id'] not in z['reactions'][emoji]:z['reactions'][emoji].append(u['id'])
            save(d);broadcast(d,z['channel_id'],'reaction.added',{'message':msg_obj(d,z)})
            return self.send_json({'reactions':msg_obj(d,z)['reactions']})
        m=re.match(r'/api/channels/([^/]+)/leave$',p)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:return err(self,404,'not found')
            c['members']=[x for x in c.get('members',[]) if x!=u['id']];save(d)
            return self.send_json({'channel':channel_obj(c)})
        m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p)
        if m:
            w=d['workspaces'].get(m.group(1)); gs=d.get('groups',{}).get(w['id'],{}) if w else {}
            if m.group(2) in gs: gs.pop(m.group(2),None);save(d)
            return self.send_json({'deleted':True})
        m=re.match(r'/api/messages/([^/]+)/reactions/([^/]+)$',p)
        if m:
            z=d['messages'].get(m.group(1))
            if not z:return err(self,404,'not found')
            z.setdefault('reactions',{}).setdefault(m.group(2),[])
            if u['id'] not in z['reactions'][m.group(2)]: z['reactions'][m.group(2)].append(u['id'])
            broadcast(d,z['channel_id'],'reaction.added',{'message':msg_obj(d,z)})
            return self.send_json({'reactions':msg_obj(d,z)['reactions']})
        m=re.match(r'/api/messages/([^/]+)/pin$',p)
        if m:
            z=d['messages'].get(m.group(1))
            if not z:return err(self,404,'not found')
            d.setdefault('pins',{})[z['id']]={'message_id':z['id'],'channel_id':z['channel_id'],'pinned_by':u['id'],'pinned_at':now()}
            save(d); return self.send_json({'pin':d['pins'][z['id']]})
        m=re.match(r'/api/channels/([^/]+)/archive$',p)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:return err(self,404,'not found')
            w=next((v for v in d['workspaces'].values() if v['id']==c['workspace_id']),None)
            if not w or u['id']!=w['owner_id']:return err(self,403,'owner only')
            c['is_archived']=True;broadcast(d,c['id'],'channel.archived',{'channel':channel_obj(c)});return self.send_json({'channel':channel_obj(c)})
        m=re.match(r'/api/channels/([^/]+)/unarchive$',p)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:return err(self,404,'not found')
            c['is_archived']=False;broadcast(d,c['id'],'channel.unarchived',{'channel':channel_obj(c)});return self.send_json({'channel':channel_obj(c)})
        m=re.match(r'/api/channels/([^/]+)/read$',p)
        if m:
            rs=d.setdefault('read_state',{}).setdefault(u['id']+':'+m.group(1),{'channel_id':m.group(1),'last_read_event_id':0,'unread_count':0,'mention_count':0})
            rs['last_read_event_id']=max(rs['last_read_event_id'],int(x.get('last_read_event_id',0)));save(d)
            return self.send_json({'read_state':rs})
        if p=='/api/dms':
            key=':'.join(sorted([u['id'],x.get('user_id','')]))
            if key not in d['dms']:
                cid=uid();d['dms'][key]=cid;d['channels'][cid]={'id':cid,'workspace_id':'','name':'dm','is_private':True,'is_dm':True,'topic':'','is_archived':False,'members':[u['id'],x['user_id']]}
                save(d)
            return self.send_json({'channel_id':d['dms'][key]})
        return err(self,404,'not found')
    def do_PATCH(self):
        p,q=self.route();d=load();u=auth(self,d)
        if not u:return err(self,401,'unauthorized')
        x=self.body()
        m=re.match(r'/api/users/me$',p)
        if m:
            for k in ('display_name','timezone','avatar_url','status_text','status_emoji'):
                if k in x:
                    if k=='timezone' and x[k] not in ('UTC','Etc/UTC','America/New_York','America/Los_Angeles','Europe/London'):return err(self,400,'invalid timezone')
                    if len(str(x[k]))>500:return err(self,400,'field too long')
                    d['users'][u['id']][k]=x[k]
            save(d);return self.send_json({'user':objuser(d['users'][u['id']])})
        m=re.match(r'/api/messages/([^/]+)$',p)
        if m:
            z=d['messages'].get(m.group(1))
            if not z:return err(self,404,'not found')
            if z.get('deleted'):return err(self,409,'deleted')
            if z['author_id']!=u['id']:return err(self,403,'forbidden')
            z['body']=x.get('body','');z['edited_at']=now();broadcast(d,z['channel_id'],'message.updated',{'message':msg_obj(d,z)});return self.send_json({'message':msg_obj(d,z)})
        m=re.match(r'/api/workspaces/([^/]+)$',p)
        if m:
            w=d['workspaces'].get(m.group(1))
            if not w:return err(self,404,'not found')
            if u['id']!=w['owner_id'] and u['id'] not in w.get('admins',[]):return err(self,403,'forbidden')
            if 'name' in x:w['name']=x['name']
            if x.get('join_mode') in ('open','invite_only'):w['join_mode']=x['join_mode']
            save(d);return self.send_json({'workspace':w})
        m=re.match(r'/api/workspaces/([^/]+)/members/([^/]+)$',p)
        if m:
            w=d['workspaces'].get(m.group(1)); target=m.group(2); role=x.get('role')
            if not w or target not in w.get('members',[]):return err(self,404,'not found')
            if role not in ('admin','member','guest'):return err(self,400,'invalid role')
            if u['id']!=w['owner_id'] and u['id'] not in w.get('admins',[]):return err(self,403,'forbidden')
            w.setdefault('roles',{})[target]=role;save(d);return self.send_json({'member':{'user_id':target,'role':role}})
        if m and False: pass
        m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',p)
        if m:
            w=d['workspaces'].get(m.group(1)); target=x.get('new_owner_id')
            if not w or u['id']!=w['owner_id']:return err(self,403,'forbidden')
            if w.get('roles',{}).get(target)!='admin':return err(self,400,'target must be admin')
            w['owner_id']=target;w.setdefault('roles',{})[u['id']]='admin';save(d);return self.send_json({'workspace':w})
        m=re.match(r'/api/workspaces/([^/]+)/invitations$',p)
        if m:
            w=d['workspaces'].get(m.group(1))
            if not w or (u['id']!=w['owner_id'] and u['id'] not in w.get('admins',[])):return err(self,403,'forbidden')
            inv={'code':secrets.token_urlsafe(12),'workspace_id':w['id'],'created_by':u['id'],'uses':0,'max_uses':int(x.get('max_uses',1)),'expires_at':time.time()+int(x.get('expires_in_seconds',86400)),'invited_user_id':x.get('invited_user_id')}
            d.setdefault('invitations',{})[inv['code']]=inv;save(d);return self.send_json({'invitation':inv},201)
        m=re.match(r'/api/invitations/([^/]+)/accept$',p)
        if m:
            inv=d.setdefault('invitations',{}).get(m.group(1))
            if not inv or inv['uses']>=inv['max_uses'] or inv['expires_at']<time.time() or (inv.get('invited_user_id') and inv['invited_user_id']!=u['id']):return err(self,404,'invalid invitation')
            w=next(v for v in d['workspaces'].values() if v['id']==inv['workspace_id'])
            if u['id'] not in w['members']:w['members'].append(u['id'])
            inv['uses']+=1;save(d);return self.send_json({'workspace':w})
        m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
        if m:
            w=d['workspaces'].get(m.group(1))
            if not w or u['id'] not in w.get('members',[]):return err(self,403,'forbidden')
            g={'id':uid(),'handle':x.get('handle',''),'name':x.get('name',''),'member_user_ids':x.get('user_ids',[]),'creator_id':u['id']}
            d.setdefault('groups',{}).setdefault(w['id'],{})[g['handle']]=g;save(d);return self.send_json({'group':{k:v for k,v in g.items() if k!='creator_id'}},201)
        m=re.match(r'/api/channels/([^/]+)$',p)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:return err(self,404,'not found')
            if 'topic' in x:
                if len(str(x['topic']))>250:return err(self,400,'topic too long')
                c['topic']=x['topic'];save(d);broadcast(d,c['id'],'channel.updated',{'channel':channel_obj(c)})
            return self.send_json({'channel':channel_obj(c)})
        return err(self,404,'not found')
    def do_DELETE(self):
        p,q=self.route();d=load();u=auth(self,d)
        if not u:return err(self,401,'unauthorized')
        m=re.match(r'/api/workspaces/([^/]+)/invitations/([^/]+)$',p)
        if m:
            d.get('invitations',{}).pop(m.group(2),None); save(d); return self.send_json({'deleted':True})
        m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p)
        if m:
            w=d['workspaces'].get(m.group(1)); gs=d.get('groups',{}).get(w['id'],{}) if w else {}
            gs.pop(m.group(2),None); save(d); return self.send_json({'deleted':True})
        m=re.match(r'/api/messages/([^/]+)/reactions/([^/]+)$',p)
        if m:
            z=d['messages'].get(m.group(1))
            if not z:return err(self,404,'not found')
            ids=z.setdefault('reactions',{}).setdefault(m.group(2),[]);z['reactions'][m.group(2)]=[x for x in ids if x!=u['id']]
            save(d);broadcast(d,z['channel_id'],'reaction.removed',{'message':msg_obj(d,z)})
            return self.send_json({'reactions':msg_obj(d,z)['reactions']})
        m=re.match(r'/api/messages/([^/]+)/pin$',p)
        if m and m.group(1) in d.get('pins',{}):
            d['pins'].pop(m.group(1),None);save(d);return self.send_json({'unpinned':True})
        m=re.match(r'/api/messages/([^/]+)$',p)
        if m and m.group(1) in d['messages']:
            z=d['messages'][m.group(1)]
            if z['author_id']!=u['id']:return err(self,403,'forbidden')
            z['deleted']=True;broadcast(d,z['channel_id'],'message.deleted',{'message_id':z['id']});return self.send_json({'deleted':True})
        return err(self,404,'not found')
    def websocket(self,d,u):
        if not u:return err(self,401,'unauthorized')
        key=self.headers.get('Sec-WebSocket-Key')
        if not key:return err(self,400,'websocket required')
        accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
        self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
        ent={'sock':self.connection,'subs':set(),'last':{}};WS.append(ent)
        self.connection.settimeout(0.2)
        try:
            while True:
                try:
                    z=ws_recv(self.connection)
                except socket.timeout:
                    z=None
                    snap=load()
                    for cid in list(ent['subs']):
                        ev=snap['events'].get(cid,[]); start=ent.setdefault('last',{}).get(cid,0)
                        for e in ev[start:]:
                            ws_send(self.connection,json.dumps(e)); ent['last'][cid]=e['event_id']
                    continue
                if not z:break
                x=json.loads(z);cid=str(x.get('channel_id'))
                if x.get('type')=='subscribe':
                    ent['subs'].add(cid); head=len(load()['events'].get(cid,[])); ent['last'][cid]=head
                    ws_send(self.connection,json.dumps({'type':'subscribed','channel_id':cid,'head_event_id':head}))
                elif x.get('type')=='resume':
                    ev=load()['events'].get(cid,[])
                    start=int(x.get('since_event_id',0))
                    for e in ev[start:]:ws_send(self.connection,json.dumps(e))
                    ent['subs'].add(cid);ent['last'][cid]=len(ev)
                    ws_send(self.connection,json.dumps({'type':'resumed','channel_id':cid,'head_event_id':len(ev)}))
        except Exception:pass
        finally:
            if ent in WS:WS.remove(ent)
    def send_ui(self):
        html=open('/app/index.html').read().encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(html)));self.end_headers();self.wfile.write(html)
class S(ThreadingHTTPServer):
    def __init__(self,a,n):super().__init__(a,H);self.node=n
def irc_client(s):
    nick=None;user=None;token=None;authed=False;registered=False;subs=set();buf=b''
    try:
      while True:
        b=s.recv(4096)
        if not b:break
        buf+=b
        while b'\r\n' in buf:
          line,buf=buf.split(b'\r\n',1); z=line.decode(errors='ignore').split(' ',2);cmd=z[0].upper()
          if cmd=='PASS':
            token=z[1] if len(z)>1 else ''
            if token not in load().get('tokens',{}): s.sendall(b':server 464 * :Password incorrect\r\n')
            else: authed=True
          elif cmd=='NICK':nick=z[1]
          elif cmd=='USER':
            user=z[1]
            if authed and nick and not registered:
                registered=True
                s.sendall((f':server 001 {nick} :Welcome\r\n:server 002 {nick} :Your host\r\n:server 003 {nick} :Server created\r\n:server 004 {nick} server huddle 1\r\n:server 005 {nick} CHANTYPES=# :are supported\r\n:server 422 {nick} :MOTD File is missing\r\n').encode())
          elif cmd=='PING':s.sendall(('PONG '+(z[1] if len(z)>1 else '')+'\r\n').encode())
          elif cmd=='QUIT':return
          elif cmd not in ('PASS','NICK','USER','PING','JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'):
            s.sendall((f':server 421 {nick or "*"} {cmd} :Unknown command\r\n').encode())
          elif cmd=='JOIN':
            d=load();u=d['users'].get(d['tokens'].get(token)); name=z[1].lstrip('#'); found=None
            for c in d['channels'].values():
              w=next((w for w in d['workspaces'].values() if w['id']==c['workspace_id']),None)
              if w and w['slug']+'/'+c['name']==name:found=c
            if found:
              subs.add(found['id']);s.sendall((f':{nick}!u@h JOIN #{name}\r\n:server 353 {nick} = #{name} :{nick}\r\n:server 366 {nick} #{name} :End of NAMES\r\n').encode())
            else:s.sendall((f':server 403 {nick} #{name} :No such channel\r\n').encode())
          elif cmd=='PRIVMSG' and len(z)>2:
            target=z[1].lstrip('#');body=z[2].lstrip(':');d=load();u=d['users'].get(d['tokens'].get(token))
            for c in d['channels'].values():
              w=next((w for w in d['workspaces'].values() if w['id']==c['workspace_id']),None)
              if u and w and w['slug']+'/'+c['name']==target:
                mid=uid();m={'id':mid,'channel_id':c['id'],'author_id':u['id'],'body':body,'parent_id':None,'created_at':now(),'edited_at':None,'reply_count':0,'file_ids':[fid for fid in x.get('file_ids',[]) if fid in d.get('files',{}) and d['files'][fid].get('uploader_id')==u['id']],'reactions':{},'mentions':list(dict.fromkeys([vv['id'] for name in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',body) for vv in d['users'].values() if vv['username']==name and vv['id'] in c.get('members',[]) and vv['id']!=u['id']])) };d['messages'][mid]=m;broadcast(d,c['id'],'message.created',{'message':msg_obj(d,m)})
    except:pass
    try:s.close()
    except:pass
def run_irc():
 s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
 while True:
  c,_=s.accept();threading.Thread(target=irc_client,args=(c,),daemon=True).start()
if __name__=='__main__':
 port=int(os.environ.get('PORT','8000'));node=port-8000
 threading.Thread(target=run_irc,daemon=True).start() if node==0 else None
 S(('127.0.0.1',port),node).serve_forever()
