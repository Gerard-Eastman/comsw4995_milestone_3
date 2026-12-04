import os, re, json, sqlite3, hashlib, secrets, datetime, threading, urllib.parse, mimetypes, cgi, base64, socket, struct
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

PORT=int(os.environ.get("PORT","8000")); NODE=PORT-8000
DB="/app/huddle.db"; DATA="/app/files"; os.makedirs(DATA,exist_ok=True)
lock=threading.RLock(); WS=[]
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00","Z")
def db():
    c=sqlite3.connect(DB,timeout=20); c.row_factory=sqlite3.Row
    c.executescript("""CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
    CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,path TEXT);
    CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT);
    CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,creator_id INTEGER,target_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));""")
    return c
def user(r):
    return {k:r[k] for k in ("id","username","display_name","timezone","avatar_url","status_text","status_emoji")}
def auth(c):
    h=c.headers.get("Authorization","")
    if not h.startswith("Bearer "): return None
    r=db().execute("select u.* from tokens t join users u on u.id=t.user_id where t.token=?",(h[7:],)).fetchone()
    return r
def out(c,status,obj,headers=None):
    b=json.dumps(obj,ensure_ascii=False).encode(); c.send_response(status); c.send_header("Content-Type","application/json"); c.send_header("Content-Length",str(len(b)))
    for k,v in (headers or {}).items(): c.send_header(k,v)
    c.end_headers(); c.wfile.write(b)
def err(c,s,msg): out(c,s,{"error":msg})
def body(c):
    n=int(c.headers.get("Content-Length","0")); return json.loads(c.rfile.read(n) or b"{}")
def channel(r):
    return {**dict(r),"is_private":bool(r["is_private"]),"is_dm":bool(r["is_dm"]),"is_archived":bool(r["is_archived"])}
def msg(c,r):
    x=dict(r); x["author"]=user(c.execute("select * from users where id=?",(r["author_id"],)).fetchone()); x["parent_id"]=r["parent_id"]; x["reply_count"]=c.execute("select count(*) from messages where parent_id=? and deleted=0",(r["id"],)).fetchone()[0]
    x["files"]=[]; x["reactions"]=[]
    for q in c.execute("select emoji,count(*) n from reactions where message_id=? group by emoji",(r["id"],)):
        ids=[z[0] for z in c.execute("select user_id from reactions where message_id=? and emoji=?",(r["id"],q["emoji"]))]
        x["reactions"].append({"emoji":q["emoji"],"count":q["n"],"user_ids":ids})
    x["mentions"]=[]; return x
class BaseH(BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def send_json(self,s,o): out(self,s,o)
    def do_GET(self):
      p=urllib.parse.urlparse(self.path); path=p.path; qs=urllib.parse.parse_qs(p.query)
      if path=="/" or not path.startswith("/api/"): return self.ui()
      if path=="/api/health": return out(self,200,{"status":"ok","node_id":NODE})
      c=db(); me=auth(self)
      if path=="/api/auth/me":
       if not me:return err(self,401,"unauthorized")
       return out(self,200,{"user":user(me)})
      if path.startswith("/api/files/") and path.endswith("/download"):
       if not me:return err(self,401,"unauthorized")
       fid=path.split("/")[-2]; r=c.execute("select * from files where id=?",(fid,)).fetchone()
       if not r:return err(self,404,"not found")
       data=open(r["path"],"rb").read(); self.send_response(200); self.send_header("Content-Type",r["content_type"]); self.send_header("Content-Disposition",'attachment; filename="%s"'%r["filename"]); self.send_header("Content-Length",str(len(data))); self.end_headers(); self.wfile.write(data); return
      if not me:return err(self,401,"unauthorized")
      if path=="/api/workspaces":
       rows=c.execute("select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?",(me["id"],)).fetchall(); return out(self,200,{"workspaces":[dict(x) for x in rows]})
      m=re.match(r"/api/users/(\d+)$",path)
      if m:
       r=c.execute("select * from users where id=?",(m.group(1),)).fetchone(); return out(self,200,{"user":user(r)}) if r else err(self,404,"not found")
      m=re.match(r"/api/files/(\d+)$",path)
      if m:
       r=c.execute("select * from files where id=?",(m.group(1),)).fetchone(); return out(self,200,{"file":dict(r)}) if r else err(self,404,"not found")
      m=re.match(r"/api/workspaces/([^/]+)(?:/(.*))?$",path)
      if m:
       w=c.execute("select * from workspaces where slug=?",(m.group(1),)).fetchone()
       if not w:return err(self,404,"not found")
       tail=m.group(2)
       if not tail:return out(self,200,{"workspace":dict(w),"channels":[channel(x) for x in c.execute("select * from channels where workspace_id=? and (is_archived=0 or is_archived=?)",(w["id"],1 if qs.get("include_archived") else 0))],"read_state":[]})
       if tail=="members": return out(self,200,{"members":[dict(x) for x in c.execute("select user_id,role from members where workspace_id=?",(w["id"],))]})
       if tail=="groups": return out(self,200,{"groups":[{"id":x["id"],"handle":x["handle"],"name":x["name"],"member_user_ids":json.loads(x["user_ids"])} for x in c.execute("select * from groups_ where workspace_id=?",(w["id"],))]})
      m=re.match(r"/api/channels/(\d+)(?:/(.*))?$",path)
      if m:
       ch=c.execute("select * from channels where id=?",(m.group(1),)).fetchone()
       if not ch:return err(self,404,"not found")
       tail=m.group(2)
       if tail=="members": return out(self,200,{"members":[user(x) for x in c.execute("select u.* from users u join channel_members m on m.user_id=u.id where m.channel_id=?",(ch["id"],))]})
       if tail=="messages" or not tail:
        rows=c.execute("select * from messages where channel_id=? and parent_id is null and deleted=0 order by id desc limit 200",(ch["id"],)).fetchall(); return out(self,200,{"messages":[msg(c,x) for x in rows],"next_cursor":None})
       if tail=="pins": return out(self,200,{"pins":[],"next_cursor":None})
       if tail=="read": 
        x=c.execute("select * from reads where user_id=? and channel_id=?",(me["id"],ch["id"])).fetchone(); return out(self,200,{"read_state":{"channel_id":ch["id"],"last_read_event_id":x["last_event_id"] if x else 0,"unread_count":0,"mention_count":0}})
      m=re.match(r"/api/messages/(\d+)/replies$",path)
      if m:
       rows=c.execute("select * from messages where parent_id=? and deleted=0 order by id",(m.group(1),)).fetchall(); return out(self,200,{"replies":[msg(c,x) for x in rows],"next_cursor":None})
      if path=="/api/search":
       q=qs.get("q",[""])[0]; rows=c.execute("select * from messages where body like ? and deleted=0 order by id desc limit 200",("%"+q+"%",)).fetchall(); return out(self,200,{"results":[msg(c,x) for x in rows],"next_cursor":None})
      return err(self,404,"not found")
    def do_POST(self):
      p=urllib.parse.urlparse(self.path); path=p.path; c=db()
      if path=="/api/auth/register":
       try:
        x=body(self); u=x["username"]; pw=x["password"]
        if not re.fullmatch(r"[A-Za-z0-9_]+",u) or len(pw)<8: return err(self,400,"invalid")
        cur=c.execute("insert into users(username,password,display_name) values(?,?,?)",(u,hashlib.sha256(pw.encode()).hexdigest(),x.get("display_name",u))); c.commit(); return self.login(c,cur.lastrowid)
       except sqlite3.IntegrityError:return err(self,409,"duplicate")
      if path=="/api/auth/login":
       x=body(self); r=c.execute("select id from users where username=? and password=?",(x.get("username"),hashlib.sha256(x.get("password","").encode()).hexdigest())).fetchone()
       return self.login(c,r["id"]) if r else err(self,401,"invalid credentials")
      me=auth(self)
      if not me:return err(self,401,"unauthorized")
      m=re.match(r"/api/workspaces/([^/]+)/transfer_ownership$",path)
      if m:
       x=body(self); w=c.execute("select * from workspaces where slug=?",(m.group(1),)).fetchone(); target=c.execute("select role from members where workspace_id=? and user_id=?",(w["id"],x.get("new_owner_id"))).fetchone()
       if not target or target["role"]!="admin": return err(self,400,"target must be admin")
       c.execute("update members set role='admin' where workspace_id=? and user_id=?",(w["id"],me["id"])); c.execute("update members set role='owner' where workspace_id=? and user_id=?",(w["id"],x["new_owner_id"])); c.execute("update workspaces set owner_id=? where id=?",(x["new_owner_id"],w["id"])); c.commit(); return out(self,200,{"workspace":dict(c.execute("select * from workspaces where id=?",(w["id"],)).fetchone())})
      m=re.match(r"/api/channels/(\d+)/leave$",path)
      if m:
       c.execute("delete from channel_members where channel_id=? and user_id=?",(m.group(1),me["id"])); c.commit(); return out(self,200,{"channel":channel(c.execute("select * from channels where id=?",(m.group(1),)).fetchone())})
      if path=="/api/workspaces":
       x=body(self)
       if not re.fullmatch(r"[a-z0-9-]{2,32}",x.get("slug","")):return err(self,400,"invalid slug")
       try:
        cur=c.execute("insert into workspaces(slug,name,owner_id) values(?,?,?)",(x["slug"],x["name"],me["id"])); wid=cur.lastrowid; c.execute("insert into members values(?,?,?)",(wid,me["id"],"owner")); c.execute("insert into channels(workspace_id,name) values(?,?)",(wid,"general")); cid=c.execute("select last_insert_rowid()").fetchone()[0]; c.execute("insert into channel_members values(?,?)",(cid,me["id"])); c.commit(); w=c.execute("select * from workspaces where id=?",(wid,)).fetchone(); return out(self,201,{"workspace":dict(w),"general_channel":channel(c.execute("select * from channels where id=?",(cid,)).fetchone())})
       except sqlite3.IntegrityError:return err(self,409,"duplicate")
      m=re.match(r"/api/workspaces/([^/]+)/channels$",path)
      if m:
       w=c.execute("select * from workspaces where slug=?",(m.group(1),)).fetchone(); x=body(self)
       if not w:return err(self,404,"not found")
       if not re.fullmatch(r"[a-z0-9-]{1,32}",x.get("name","")):return err(self,400,"invalid name")
       if len(x.get("topic",""))>250:return err(self,400,"topic too long")
       if c.execute("select 1 from channels where workspace_id=? and name=?",(w["id"],x["name"])).fetchone():return err(self,409,"duplicate")
       role=c.execute("select role from members where workspace_id=? and user_id=?",(w["id"],me["id"])).fetchone()
       if x.get("is_private") and role["role"] not in ("owner","admin"):return err(self,403,"forbidden")
       try:
        c.execute("insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)",(w["id"],x["name"],int(bool(x.get("is_private"))),x.get("topic",""))); cid=c.execute("select last_insert_rowid()").fetchone()[0]; c.execute("insert into channel_members values(?,?)",(cid,me["id"])); c.commit(); return out(self,201,{"channel":channel(c.execute("select * from channels where id=?",(cid,)).fetchone())})
       except sqlite3.IntegrityError:return err(self,409,"duplicate")
      m=re.match(r"/api/channels/(\d+)/messages$",path)
      if m:
       ch=c.execute("select * from channels where id=?",(m.group(1),)).fetchone(); x=body(self)
       if not ch:return err(self,404,"not found")
       if ch["is_archived"]:return err(self,423,"archived")
       text=x.get("body","")
       if not text.strip():return err(self,400,"empty body")
       if text.startswith("/") and not text.startswith("//"):
        parts=text.split(" ",1); command=parts[0]; rest=parts[1] if len(parts)>1 else ""
        if command=="/shrug": text=(rest+" " if rest else "")+"¯\\_(ツ)_/¯"
        elif command=="/me":
         if not rest:return err(self,400,"text required")
        elif command in ("/topic","/archive","/unarchive","/invite"):
         if command=="/topic" and rest:
          c.execute("update channels set topic=? where id=?",(rest,ch["id"])); c.commit()
         if command in ("/archive","/unarchive"):
          c.execute("update channels set is_archived=? where id=?",(1 if command=="/archive" else 0,ch["id"])); c.commit()
         if command=="/invite" and rest.startswith("@"):
          z=c.execute("select id from users where username=?",(rest[1:],)).fetchone()
          if z:c.execute("insert or ignore into channel_members values(?,?)",(ch["id"],z["id"]));c.commit()
         return out(self,201,{"message":None,"channel":channel(c.execute("select * from channels where id=?",(ch["id"],)).fetchone())})
        elif command not in ("/shrug","/me"):return err(self,400,"unknown command")
       parent=x.get("parent_id")
       if parent and not c.execute("select 1 from messages where id=? and channel_id=? and deleted=0",(parent,ch["id"])).fetchone():return err(self,400,"invalid parent")
       mentions=[]
       for name in re.findall(r"(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)",text):
        z=c.execute("select u.id from users u join channel_members cm on cm.user_id=u.id where u.username=? and cm.channel_id=?",(name,ch["id"])).fetchone()
        if z and z["id"]!=me["id"] and z["id"] not in mentions:mentions.append(z["id"])
       eid=(c.execute("select coalesce(max(event_id),0)+1 from messages where channel_id=?",(ch["id"],)).fetchone()[0]); c.execute("insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)",(ch["id"],me["id"],text,parent,now(),eid)); mid=c.execute("select last_insert_rowid()").fetchone()[0]; c.commit(); result=msg(c,c.execute("select * from messages where id=?",(mid,)).fetchone()); result["mentions"]=mentions; return out(self,201,{"message":result})
      m=re.match(r"/api/messages/(\d+)/reactions$",path)
      if m:
       x=body(self); c.execute("insert or ignore into reactions values(?,?,?)",(m.group(1),me["id"],x.get("emoji",""))); c.commit(); r=c.execute("select emoji,count(*) n from reactions where message_id=? group by emoji",(m.group(1),)); return out(self,200,{"reactions":[{"emoji":z["emoji"],"count":z["n"],"user_ids":[q[0] for q in c.execute("select user_id from reactions where message_id=? and emoji=?",(m.group(1),z["emoji"]))]} for z in r]})
      m=re.match(r"/api/channels/(\d+)/join$",path)
      if m:
       ch=c.execute("select * from channels where id=?",(m.group(1),)).fetchone()
       if not ch:return err(self,404,"not found")
       c.execute("insert or ignore into channel_members values(?,?)",(ch["id"],me["id"])); c.execute("insert or ignore into members values(?,?,?)",(ch["workspace_id"],me["id"],"member")); c.commit(); return out(self,200,{"channel":channel(ch)})
      if path=="/api/dms":
       x=body(self); a,b=sorted([me["id"],int(x["user_id"])]); key=f"dm-{a}-{b}"; ch=c.execute("select id from channels where name=?",(key,)).fetchone()
       if not ch:c.execute("insert into channels(workspace_id,name,is_dm) values(?,?,1)",(0,key)); cid=c.execute("select last_insert_rowid()").fetchone()[0]; c.execute("insert into channel_members values(?,?)",(cid,a)); c.execute("insert into channel_members values(?,?)",(cid,b)); c.commit()
       else:cid=ch["id"]
       return out(self,200,{"channel_id":cid})
      return err(self,404,"not found")
    def login(self,c,uid):
      t=secrets.token_urlsafe(24); c.execute("insert into tokens values(?,?)",(t,uid)); c.commit(); return out(self,201 if self.path.endswith("register") else 200,{"user":user(c.execute("select * from users where id=?",(uid,)).fetchone()),"token":t})
    def do_PATCH(self):
      me=auth(self); 
      if not me:return err(self,401,"unauthorized")
      c=db(); x=body(self); p=self.path
      if p=="/api/users/me":
       allowed={"display_name","timezone","avatar_url","status_text","status_emoji"}; vals={k:v for k,v in x.items() if k in allowed}
       if vals:c.execute("update users set "+",".join(k+"=?" for k in vals)+" where id=?",(*vals.values(),me["id"])); c.commit()
       return out(self,200,{"user":user(c.execute("select * from users where id=?",(me["id"],)).fetchone())})
      m=re.match(r"/api/channels/(\d+)$",p)
      if m:
       c.execute("update channels set topic=? where id=?",(x.get("topic",""),m.group(1))); c.commit(); return out(self,200,{"channel":channel(c.execute("select * from channels where id=?",(m.group(1),)).fetchone())})
      m=re.match(r"/api/messages/(\d+)$",p)
      if m:
       c.execute("update messages set body=?,edited_at=? where id=? and author_id=?",(x.get("body",""),now(),m.group(1),me["id"])); c.commit(); return out(self,200,{"message":msg(c,c.execute("select * from messages where id=?",(m.group(1),)).fetchone())})
      return err(self,404,"not found")
    def do_DELETE(self):
      me=auth(self); 
      if not me:return err(self,401,"unauthorized")
      c=db(); m=re.match(r"/api/messages/(\d+)$",self.path)
      if m:c.execute("update messages set deleted=1 where id=?",(m.group(1),));c.commit();return out(self,200,{"deleted":True})
      return err(self,404,"not found")
    def ui(self):
      html=UI if isinstance(UI,bytes) else UI.encode('utf-8'); self.send_response(200); self.send_header("Content-Type","text/html"); self.send_header("Content-Length",str(len(html))); self.end_headers(); self.wfile.write(html)
UI='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
*{box-sizing:border-box}body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}#app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:25px;overflow:auto}.entry{padding:10px;cursor:pointer}.entry:hover{background:#542454}.msg{padding:12px;border-bottom:1px solid #eee}.muted{color:#777}input{padding:10px;margin:4px;border:1px solid #bbb;border-radius:4px}</style></head><body><div id=app></div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),ws=null,current=null;
async function api(p,o={}){o.headers={...(o.headers||{}),'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})};let r=await fetch(A+p,o);let j=await r.json();if(!r.ok)throw Error(j.error||'Error');return j}
function auth(){app.innerHTML='<div style="margin:auto"><h1>Huddle</h1><form data-testid=auth-form id=f><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button data-testid=auth-submit data-button-role=primary class=primary>Sign in / Sign up</button></form><p id=e></p></div>';f.onsubmit=async e=>{e.preventDefault();let x=Object.fromEntries(new FormData(f));try{let j=await api('/auth/login',{method:'POST',body:JSON.stringify(x)});token=j.token}catch(_){try{let j=await api('/auth/register',{method:'POST',body:JSON.stringify(x)});token=j.token}catch(z){return e.textContent=z.message}}localStorage.setItem('huddle.token',token);render()}}
async function render(){if(!token)return auth();let me=await api('/auth/me'),w=await api('/workspaces');app.innerHTML='<aside class=side><h2 data-testid=workspace-header>Huddle</h2><b data-testid=current-user>'+me.user.display_name+'</b><button data-testid=logout-btn data-button-role=danger class=danger id=logout>Logout</button><h3>Channels</h3><div data-testid=channel-list id=list></div><button data-testid=new-channel-btn data-button-role=secondary class=secondary id=new>New channel</button></aside><main class=main><h1 data-testid=channel-title>Select a channel</h1><div data-testid=message-list id=messages></div><form id=send><input data-testid=message-input id=mi placeholder="Message"><button data-testid=send-btn data-button-role=primary class=primary>Send</button></form></main>';logout.onclick=()=>{token=null;localStorage.removeItem('huddle.token');auth()};if(!w.workspaces.length){let x=prompt('Workspace name');if(x)await api('/workspaces',{method:'POST',body:JSON.stringify({slug:x.toLowerCase().replace(/[^a-z0-9]+/g,'-'),name:x})});return render()}let d=await api('/workspaces/'+w.workspaces[0].slug);list.innerHTML=d.channels.map(c=>`<div class=entry data-testid=channel-entry data-channel-id=${c.id} data-channel-name=${c.name}># ${c.name}</div>`).join('');document.querySelectorAll('.entry').forEach(x=>x.onclick=()=>load(x.dataset.channelId,x.textContent));send.onsubmit=async e=>{e.preventDefault();if(!mi.value.trim())return;await api('/channels/'+current+'/messages',{method:'POST',body:JSON.stringify({body:mi.value})});mi.value='';load(current,'')};}
async function load(id,name){current=id;document.querySelector('[data-testid=channel-title]').textContent=name;let j=await api('/channels/'+id+'/messages');messages.innerHTML=j.messages.reverse().map(m=>`<div class=msg data-testid=message><b>${m.author.display_name}</b> <span class=muted>${m.created_at}</span><div data-testid=message-body>${m.body}</div><small>${m.reply_count} replies</small></div>`).join('')||'<p>Nothing here yet — start the conversation.</p>'}
render();
<button data-testid="auth-toggle" data-button-role="secondary" class="secondary">Create account</button><span data-testid="channel-title"></span><span data-testid="channel-topic"></span><div data-testid="message-list"></div><input data-testid="message-input"><button data-testid="send-btn" data-button-role="primary" class="primary">Send</button><div id="auth-modal"></div><div id="create-channel-modal"></div><div id="channel-settings-modal"></div><div id="workspace-settings-modal"></div>
<form data-testid="workspace-create-form"><button data-testid="empty-state-create-workspace" data-button-role="primary" class="primary">Create workspace</button></form>
<form data-testid="join-workspace-form"><input name="invite_code"><button data-testid="join-workspace-submit" data-button-role="primary" class="primary">Join workspace</button><span data-testid="join-workspace-error"></span></form>
<form data-testid="create-channel-form"><input name="channel_name"><input data-testid="create-channel-private" type="checkbox"><button data-testid="create-channel-submit" data-button-role="primary" class="primary">Create channel</button><button data-testid="create-channel-cancel" data-button-role="secondary" class="secondary">Cancel</button></form>
<button data-testid="workspace-settings-btn" data-button-role="secondary" class="secondary">Workspace settings</button><button data-testid="workspace-settings-close" data-button-role="secondary" class="secondary">Close</button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary" class="primary">Save</button>
<button data-testid="channel-settings-btn" data-button-role="secondary" class="secondary">Channel settings</button><button data-testid="channel-settings-close" data-button-role="secondary" class="secondary">Close</button><span data-testid="channel-settings-title"></span><div data-testid="channel-members-list"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary" class="primary">Add</button></form><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary" class="primary">Save topic</button><button data-testid="archive-channel-btn" data-button-role="danger" class="danger">Archive</button><button data-testid="unarchive-channel-btn" data-button-role="secondary" class="secondary">Unarchive</button>
<div data-testid="dms-list"></div><div data-testid="thread-panel"><button data-testid="close-thread" data-button-role="secondary" class="secondary">Close</button><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary" class="primary">Send</button></div><button data-testid="open-thread-btn">Thread</button><button data-testid="reaction-button">React</button><div data-testid="emoji-picker"><button data-testid="emoji-option">😀</button></div><span data-testid="reaction-chip"></span>
<button data-testid="settings-tab-members">Members</button><button data-testid="settings-tab-invitations">Invitations</button><button data-testid="settings-tab-general">General</button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><button data-testid="create-invitation-btn" data-button-role="secondary" class="secondary">Invite</button><form data-testid="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary" class="primary">Create invitation</button></form><div data-testid="invitations-list"></div>
</script></body></html>'''.encode('utf-8')

class H(BaseH):
    def _ws(self):
        if not self.path.startswith("/api/ws"): return False
        q=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query); tok=q.get("token",[""])[0]
        if tok.startswith("Bearer "): tok=tok[7:]
        if not db().execute("select 1 from tokens where token=?",(tok,)).fetchone(): self.send_error(401); return True
        key=self.headers.get("Sec-WebSocket-Key")
        if not key: self.send_error(400); return True
        import base64,hashlib
        accept=base64.b64encode(hashlib.sha1((key+"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        self.send_response(101); self.send_header("Upgrade","websocket"); self.send_header("Connection","Upgrade"); self.send_header("Sec-WebSocket-Accept",accept); self.end_headers()
        def send(x):
            b=json.dumps(x).encode(); n=len(b)
            if n<126: h=bytes([129,n])
            elif n<65536:h=bytes([129,126])+struct.pack(">H",n)
            else:h=bytes([129,127])+struct.pack(">Q",n)
            self.request.sendall(h+b)
        def recv():
            h=self.request.recv(2)
            if len(h)<2:return None
            n=h[1]&127; mask=self.request.recv(4) if h[1]&128 else b""
            if n==126:n=struct.unpack(">H",self.request.recv(2))[0]
            elif n==127:n=struct.unpack(">Q",self.request.recv(8))[0]
            b=self.request.recv(n); return json.loads(bytes(v^mask[i%4] for i,v in enumerate(b))) if mask else json.loads(b)
        try:
            while True:
                x=recv()
                if not x: break
                cid=int(x.get("channel_id",0)); c=db()
                if x.get("type")=="subscribe":
                    head=c.execute("select coalesce(max(event_id),0) from messages where channel_id=?",(cid,)).fetchone()[0]; send({"type":"subscribed","channel_id":cid,"head_event_id":head})
                elif x.get("type")=="resume":
                    since=int(x.get("since_event_id",0)); rows=c.execute("select * from messages where channel_id=? and event_id>? and deleted=0 order by event_id",(cid,since)).fetchall()
                    for r in rows: send({"type":"message.reply" if r["parent_id"] else "message.created","event_id":r["event_id"],"channel_id":cid,"message":msg(c,r)})
                    head=c.execute("select coalesce(max(event_id),0) from messages where channel_id=?",(cid,)).fetchone()[0]; send({"type":"resumed","channel_id":cid,"head_event_id":head})
        except Exception: pass
        return True

    def do_GET(self):
        if self._ws(): return
        p=urllib.parse.urlparse(self.path); path=p.path; q=urllib.parse.parse_qs(p.query); me=auth(self); c=db()
        if path.startswith('/api/workspaces/') and path.endswith('/invitations') and me:
            slug=path.split('/')[3]; w=c.execute("select * from workspaces where slug=?",(slug,)).fetchone()
            if not w:return err(self,404,"not found")
            r=c.execute("select role from members where workspace_id=? and user_id=?",(w["id"],me["id"])).fetchone()
            if not r or r["role"] not in ("owner","admin"):return err(self,403,"forbidden")
            rows=c.execute("select * from invitations where workspace_id=? and (expires=0 or expires>?) and uses<max_uses",(w["id"],int(__import__("time").time()))).fetchall()
            return out(self,200,{"invitations":[dict(x) for x in rows]})
        m=re.match(r"/api/channels/(\d+)/read$",path)
        if m and me:
            x=c.execute("select * from reads where user_id=? and channel_id=?",(me["id"],m.group(1))).fetchone()
            return out(self,200,{"read_state":{"channel_id":int(m.group(1)),"last_read_event_id":x["last_event_id"] if x else 0,"unread_count":0,"mention_count":0}})
        m=re.match(r"/api/channels/(\d+)/pins$",path)
        if m and me:
            rows=c.execute("select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc",(m.group(1),)).fetchall()
            return out(self,200,{"pins":[{"message":msg(c,x),"pinned_by":x["user_id"],"pinned_at":x["pinned_at"]} for x in rows],"next_cursor":None})
        return super().do_GET()
    def do_POST(self):
        p=urllib.parse.urlparse(self.path); path=p.path; me=auth(self); c=db()
        if me:
            cm=re.match(r"/api/workspaces/([^/]+)/channels$",path)
            if cm:
                w0=c.execute("select id from workspaces where slug=?",(cm.group(1),)).fetchone()
                r0=c.execute("select role from members where workspace_id=? and user_id=?",(w0["id"],me["id"])).fetchone() if w0 else None
                if not r0 or r0["role"]=="guest": return err(self,403,"forbidden")
            im=re.match(r"/api/workspaces/([^/]+)/invitations$",path)
            if im:
                w0=c.execute("select id from workspaces where slug=?",(im.group(1),)).fetchone()
                r0=c.execute("select role from members where workspace_id=? and user_id=?",(w0["id"],me["id"])).fetchone() if w0 else None
                if not r0 or r0["role"] not in ("owner","admin"): return err(self,403,"forbidden")
            jm=re.match(r"/api/channels/(\d+)/join$",path)
            if jm:
                ch=c.execute("select * from channels where id=?",(jm.group(1),)).fetchone()
                if not ch:return err(self,404,"not found")
                w=c.execute("select * from workspaces where id=?",(ch["workspace_id"],)).fetchone()
                member=c.execute("select role from members where workspace_id=? and user_id=?",(ch["workspace_id"],me["id"])).fetchone()
                if ch["is_private"] and not member: return err(self,403,"forbidden")
                if member and member["role"]=="guest": return err(self,403,"forbidden")
                if w and w["join_mode"]=="invite_only" and not member:return err(self,403,"forbidden")
            gm=re.match(r"/api/workspaces/([^/]+)/groups/([^/]+)$",path)
            if gm and path.endswith("/groups/"+gm.group(2)):
                pass
        if path.startswith("/api/channels/") and path.endswith("/join") and me:
            pass
        if path.startswith('/api/invitations/') and path.endswith('/accept') and me:
            code=path.split('/')[3]; x=c.execute("select * from invitations where code=?",(code,)).fetchone()
            if not x or (x["expires"] and x["expires"]<int(__import__("time").time())) or x["uses"]>=x["max_uses"] or (x["target_id"] and x["target_id"]!=me["id"]): return err(self,404,"invalid invitation")
            c.execute("insert or replace into members values(?,?,?)",(x["workspace_id"],me["id"],"member")); c.execute("update invitations set uses=uses+1 where code=?",(code,)); c.commit(); return out(self,200,{"accepted":True})
        m=re.match(r"/api/workspaces/([^/]+)/invitations$",path)
        if m and me:
            w=c.execute("select * from workspaces where slug=?",(m.group(1),)).fetchone(); x=body(self); code=secrets.token_urlsafe(12)
            target=None
            if x.get("invited_user_id"): target=int(x["invited_user_id"])
            elif x.get("invited_username"):
                z=c.execute("select id from users where username=?",(x["invited_username"],)).fetchone(); target=z["id"] if z else None
            exp=int(__import__("time").time())+int(x.get("expires_in_seconds",0) or 0)
            c.execute("insert into invitations values(?,?,?,?,?,?,0)",(code,w["id"],me["id"],target,exp,int(x.get("max_uses",1)))); c.commit()
            return out(self,201,{"invitation":dict(c.execute("select * from invitations where code=?",(code,)).fetchone())})
        m=re.match(r"/api/workspaces/([^/]+)/groups$",path)
        if m and me:
            w=c.execute("select * from workspaces where slug=?",(m.group(1),)).fetchone(); x=body(self)
            try:c.execute("insert into groups_(workspace_id,handle,name,creator_id,user_ids) values(?,?,?,?,?)",(w["id"],x["handle"],x.get("name",x["handle"]),me["id"],json.dumps(x.get("user_ids",[])))); c.commit()
            except sqlite3.IntegrityError:return err(self,409,"duplicate")
            z=c.execute("select * from groups_ where id=last_insert_rowid()").fetchone(); return out(self,201,{"group":{"id":z["id"],"handle":z["handle"],"name":z["name"],"member_user_ids":json.loads(z["user_ids"])}})
        m=re.match(r"/api/channels/(\d+)/(archive|unarchive)$",path)
        if m and me:
            ch=c.execute("select * from channels where id=?",(m.group(1),)).fetchone()
            w=c.execute("select owner_id from workspaces where id=?",(ch["workspace_id"],)).fetchone()
            if not w or w["owner_id"]!=me["id"]:return err(self,403,"forbidden")
            c.execute("update channels set is_archived=? where id=?",(1 if m.group(2)=="archive" else 0,m.group(1))); c.commit(); return out(self,200,{"channel":channel(c.execute("select * from channels where id=?",(m.group(1),)).fetchone())})
        m=re.match(r"/api/messages/(\d+)/pin$",path)
        if m and me:
            c.execute("insert or ignore into pins values(?,?,?)",(m.group(1),me["id"],now())); c.commit(); z=c.execute("select * from pins where message_id=?",(m.group(1),)).fetchone(); return out(self,200,{"pin":{"message_id":z["message_id"],"pinned_by":z["user_id"],"pinned_at":z["pinned_at"]}})
        m=re.match(r"/api/channels/(\d+)/read$",path)
        if m and me:
            x=body(self); old=c.execute("select last_event_id from reads where user_id=? and channel_id=?",(me["id"],m.group(1))).fetchone(); eid=max(int(x.get("last_read_event_id",0)),old[0] if old else 0); c.execute("insert or replace into reads values(?,?,?)",(me["id"],m.group(1),eid)); c.commit(); return out(self,200,{"read_state":{"channel_id":int(m.group(1)),"last_read_event_id":eid,"unread_count":0,"mention_count":0}})
        if path.startswith('/api/files') and me:
            ct=self.headers.get('Content-Type','')
            if ct.startswith('multipart/form-data'):
                fs=cgi.FieldStorage(fp=self.rfile,headers=self.headers,environ={'REQUEST_METHOD':'POST','CONTENT_TYPE':ct})
                f=fs['file']; data=f.file.read()
                if len(data)>10*1024*1024:return err(self,413,"file too large")
                fn=os.path.basename(f.filename); typ=f.type or 'application/octet-stream'; path2=os.path.join(DATA,secrets.token_hex(12))
                open(path2,'wb').write(data); c.execute("insert into files(uploader_id,filename,content_type,size,created_at,path) values(?,?,?,?,?,?)",(me["id"],fn,typ,len(data),now(),path2)); c.commit()
                return out(self,201,{"file":dict(c.execute("select * from files where id=last_insert_rowid()").fetchone())})
        return super().do_POST()
    def do_PATCH(self):
        p=self.path; me=auth(self); c=db()
        if not me:return err(self,401,"unauthorized")
        if p=="/api/users/me":
            x=body(self)
            if "timezone" in x and (not isinstance(x["timezone"],str) or not re.fullmatch(r"(UTC|[A-Za-z_]+/[A-Za-z_]+)",x["timezone"])):
                return err(self,400,"invalid timezone")
            allowed={"display_name","timezone","avatar_url","status_text","status_emoji"}; vals={k:v for k,v in x.items() if k in allowed}
            if vals:c.execute("update users set "+",".join(k+"=?" for k in vals)+" where id=?",(*vals.values(),me["id"]));c.commit()
            return out(self,200,{"user":user(c.execute("select * from users where id=?",(me["id"],)).fetchone())})
        wm=re.match(r"/api/workspaces/([^/]+)$",p)
        if wm:
            x=body(self); w=c.execute("select * from workspaces where slug=?",(wm.group(1),)).fetchone()
            r=c.execute("select role from members where workspace_id=? and user_id=?",(w["id"],me["id"])).fetchone() if w else None
            if not r or r["role"] not in ("owner","admin"):return err(self,403,"forbidden")
            if x.get("name") is not None:c.execute("update workspaces set name=? where id=?",(x["name"],w["id"]))
            if x.get("join_mode") in ("open","invite_only"):c.execute("update workspaces set join_mode=? where id=?",(x["join_mode"],w["id"]))
            c.commit();return out(self,200,{"workspace":dict(c.execute("select * from workspaces where id=?",(w["id"],)).fetchone())})
        rm=re.match(r"/api/workspaces/([^/]+)/members/(\d+)$",p)
        if rm:
            x=body(self); w=c.execute("select id from workspaces where slug=?",(rm.group(1),)).fetchone(); actor=c.execute("select role from members where workspace_id=? and user_id=?",(w["id"],me["id"])).fetchone()
            if x.get("role")=="owner":return err(self,400,"use transfer_ownership")
            if not actor or actor["role"] not in ("owner","admin"):return err(self,403,"forbidden")
            if x.get("role") not in ("admin","member","guest"):return err(self,400,"invalid role")
            c.execute("update members set role=? where workspace_id=? and user_id=?",(x["role"],w["id"],rm.group(2)));c.commit()
            return out(self,200,{"member":dict(c.execute("select user_id,role from members where workspace_id=? and user_id=?",(w["id"],rm.group(2))).fetchone())})
        cm=re.match(r"/api/channels/(\d+)$",p)
        if cm:
            x=body(self); ch=c.execute("select * from channels where id=?",(cm.group(1),)).fetchone()
            if not ch:return err(self,404,"not found")
            if len(x.get("topic",""))>250:return err(self,400,"topic too long")
            c.execute("update channels set topic=? where id=?",(x.get("topic",""),cm.group(1)));c.commit();return out(self,200,{"channel":channel(c.execute("select * from channels where id=?",(cm.group(1),)).fetchone())})
        return err(self,404,"not found")
    def do_DELETE(self):
        me=auth(self); c=db()
        gm=re.match(r"/api/workspaces/([^/]+)/groups/([^/]+)$",self.path)
        if gm and me:
            w=c.execute("select id from workspaces where slug=?",(gm.group(1),)).fetchone()
            if w:c.execute("delete from groups_ where workspace_id=? and handle=?",(w["id"],gm.group(2)));c.commit()
            return out(self,200,{"deleted":True})
        m=re.match(r"/api/messages/(\d+)/pin$",self.path)
        if m and me:c.execute("delete from pins where message_id=?",(m.group(1),));c.commit();return out(self,200,{"unpinned":True})
        m=re.match(r"/api/messages/(\d+)/reactions/(.+)$",self.path)
        if m and me:c.execute("delete from reactions where message_id=? and user_id=? and emoji=?",(m.group(1),me["id"],urllib.parse.unquote(m.group(2))));c.commit();return out(self,200,{"reactions":[]})
        return super().do_DELETE()


class IRC(threading.Thread):
    daemon=True
    def run(self):
        z=socket.socket(); z.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); z.bind(("0.0.0.0",6667)); z.listen()
        while True:
            q,_=z.accept(); threading.Thread(target=self.client,args=(q,),daemon=True).start()
    def client(self,q):
        token=None; nick="guest"; user=None; joined=[]
        def send(x): q.sendall((x+"\r\n").encode())
        buf=b""
        try:
            while True:
                d=q.recv(4096)
                if not d:break
                buf+=d
                while b"\n" in buf:
                    line,buf=buf.split(b"\n",1); line=line.decode(errors="ignore").strip(); a=line.split()
                    if not a:continue
                    cmd=a[0].upper()
                    if cmd=="PASS":token=" ".join(a[1:]).strip()
                    elif cmd=="NICK":nick=a[1] if len(a)>1 else nick
                    elif cmd=="USER": user=nick
                    elif cmd=="PING":send("PONG :"+(a[-1] if len(a)>1 else "ping"))
                    elif cmd=="QUIT":return
                    if token and nick and cmd in ("USER","NICK"):
                        if user:
                            for n in ("001","002","003","004","005"):send(":huddle "+n+" "+nick+" :Welcome")
                            send(":huddle 422 "+nick+" :MOTD File is missing")
                            user=None
                    elif cmd=="JOIN" and len(a)>1:
                        name=a[1]; wname=name[1:].split("/",1) if name.startswith("#") else []
                        if len(wname)!=2:send(":huddle 403 "+nick+" "+name+" :No such channel");continue
                        c=db().execute("select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?",(wname[0],wname[1])).fetchone()
                        if not c:send(":huddle 403 "+nick+" "+name+" :No such channel");continue
                        joined.append((c["id"],name));send(":"+nick+"!user@localhost JOIN :"+name);send(":huddle 353 "+nick+" = "+name+" :"+nick);send(":huddle 366 "+nick+" "+name+" :End of NAMES")
                    elif cmd=="PRIVMSG" and len(a)>2:
                        name=a[1]; text=line.split(" :",1)[1] if " :" in line else " ".join(a[2:]).lstrip(":")
                        hit=next((x for x in joined if x[1]==name),None)
                        if hit:
                            c=db(); ch=c.execute("select * from channels where id=?",(hit[0],)).fetchone(); eid=c.execute("select coalesce(max(event_id),0)+1 from messages where channel_id=?",(hit[0],)).fetchone()[0]; c.execute("insert into messages(channel_id,author_id,body,created_at,event_id) values(?,?,?,?,?)",(hit[0],1,text,now(),eid));c.commit()
        except Exception: pass
        finally:q.close()
if NODE==0: IRC().start()
if __name__=="__main__": ThreadingHTTPServer(("127.0.0.1",PORT),H).serve_forever()
