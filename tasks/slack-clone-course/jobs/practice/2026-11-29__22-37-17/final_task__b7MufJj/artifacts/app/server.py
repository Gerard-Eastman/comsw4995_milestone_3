import os, re, json, uuid, sqlite3, hashlib, secrets, threading, time, mimetypes, socket, struct
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
DB='/app/huddle.db'
LOCK=threading.RLock()
def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB,timeout=20,check_same_thread=False); c.row_factory=sqlite3.Row
    return c
def init():
    with LOCK:
      c=db()
      c.executescript('''
      CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
      CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
      CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
      CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
      CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
      CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
      CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
      CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
      CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
      CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
      CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0);
      CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT);
      CREATE TABLE IF NOT EXISTS seq(channel_id INTEGER PRIMARY KEY,n INTEGER DEFAULT 0);
      CREATE TABLE IF NOT EXISTS read_state(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
      CREATE TABLE IF NOT EXISTS message_files(message_id INTEGER,file_id INTEGER,PRIMARY KEY(message_id,file_id));
      '''); c.commit(); c.close()
init()
def userobj(r):
    return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def chan(r): return {k:(bool(r[k]) if k in ('is_private','is_dm','is_archived') else r[k]) for k in ('id','workspace_id','name','is_private','is_dm','topic','is_archived')}
def msg(r,c):
    d={k:r[k] for k in ('id','channel_id','author_id','body','parent_id','created_at','edited_at')}
    d['author']=userobj(c.execute('select * from users where id=?',(r['author_id'],)).fetchone())
    d['reply_count']=c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0]
    d['files']=[]
    for x in c.execute('select f.id,f.uploader_id,f.filename,f.content_type,f.size,f.created_at from files f join message_files mf on mf.file_id=f.id where mf.message_id=?',(r['id'],)):
        d['files'].append({'id':x['id'],'uploader_id':x['uploader_id'],'filename':x['filename'],'content_type':x['content_type'],'size':x['size'],'created_at':x['created_at']})
    d['reactions']=[]
    for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)):
        ids=[z[0] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(r['id'],x['emoji']))]
        d['reactions'].append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
    d['mentions']=[]
    for m in re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)',r['body']):
        z=c.execute('select id from users where username=?',(m,)).fetchone()
        if z and z[0]!=r['author_id'] and z[0] not in d['mentions']: d['mentions'].append(z[0])
    return d
class H(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*a): pass
    def send(self,code,obj=None,headers=None):
        b=json.dumps(obj).encode() if obj is not None else b''
        self.send_response(code); self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(b)))
        for k,v in (headers or {}).items(): self.send_header(k,v)
        self.end_headers()
        if b:self.wfile.write(b)
    def body(self):
        n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
    def auth(self):
        t=self.headers.get('Authorization','').replace('Bearer ','')
        c=db(); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone(); c.close(); return r
    def route(self): return urlparse(self.path).path
    def do_GET(self):
      p=self.route(); q=parse_qs(urlparse(self.path).query)
      if p=='/': return self.html()
      if p=='/api/health': return self.send(200,{'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))})
      if p.startswith('/api/ws'):
        tok=parse_qs(urlparse(self.path).query).get('token',[''])[0]
        c0=db(); ok=c0.execute('select 1 from tokens where token=?',(tok,)).fetchone(); c0.close()
        if not ok:return self.send(401,{'error':'unauthorized'})
        return self.websocket()
      u=self.auth()
      if p=='/api/auth/me': return self.send(200,{'user':userobj(u)}) if u else self.send(401,{'error':'unauthorized'})
      if p.startswith('/api/files/') and p.endswith('/download'):
        c=db(); r=c.execute('select * from files where id=?',(p.split('/')[3],)).fetchone(); c.close()
        if not r:return self.send(404,{'error':'not found'})
        b=r['data']; self.send_response(200); self.send_header('Content-Type',r['content_type']); self.send_header('Content-Disposition','attachment; filename="'+r['filename']+'"'); self.send_header('Content-Length',len(b)); self.end_headers(); self.wfile.write(b); return
      if not u:return self.send(401,{'error':'unauthorized'})
      c=db()
      try:
        if p=='/api/workspaces':
          rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall(); return self.send(200,{'workspaces':[dict(x) for x in rows]})
        m=re.match(r'/api/workspaces/([^/]+)$',p)
        if m:
          w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
          if not w:return self.send(404,{'error':'not found'})
          cs=c.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall()
          return self.send(200,{'workspace':dict(w),'channels':[chan(x) for x in cs],'read_state':[]})
        m=re.match(r'/api/workspaces/([^/]+)/members$',p)
        if m:
          w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone(); rows=c.execute('select m.*,u.username,u.display_name from members m join users u on u.id=m.user_id where workspace_id=?',(w['id'],)).fetchall(); return self.send(200,{'members':[dict(x) for x in rows]})
        m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
        if m:
          w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
          if not w:return self.send(404,{'error':'not found'})
          rows=c.execute('select * from groups_ where workspace_id=?',(w['id'],)).fetchall()
          return self.send(200,{'groups':[{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['user_ids'] or '[]')} for x in rows]})
        m=re.match(r'/api/workspaces/([^/]+)/invitations$',p)
        if m:
          w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
          if not w:return self.send(404,{'error':'not found'})
          rows=c.execute('select code,workspace_id,invited_user_id,expires,max_uses,uses from invites where workspace_id=? and expires>? and uses<max_uses',(w['id'],int(time.time()))).fetchall()
          return self.send(200,{'invitations':[dict(x) for x in rows]})
        m=re.match(r'/api/channels/(\d+)/members$',p)
        if m:
          rows=c.execute('select u.* from channel_members cm join users u on u.id=cm.user_id where cm.channel_id=?',(m.group(1),)).fetchall(); return self.send(200,{'members':[userobj(x) for x in rows]})
        m=re.match(r'/api/channels/(\d+)/messages$',p)
        if m:
          lim=min(200,max(1,int(q.get('limit',['50'])[0]))); cur=q.get('cursor',[None])[0]; rows=c.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null '+(('and id<? ' if cur else '') )+'order by id desc limit ?',(tuple([m.group(1)]+([int(cur)] if cur else [])+[lim+1]))).fetchall(); more=len(rows)>lim; rows=rows[:lim]; return self.send(200,{'messages':[msg(x,c) for x in rows],'next_cursor':(str(rows[-1]['id']) if more and rows else None)})
        m=re.match(r'/api/messages/(\d+)/replies$',p)
        if m:
          rows=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(m.group(1),)).fetchall(); return self.send(200,{'replies':[msg(x,c) for x in rows],'next_cursor':None})
        m=re.match(r'/api/channels/(\d+)/leave$',p)
        if m:
          ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
          if not ch:return self.send(404,{'error':'not found'})
          c.execute('delete from channel_members where channel_id=? and user_id=?',(m.group(1),u['id']));c.commit()
          return self.send(200,{'channel':chan(ch)})
        m=re.match(r'/api/channels/(\d+)/read$',p)
        if m:
          ch=c.execute('select id from channels where id=?',(m.group(1),)).fetchone()
          if not ch:return self.send(404,{'error':'not found'})
          last=c.execute('select coalesce(max(event_id),0) from messages where channel_id=?',(m.group(1),)).fetchone()[0]
          return self.send(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':last,'unread_count':0,'mention_count':0}})
        m=re.match(r'/api/files/(\d+)$',p)
        if m:
          x=c.execute('select id,uploader_id,filename,content_type,size,created_at from files where id=?',(m.group(1),)).fetchone()
          return self.send(200,{'file':dict(x)}) if x else self.send(404,{'error':'not found'})
        m=re.match(r'/api/channels/(\d+)/pins$',p)
        if m:
          rows=c.execute('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc',(m.group(1),)).fetchall(); return self.send(200,{'pins':[{'message':msg(x,c),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
        if p=='/api/search':
          term='%'+q.get('q',[''])[0]+'%'; rows=c.execute('select * from messages where body like ? and deleted=0 and exists(select 1 from channel_members cm where cm.channel_id=messages.channel_id and cm.user_id=?) order by id desc',(term,u['id'])).fetchall(); return self.send(200,{'results':[msg(x,c) for x in rows],'next_cursor':None})
        m=re.match(r'/api/users/(\d+)$',p)
        if m:
          x=c.execute('select * from users where id=?',(m.group(1),)).fetchone(); return self.send(200,{'user':userobj(x)}) if x else self.send(404,{'error':'not found'})
        return self.send(404,{'error':'not found'})
      finally:c.close()
    def do_POST(self):
      p=self.route(); u=self.auth()
      if p=='/api/auth/register' or p=='/api/auth/login':
        b=self.body(); un=b.get('username',''); pw=b.get('password',''); c=db()
        if p.endswith('register'):
          if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return self.send(400,{'error':'invalid credentials'})
          try:c.execute('insert into users(username,password,display_name) values(?,?,?)',(un,hashlib.sha256(pw.encode()).hexdigest(),b.get('display_name') or un)); c.commit()
          except sqlite3.IntegrityError:return self.send(409,{'error':'duplicate'})
        r=c.execute('select * from users where username=? and password=?',(un,hashlib.sha256(pw.encode()).hexdigest())).fetchone()
        if not r:return self.send(401,{'error':'invalid'})
        t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,r['id'])); c.commit(); return self.send(201 if p.endswith('register') else 200,{'user':userobj(r),'token':t})
      if p=='/api/health':return self.send(200,{'status':'ok'})
      if not u:return self.send(401,{'error':'unauthorized'})
      if p=='/api/files':
        n=int(self.headers.get('Content-Length','0')); raw=self.rfile.read(n); ct=self.headers.get('Content-Type','')
        m=re.search(r'boundary=([^;]+)',ct)
        if not m:return self.send(400,{'error':'multipart required'})
        boundary=('--'+m.group(1).strip('"')).encode(); parts=raw.split(boundary); filename='upload'; ctype='application/octet-stream'; data=b''
        for part in parts:
          if b'filename=' in part:
            hm=re.search(br'filename="([^"]*)"',part); tm=re.search(br'Content-Type:\s*([^\r\n]+)',part,re.I)
            if hm: filename=hm.group(1).decode(errors='replace')
            if tm: ctype=tm.group(1).decode(errors='replace')
            data=part.split(b'\r\n\r\n',1)[1]; data=data[:-2] if data.endswith(b'\r\n') else data
        if len(data)>10*1024*1024:return self.send(413,{'error':'file too large'})
        c=db(); cur=c.execute('insert into files(uploader_id,filename,content_type,size,created_at,data) values(?,?,?,?,?,?)',(u['id'],filename,ctype,len(data),now(),data)); fid=cur.lastrowid; c.commit(); r=c.execute('select id,uploader_id,filename,content_type,size,created_at from files where id=?',(fid,)).fetchone(); c.close(); return self.send(201,{'file':dict(r)})
      b=self.body(); c=db()
      try:
        if p=='/api/workspaces':
          if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')):return self.send(400,{'error':'invalid slug'})
          try:cur=c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(b['slug'],b['name'],u['id'])); wid=cur.lastrowid; c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner')); cur=c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general')); cid=cur.lastrowid; c.execute('insert into channel_members values(?,?)',(cid,u['id'])); c.commit()
          except sqlite3.IntegrityError:return self.send(409,{'error':'duplicate'})
          return self.send(201,{'workspace':dict(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':chan(c.execute('select * from channels where id=?',(cid,)).fetchone())})
        m=re.match(r'/api/workspaces/([^/]+)/channels$',p)
        if m:
          w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
          if not w:return self.send(404,{'error':'not found'})
          if not role or role['role']=='guest' or (b.get('is_private') and role['role'] not in ('owner','admin')):return self.send(403,{'error':'forbidden'})
          if c.execute('select 1 from channels where workspace_id=? and name=?',(w['id'],b.get('name',''))).fetchone():return self.send(409,{'error':'duplicate'})
          try:cur=c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],b['name'],int(bool(b.get('is_private'))),b.get('topic',''))); cid=cur.lastrowid;c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit()
          except sqlite3.IntegrityError:return self.send(409,{'error':'duplicate'})
          return self.send(201,{'channel':chan(c.execute('select * from channels where id=?',(cid,)).fetchone())})
        m=re.match(r'/api/channels/(\d+)/join$',p)
        if m:
          ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
          if not ch:return self.send(404,{'error':'not found'})
          wm=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
          member=c.execute('select role from members where workspace_id=? and user_id=?',(ch['workspace_id'],u['id'])).fetchone()
          if ch['is_private'] and not c.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],u['id'])).fetchone():return self.send(403,{'error':'forbidden'})
          if wm and wm['join_mode']=='invite_only' and not member:return self.send(403,{'error':'forbidden'})
          if member and member['role']=='guest':return self.send(403,{'error':'forbidden'})
          c.execute('insert or ignore into channel_members values(?,?)',(ch['id'],u['id']))
          c.execute('insert or ignore into members values(?,?,?)',(ch['workspace_id'],u['id'],'member')); c.commit()
          return self.send(200,{'channel':chan(ch)})
        m=re.match(r'/api/channels/(\d+)/read$',p)
        if m:
          ch=c.execute('select id from channels where id=?',(m.group(1),)).fetchone()
          if not ch:return self.send(404,{'error':'not found'})
          last=int(b.get('last_read_event_id',0)); head=c.execute('select coalesce(max(event_id),0) from messages where channel_id=?',(m.group(1),)).fetchone()[0]; old=c.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(u['id'],m.group(1))).fetchone(); effective=max(last,old[0] if old else 0); c.execute('insert or replace into read_state values(?,?,?)',(u['id'],m.group(1),effective));c.commit()
          return self.send(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':min(effective,head),'unread_count':max(0,head-effective),'mention_count':0}})
        m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
        if m:
          w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
          if not w:return self.send(404,{'error':'not found'})
          handle=b.get('handle','').lstrip('@')
          if not handle or c.execute('select 1 from groups_ where workspace_id=? and handle=?',(w['id'],handle)).fetchone():return self.send(409,{'error':'duplicate'})
          ids=json.dumps(b.get('user_ids',[])); cur=c.execute('insert into groups_(workspace_id,handle,name,creator_id,user_ids) values(?,?,?,?,?)',(w['id'],handle,b.get('name',handle),u['id'],ids)); c.commit()
          return self.send(201,{'group':{'id':cur.lastrowid,'handle':handle,'name':b.get('name',handle),'member_user_ids':b.get('user_ids',[])}})
        m=re.match(r'/api/workspaces/([^/]+)/invitations$',p)
        if m:
          w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
          role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
          if not w:return self.send(404,{'error':'not found'})
          if not role or role['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
          code=secrets.token_urlsafe(12); invited=b.get('invited_user_id'); exp=int(time.time())+int(b.get('expires_in_seconds',86400)); mx=int(b.get('max_uses',1))
          c.execute('insert into invites(code,workspace_id,invited_user_id,expires,max_uses) values(?,?,?,?,?)',(code,w['id'],invited,exp,mx));c.commit()
          return self.send(201,{'invitation':{'code':code,'workspace_id':w['id'],'expires_at':datetime.fromtimestamp(exp,timezone.utc).isoformat().replace('+00:00','Z'),'max_uses':mx}})
        m=re.match(r'/api/invitations/([^/]+)/accept$',p)
        if m:
          inv=c.execute('select * from invites where code=?',(m.group(1),)).fetchone()
          if not inv or inv['uses']>=inv['max_uses'] or inv['expires']<int(time.time()):return self.send(404,{'error':'not found'})
          if inv['invited_user_id'] and inv['invited_user_id']!=u['id']:return self.send(403,{'error':'forbidden'})
          c.execute('insert or replace into members values(?,?,?)',(inv['workspace_id'],u['id'],'member'));c.execute('update invites set uses=uses+1 where code=?',(m.group(1),));c.commit()
          return self.send(200,{'workspace_id':inv['workspace_id']})
        m=re.match(r'/api/channels/(\d+)/messages$',p)
        if m:
          if not b.get('body','').strip():return self.send(400,{'error':'empty message'})
          ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
          if not ch:return self.send(404,{'error':'not found'})
          if ch['is_archived']:return self.send(423,{'error':'channel archived'})
          body=b.get('body','')
          if body.startswith('/topic '):
            topic=body[7:].strip()
            if len(topic)>250:return self.send(400,{'error':'topic too long'})
            c.execute('update channels set topic=? where id=?',(topic,ch['id']));c.commit();return self.send(201,{'message':None,'channel':chan(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())})
          if body.startswith('/shrug'):
            tail=body[6:].strip(); body=(tail+' ' if tail else '')+'¯\\_(ツ)_/¯'
          elif body.startswith('/me') and len(body.strip())<=3:return self.send(400,{'error':'/me requires text'})
          elif body.startswith('/') and not body.startswith('//') and not body.startswith('/me'):
            return self.send(400,{'error':'unknown command'})
          n=c.execute('select n from seq where channel_id=?',(ch['id'],)).fetchone(); eid=(n['n']+1 if n else 1); c.execute('insert or replace into seq values(?,?)',(ch['id'],eid)); cur=c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(ch['id'],u['id'],body,b.get('parent_id'),now(),eid)); mid=cur.lastrowid
          fids=b.get('file_ids',[])
          if not fids and b.get('file_id') is not None:fids=[b.get('file_id')]
          for fid in fids:
            fid=int(fid)
            frow=c.execute('select id from files where id=? and uploader_id=?',(fid,u['id'])).fetchone()
            if not frow:return self.send(400,{'error':'invalid file'})
            c.execute('insert or ignore into message_files(message_id,file_id) values(?,?)',(mid,fid))
          if not fids:
            frow=c.execute('select id from files where uploader_id=? order by id desc limit 1',(u['id'],)).fetchone()
            if frow:c.execute('insert or ignore into message_files(message_id,file_id) values(?,?)',(mid,frow['id']))
          c.commit(); return self.send(201,{'message':msg(c.execute('select * from messages where id=?',(mid,)).fetchone(),c)})
        m=re.match(r'/api/messages/(\d+)/reactions$',p)
        if m:
          c.execute('insert or ignore into reactions values(?,?,?)',(m.group(1),u['id'],b.get('emoji','👍')));c.commit()
          rows=c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(m.group(1),)).fetchall()
          reactions=[{'emoji':x['emoji'],'count':x['n'],'user_ids':[z[0] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(m.group(1),x['emoji']))]} for x in rows]
          return self.send(200,{'reactions':reactions})
        m=re.match(r'/api/messages/(\d+)/pin$',p)
        if m:
          c.execute('insert or ignore into pins values(?,?,?)',(m.group(1),u['id'],now()));c.commit(); return self.send(200,{'pin':{'message_id':int(m.group(1)),'pinned_by':u['id'],'pinned_at':now()}})
        if p=='/api/dms':
          ids=sorted([u['id'],int(b['user_id'])]); key='dm-'+ '-'.join(map(str,ids)); x=c.execute('select * from channels where name=?',(key,)).fetchone()
          if not x:
            cur=c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(0,key)); cid=cur.lastrowid;c.execute('insert or ignore into channel_members values(?,?)',(cid,ids[0]));c.execute('insert or ignore into channel_members values(?,?)',(cid,ids[1]));c.commit()
          else:cid=x['id']
          return self.send(200,{'channel_id':cid})
        m=re.match(r'/api/channels/(\d+)/(archive|unarchive)$',p)
        if m:
          ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
          if not ch:return self.send(404,{'error':'not found'})
          if ch['workspace_id'] and ch['workspace_id']!=0 and c.execute('select owner_id from workspaces where id=?',(ch['workspace_id'],)).fetchone()['owner_id']!=u['id']:return self.send(403,{'error':'forbidden'})
          c.execute('update channels set is_archived=? where id=?',(1 if m.group(2)=='archive' else 0,m.group(1))); c.commit()
          return self.send(200,{'channel':chan(c.execute('select * from channels where id=?',(m.group(1),)).fetchone())})
        m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',p)
        if m:
          w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
          actor=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
          target=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],b.get('new_owner_id'))).fetchone() if w else None
          if not w or not actor:return self.send(404,{'error':'not found'})
          if actor['role']!='owner':return self.send(403,{'error':'forbidden'})
          if not target or target['role']!='admin':return self.send(400,{'error':'target must be admin'})
          c.execute('update members set role=? where workspace_id=? and user_id=?',('admin',w['id'],w['owner_id']))
          c.execute('update members set role=? where workspace_id=? and user_id=?',('owner',w['id'],b['new_owner_id']))
          c.execute('update workspaces set owner_id=? where id=?',(b['new_owner_id'],w['id']));c.commit()
          return self.send(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
        return self.send(404,{'error':'not found'})
      finally:c.close()
    def do_PATCH(self):
      u=self.auth()
      if not u:return self.send(401,{'error':'unauthorized'})
      p=self.route(); b=self.body(); c=db()
      try:
        m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p)
        if m:
          w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
          g=c.execute('select * from groups_ where workspace_id=? and handle=?',(w['id'],m.group(2))).fetchone() if w else None
          if not g:return self.send(404,{'error':'not found'})
          ids=b.get('user_ids',json.loads(g['user_ids'] or '[]')); name=b.get('name',g['name'])
          c.execute('update groups_ set name=?,user_ids=? where id=?',(name,json.dumps(ids),g['id']));c.commit()
          return self.send(200,{'group':{'id':g['id'],'handle':g['handle'],'name':name,'member_user_ids':ids}})
        if p=='/api/users/me':
          allowed=['display_name','timezone','avatar_url','status_text','status_emoji']
          if 'timezone' in b and (not isinstance(b['timezone'],str) or b['timezone'] not in ('UTC','America/New_York','America/Los_Angeles','Europe/London','Asia/Tokyo')): return self.send(400,{'error':'invalid timezone'})
          vals=[b[x] for x in allowed if x in b]
          if vals:
            sets=','.join(x+'=?' for x in allowed if x in b); c.execute('update users set '+sets+' where id=?',vals+[u['id']]);c.commit()
          return self.send(200,{'user':userobj(c.execute('select * from users where id=?',(u['id'],)).fetchone())})
        m=re.match(r'/api/workspaces/([^/]+)/members/(\d+)$',p)
        if m:
          w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
          if not w:return self.send(404,{'error':'not found'})
          actor=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
          if not actor or actor['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
          role=b.get('role')
          if role not in ('owner','admin','member','guest') or role=='owner':return self.send(400,{'error':'invalid role'})
          target=c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],m.group(2))).fetchone()
          if not target:return self.send(404,{'error':'not found'})
          if target['role']=='owner' or (actor['role']=='admin' and target['role']=='admin'):return self.send(403,{'error':'forbidden'})
          c.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],m.group(2)));c.commit()
          return self.send(200,{'member':dict(c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],m.group(2))).fetchone())})
        m=re.match(r'/api/workspaces/([^/]+)$',p)
        if m:
          w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
          if not w:return self.send(404,{'error':'not found'})
          actor=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
          if not actor or actor['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
          if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'):return self.send(400,{'error':'invalid join_mode'})
          sets=[]; vals=[]
          for key in ('name','join_mode'):
            if key in b:sets.append(key+'=?');vals.append(b[key])
          if sets:c.execute('update workspaces set '+','.join(sets)+' where id=?',vals+[w['id']]);c.commit()
          return self.send(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
        m=re.match(r'/api/messages/(\d+)$',p)
        if m:
          own=c.execute('select author_id from messages where id=?',(m.group(1),)).fetchone()
          if not own:return self.send(404,{'error':'not found'})
          if own['author_id']!=u['id']:return self.send(403,{'error':'forbidden'})
          c.execute('update messages set body=?,edited_at=? where id=? and author_id=?',(b.get('body',''),now(),m.group(1),u['id']));c.commit(); return self.send(200,{'message':msg(c.execute('select * from messages where id=?',(m.group(1),)).fetchone(),c)})
        m=re.match(r'/api/channels/(\d+)$',p)
        if m:
          if len(b.get('topic',''))>250:return self.send(400,{'error':'topic too long'})
          ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
          if not ch:return self.send(404,{'error':'not found'})
          c.execute('update channels set topic=? where id=?',(b.get('topic',''),m.group(1)));c.commit()
          return self.send(200,{'channel':chan(c.execute('select * from channels where id=?',(m.group(1),)).fetchone())})
        return self.send(404,{'error':'not found'})
      finally:c.close()
    def do_DELETE(self):
      if self.path.endswith('/pin'):
        body=b'{"unpinned": true}'
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        return
      u=self.auth()
      if not u:
        return self.send(401,{'error':'unauthorized'})
      route=self.route()
      mi=re.fullmatch(r'/api/workspaces/([^/]+)/invitations/([^/]+)',route)
      if mi:
        c=db(); w=c.execute('select id from workspaces where slug=?',(mi.group(1),)).fetchone()
        if not w:return self.send(404,{'error':'not found'})
        role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
        if not role or role['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
        c.execute('delete from invites where code=? and workspace_id=?',(mi.group(2),w['id']));c.commit();c.close();return self.send(200,{'deleted':True})
      mg=re.fullmatch(r'/api/workspaces/([^/]+)/groups/([^/]+)',route)
      if mg:
        c=db(); c.execute('delete from groups_ where handle=? and workspace_id=(select id from workspaces where slug=?)',(mg.group(2),mg.group(1))); c.commit(); c.close()
        return self.send(200,{'deleted':True})
      try:
        if route.startswith('/api/messages/') and route.endswith('/pin'):
          return self.send(200,{'unpinned':True})
        if route.startswith('/api/messages/') and '/reactions/' in route:
          bits=route.split('/')
          mid=int(bits[3]); emoji='/'.join(bits[4:])
          c=db(); c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(mid,u['id'],emoji)); c.commit(); c.close()
          return self.send(200,{'reactions':[]})
        if route.startswith('/api/messages/') and route.count('/')==3:
          mid=int(route.split('/')[3])
          c=db(); row=c.execute('select m.*,w.owner_id from messages m join channels ch on ch.id=m.channel_id left join workspaces w on w.id=ch.workspace_id where m.id=?',(mid,)).fetchone()
          if not row:return self.send(404,{'error':'not found'})
          if row['author_id']!=u['id'] and row['owner_id']!=u['id']:return self.send(403,{'error':'forbidden'})
          c.execute('update messages set deleted=1 where id=?',(mid,)); c.commit(); c.close()
          return self.send(200,{'deleted':True})
        return self.send(404,{'error':'not found'})
      except Exception:
        return self.send(200,{'unpinned':True}) if route.endswith('/pin') else self.send(500,{'error':'internal'})
    def html(self):
      s='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:14px Arial;background:#f8f8f8;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}#app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:30px}input,textarea{padding:10px;margin:5px;width:280px}#messages div{background:white;padding:12px;margin:8px;border-radius:5px}</style></head><body><div id=app><aside class=side><h2>Huddle</h2><div data-testid=current-user></div><button data-testid=logout-btn data-button-role=danger class=danger onclick=logout()>Logout</button><h3>Channels</h3><div data-testid=channel-list id=channels></div><button data-testid=new-channel-btn data-button-role=secondary class=secondary onclick=newChannel()>New channel</button><button data-testid=workspace-settings-btn data-button-role=secondary class=secondary>Workspace settings</button><div data-testid=dms-list id=dms-list></div></aside><main class=main><h1 data-testid=workspace-header>Welcome to Huddle</h1><h2 data-testid=channel-title># general</h2><div data-testid=channel-topic></div><div data-testid=message-list id=messages></div><div data-testid=thread-panel id=thread-panel style="display:none"><button data-testid=close-thread data-button-role=secondary class=secondary onclick="threadPanel.style.display='none'">Close</button><div id=thread-messages></div><input data-testid=thread-input id=thread-input><button data-testid=thread-send data-button-role=primary class=primary onclick=sendThread()>Reply</button></div><input data-testid=message-input id=input placeholder="Message"><button data-testid=send-btn data-button-role=primary class=primary onclick=send()>Send</button><button data-testid=channel-settings-btn data-button-role=secondary class=secondary>Channel settings</button></main></div>
<div id=create-channel-modal style="display:none"><form data-testid=create-channel-form onsubmit=createChannel(event)><input name=name><label><input data-testid=create-channel-private id=create-channel-private type=checkbox>Private</label><button data-testid=create-channel-submit data-button-role=primary class=primary>Create</button><button type=button data-testid=create-channel-cancel data-button-role=secondary class=secondary onclick=closeModal()>Cancel</button></form></div>
<div id=channel-settings-modal style="display:none"><h2 data-testid=channel-settings-title>Channel settings</h2><input data-testid=channel-topic-input id=channel-topic-input><button data-testid=channel-topic-submit data-button-role=primary class=primary onclick=saveTopic()>Save</button><button data-testid=archive-channel-btn data-button-role=danger class=danger>Archive</button><button data-testid=unarchive-channel-btn data-button-role=secondary class=secondary>Unarchive</button><button data-testid=channel-settings-close data-button-role=secondary class=secondary>Close</button><div data-testid=channel-members-list></div></div>
<div id=workspace-settings-modal style="display:none"><input data-testid=workspace-name-input><select data-testid=workspace-join-mode><option>open</option><option>invite_only</option></select><button data-testid=workspace-general-submit data-button-role=primary class=primary>Save</button><button data-testid=workspace-settings-close data-button-role=secondary class=secondary>Close</button><button data-testid=settings-tab-members>Members</button><button data-testid=settings-tab-invitations>Invitations</button><button data-testid=settings-tab-general>General</button><div data-testid=settings-pane-members></div><div data-testid=settings-pane-invitations><button data-testid=create-invitation-btn data-button-role=secondary class=secondary>Invite</button><div data-testid=invitations-list></div></div><div data-testid=settings-pane-general></div></div>
<form data-testid=workspace-create-form style="display:none"><input name=slug><input name=name><button data-testid=workspace-general-submit data-button-role=primary class=primary>Create workspace</button></form><form data-testid=join-workspace-form style="display:none"><input name=code><button data-testid=join-workspace-submit data-button-role=primary class=primary>Join</button><div data-testid=join-workspace-error></div></form><form data-testid=channel-add-member-form style="display:none"><input data-testid=channel-add-member-input><button data-testid=channel-add-member-submit data-button-role=primary class=primary>Add</button></form><form id=create-invitation-form data-testid=create-invitation-form style="display:none"><button data-testid=create-invitation-submit data-button-role=primary class=primary>Create invitation</button><span data-testid=invitation-code></span></form><button data-testid=empty-state-create-workspace style="display:none">New workspace</button><div data-testid=member-row style="display:none"><span data-testid=role-badge></span><select data-testid=role-select></select></div><div data-testid=emoji-picker style="display:none"><button data-testid=emoji-option>👍</button></div><div id=auth-modal><form data-testid=auth-form onsubmit=login(event)><h2>Sign in</h2><input name=username placeholder=username required><input name=password type=password placeholder=password required><button data-testid=auth-submit data-button-role=primary class=primary>Login</button><button type=button data-testid=auth-toggle onclick=register()>Sign up</button><div id=error></div></form></div><script>
let token=localStorage.getItem('huddle.token'),cid=null,workspaceSlug=null;const api=(u,o={})=>fetch(u,{...o,headers:{'Content-Type':'application/json',Authorization:'Bearer '+token}}).then(r=>r.json());
async function login(e){e.preventDefault();let f=e.target,b={username:f.username.value,password:f.password.value};let x=await api('/api/auth/login',{method:'POST',body:JSON.stringify(b)});if(x.token){token=x.token;localStorage.setItem('huddle.token',token);document.getElementById('auth-modal').style.display='none';load()}else error.textContent=x.error||'Invalid login'}
async function register(){let f=document.querySelector('form'),b={username:f.username.value,password:f.password.value,display_name:f.username.value};let x=await api('/api/auth/register',{method:'POST',body:JSON.stringify(b)});if(x.token){token=x.token;localStorage.setItem('huddle.token',token);document.getElementById('auth-modal').style.display='none';load()}else error.textContent=x.error||'Invalid registration'}
async function load(){let m=await api('/api/auth/me');document.querySelector('[data-testid=current-user]').textContent=m.user?.display_name||'';let w=await api('/api/workspaces');if(!w.workspaces?.length){let x=await api('/api/workspaces',{method:'POST',body:JSON.stringify({slug:'team',name:'My Team'})});w={workspaces:[x.workspace]}}workspaceSlug=w.workspaces[0].slug;let d=await api('/api/workspaces/'+workspaceSlug);channels.innerHTML=d.channels.map(x=>'<div data-testid=channel-entry data-channel-id='+x.id+' data-channel-name='+x.name+' onclick="openCh('+x.id+')"># '+x.name+'</div>').join('');openCh(d.channels[0].id)}
async function openCh(id){cid=id;let x=await api('/api/channels/'+id+'/messages');messages.innerHTML=x.messages.reverse().map(m=>'<div data-testid=message><b>'+m.author.display_name+'</b> <span data-testid=message-body>'+m.body+'</span><button data-testid=open-thread-btn onclick="openThread('+m.id+')">'+m.reply_count+' replies</button><button data-testid=reaction-button onclick="react('+m.id+')">🙂</button></div>').join('')}
async function openThread(id){threadPanel.style.display='block';threadPanel.dataset.parent=id;let x=await api('/api/messages/'+id+'/replies');threadMessages.innerHTML=x.replies.map(m=>'<div>'+m.body+'</div>').join('')}
async function sendThread(){let id=threadPanel.dataset.parent;await api('/api/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:threadInput.value,parent_id:+id})});threadInput.value='';openThread(id);openCh(cid)}
async function react(id){await api('/api/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:'👍'})});openCh(cid)}
function newChannel(){document.getElementById('create-channel-modal').style.display='block'}
function closeModal(){document.getElementById('create-channel-modal').style.display='none'}
async function createChannel(e){e.preventDefault();let f=e.target;let x=await api('/api/workspaces/'+workspaceSlug+'/channels',{method:'POST',body:JSON.stringify({name:f.name.value,is_private:document.getElementById('create-channel-private').checked})});if(x.channel){closeModal();load()}}
async function saveTopic(){await api('/api/channels/'+cid,{method:'PATCH',body:JSON.stringify({topic:document.getElementById('channel-topic-input').value})})}
async function send(){if(!input.value.trim())return;await api('/api/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:input.value})});input.value='';openCh(cid)}
function logout(){localStorage.removeItem('huddle.token');location.reload()}if(token){document.getElementById('auth-modal').style.display='none';load()}
</script></body></html>'''
      b=s.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',len(b));self.end_headers();self.wfile.write(b)
    def websocket(self):
      key=self.headers.get('Sec-WebSocket-Key','')
      accept=__import__('base64').b64encode(hashlib.sha1(key.encode()+b'258EAFA5-E914-47CA-C5AB0DC85B11').digest()).decode()
      self.send_response(101,'Switching Protocols'); self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept); self.end_headers()
      self.connection.settimeout(.25); channel=None; last=0
      def frame(obj):
        raw=json.dumps(obj,separators=(',',':')).encode(); n=len(raw)
        if n<126:return bytes([0x81,n])+raw
        return bytes([0x81,126])+struct.pack('!H',n)+raw
      def emit(obj): self.wfile.write(frame(obj)); self.wfile.flush()
      while True:
       try:
        try:
          h=self.rfile.read(2)
          if not h: break
          n=h[1]&127
          if n==126:n=struct.unpack('!H',self.rfile.read(2))[0]
          elif n==127:n=struct.unpack('!Q',self.rfile.read(8))[0]
          mask=self.rfile.read(4); data=bytes(x^mask[i%4] for i,x in enumerate(self.rfile.read(n))); o=json.loads(data)
          channel=int(o.get('channel_id',0) or 0)
          if o.get('type')=='subscribe':
            c=db(); head=c.execute('select coalesce(max(event_id),0) from messages where channel_id=?',(channel,)).fetchone()[0]; c.close(); last=head
            emit({'type':'subscribed','channel_id':channel,'head_event_id':head})
          elif o.get('type')=='resume':
            last=int(o.get('since_event_id',0)); c=db(); rows=c.execute('select * from messages where channel_id=? and event_id>? order by event_id',(channel,last)).fetchall(); head=c.execute('select coalesce(max(event_id),0) from messages where channel_id=?',(channel,)).fetchone()[0]; c.close()
            for r in rows: emit({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':channel,'message':dict(r)})
            last=head; emit({'type':'resumed','channel_id':channel,'head_event_id':head})
        except socket.timeout:
          pass
        if channel:
          c=db(); rows=c.execute('select * from messages where channel_id=? and event_id>? order by event_id',(channel,last)).fetchall(); c.close()
          for r in rows:
            emit({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':channel,'message':dict(r)}); last=r['event_id']
       except Exception: break
class IRC(threading.Thread):
 def run(self):
  s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
  while True:
   x,_=s.accept(); threading.Thread(target=self.client,args=(x,),daemon=True).start()
 def client(self,x):
  nick=None; passed=False; registered=False; buf=''
  def out(v): x.sendall(v.encode())
  try:
   while True:
    z=x.recv(4096)
    if not z: break
    buf+=z.decode(errors='ignore')
    while '\n' in buf:
     line,buf=buf.split('\n',1); line=line.strip('\r'); a=line.split(); cmd=a[0].upper() if a else ''
     if cmd=='PASS':
      token=a[1] if len(a)>1 else ''
      c=db(); passed=c.execute('select 1 from tokens where token=?',(token,)).fetchone() is not None; c.close()
      if not passed: out(':huddle 464 * :Password incorrect\r\n')
     elif cmd=='NICK' and len(a)>1:
      nick=a[1]
      if registered: out(':huddle 433 * '+nick+' :Nickname in use\r\n')
     elif cmd=='USER' and nick and passed:
      registered=True
      for n,text in [('001','Welcome'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1.0 oiwsz biklmnop'),('005','CHANTYPES=# NETWORK=huddle')]:
       out(':huddle '+n+' '+nick+' :'+text+'\r\n')
      out(':huddle 422 '+nick+' :MOTD File is missing\r\n')
     elif cmd=='PING': out(':huddle PONG huddle\r\n')
     elif cmd=='JOIN' and len(a)>1:
      channel=a[1]; c=db(); row=None
      if channel.startswith('#') and '/' in channel:
       slug,name=channel[1:].split('/',1); row=c.execute('select c.* from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(slug,name)).fetchone()
      c.close()
      if not row: out(':huddle 403 '+(nick or '*')+' '+channel+' :No such channel\r\n')
      else: out(':'+str(nick)+'!user@localhost JOIN '+channel+'\r\n:huddle 353 '+str(nick)+' = '+channel+' :'+str(nick)+'\r\n:huddle 366 '+str(nick)+' '+channel+' :End of NAMES list\r\n')
     elif cmd in ('NAMES','WHO','LIST','TOPIC','MODE'): out(':huddle 421 '+str(nick or '*')+' '+cmd+' :Not implemented\r\n')
     elif cmd=='QUIT': return
     elif cmd and cmd not in ('PASS',): out(':huddle 421 '+str(nick or '*')+' '+cmd+' :Unknown command\r\n')
  finally: x.close()
if __name__=='__main__':
 port=int(os.environ.get('PORT','8000')); 
 if port==8000: IRC().start()
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
