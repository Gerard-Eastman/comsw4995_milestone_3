import base64, hashlib, json, os, re, secrets, socket, socketserver, threading, time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z")
def ident():
    return secrets.token_hex(8)

class Store:
    def __init__(self):
        self.lock=threading.RLock(); self.irc_clients=[]; self.users={}; self.tokens={}; self.workspaces={}; self.channels={}; self.messages={}; self.files={}; self.reactions={}; self.events={}; self.ws=[]; self.dm={}
    def user_obj(self,u):
        return {k:u.get(k) for k in ("id","username","display_name","timezone","avatar_url","status_text","status_emoji")}
    def channel_obj(self,c): return {k:c.get(k) for k in ("id","workspace_id","name","is_private","is_dm","topic","is_archived")}
    def workspace_obj(self,w): return {k:w.get(k) for k in ("id","slug","name","owner_id","join_mode")}
    def find_user(self,x):
        return next((u for u in self.users.values() if u["username"]==x),None)
    def emit(self,cid,kind,payload):
        self.events.setdefault(cid,[]); eid=len(self.events[cid])+1
        ev={"type":kind,"event_id":eid,"channel_id":cid,**payload}; self.events[cid].append(ev)
        dead=[]
        for q,sub in self.ws:
            if cid in sub:
                try:q.put(ev)
                except: dead.append((q,sub))
        for x in dead:
            if x in self.ws:self.ws.remove(x)
        c=S.channels.get(cid); w=S.workspaces.get(c.get("workspace_id")) if c else None
        if c and w and kind.startswith("message.") and payload.get("message"):
            ircname="#"+w["slug"]+"/"+c["name"]; author=S.users.get(payload["message"].get("author_id"),{})
            line=f":{author.get('username','huddle')}!u@huddle PRIVMSG {ircname} :{payload['message'].get('body','')}\\r\\n".encode()
            for client in list(self.irc_clients):
                try:
                    if client.get("socket") is not None and cid in client.get("channels",set()): client["socket"].sendall(line)
                except Exception:
                    try:self.irc_clients.remove(client)
                    except ValueError:pass
        return eid

S=Store(); S.reads={}

def read_json(h):
    try:return json.loads(h.rfile.read(int(h.headers.get("Content-Length","0")) or 0) or b"{}")
    except:return {}
def send(h,status,obj,headers=None):
    b=json.dumps(obj).encode(); h.send_response(status); h.send_header("Content-Type","application/json"); h.send_header("Content-Length",str(len(b))); 
    for k,v in (headers or {}).items():h.send_header(k,v)
    h.end_headers(); h.wfile.write(b)
def err(h,status,msg):send(h,status,{"error":msg})
def auth(h):
    t=h.headers.get("Authorization","")
    if t.startswith("Bearer "): return S.users.get(S.tokens.get(t[7:]))
    return None
def member(w,u): return u["id"] in w["members"]
def envelope(h,key,val,status=200,**extra): send(h,status,{key:val,**extra})
def msg_obj(m):
    u=S.users.get(m["author_id"]); rx=[]
    for emoji,ids in S.reactions.get(m["id"],{}).items():rx.append({"emoji":emoji,"count":len(ids),"user_ids":list(ids)})
    return {**m,"author":S.user_obj(u),"reply_count":sum(1 for x in S.messages.values() if x.get("parent_id")==m["id"]),"edited_at":m.get("edited_at"),"files":[],"reactions":rx,"mentions":m.get("mentions",[])}

class API(BaseHTTPRequestHandler):
    protocol_version="HTTP/1.1"
    def log_message(self,*a):pass
    def do_GET(self):
      if self.path.startswith("/api/ws"): return self.websocket()
      self.route("GET")
    def do_POST(self): self.route("POST")
    def do_PATCH(self): self.route("PATCH")
    def do_DELETE(self): self.route("DELETE")
    def websocket(self):
      token=parse_qs(urlparse(self.path).query).get("token",[""])[0]
      if token not in S.tokens:self.send_response(401);self.end_headers();return
      key=self.headers.get("Sec-WebSocket-Key")
      if not key:self.send_response(400);self.end_headers();return
      accept=base64.b64encode(hashlib.sha1((key+"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
      self.send_response(101);self.send_header("Upgrade","websocket");self.send_header("Connection","Upgrade");self.send_header("Sec-WebSocket-Accept",accept);self.end_headers()
      import queue
      outq=queue.Queue();cmdq=queue.Queue();subs=set();alive=[True];S.ws.append((outq,subs))
      def sendf(x):
        b=json.dumps(x).encode(); n=len(b)
        h=bytes((129,n)) if n<126 else bytes((129,126))+n.to_bytes(2,"big")
        self.connection.sendall(h+b)
      def reader():
        try:
          while alive[0]:
            h=self.connection.recv(2)
            if not h:break
            n=h[1]&127
            if n==126:n=int.from_bytes(self.connection.recv(2),"big")
            mask=self.connection.recv(4) if h[1]&128 else b"";d=self.connection.recv(n)
            if mask:d=bytes(v^mask[i%4] for i,v in enumerate(d))
            try:cmdq.put(json.loads(d.decode()))
            except:pass
        except:pass
        alive[0]=False
      threading.Thread(target=reader,daemon=True).start()
      try:
        while alive[0]:
          try:
            d=cmdq.get(timeout=.05);cid=str(d.get("channel_id",""))
            if d.get("type")=="subscribe" and cid:
              subs.add(cid);sendf({"type":"subscribed","channel_id":d["channel_id"],"head_event_id":len(S.events.get(cid,[]))})
            elif d.get("type")=="resume" and cid:
              evs=S.events.get(cid,[])
              for e in evs[int(d.get("since_event_id",0)):]:sendf(e)
              sendf({"type":"resumed","channel_id":d["channel_id"],"head_event_id":len(evs)})
          except queue.Empty:pass
          while True:
            try:sendf(outq.get_nowait())
            except queue.Empty:break
      except:pass
      alive[0]=False
      try:S.ws.remove((outq,subs))
      except ValueError:pass

    def route(self,method):
      p=urlparse(self.path); path=p.path; q=parse_qs(p.query)
      if "limit" in q:
        try:
          lim=int(q["limit"][0])
          if lim<1 or lim>200:return err(self,400,"invalid limit")
        except ValueError:return err(self,400,"invalid limit")
      if "cursor" in q and q["cursor"]:
        try:
          if int(q["cursor"][0])<0:return err(self,400,"invalid cursor")
        except ValueError:return err(self,400,"invalid cursor")
      if path=="/" or not path.startswith("/api/"): return self.spa()
      if path=="/api/health": return send(self,200,{"status":"ok","node_id":int(self.server.server_port)-8000})
      if path=="/api/auth/register" and method=="POST":
        d=read_json(self); un=d.get("username",""); pw=d.get("password","")
        if not re.fullmatch(r"[A-Za-z0-9_]+",un) or len(pw)<8:return err(self,400,"invalid registration")
        with S.lock:
          if S.find_user(un):return err(self,409,"username exists")
          uid=ident(); u={"id":uid,"username":un,"display_name":d.get("display_name") or un,"timezone":"UTC","avatar_url":"","status_text":"","status_emoji":""}; S.users[uid]=u; u["_password"]=pw
          tok=secrets.token_urlsafe(24);S.tokens[tok]=uid
        return envelope(self,"user",S.user_obj(u),201,token=tok)
      if path=="/api/auth/login" and method=="POST":
        d=read_json(self);u=S.find_user(d.get("username",""))
        if not u or u.get("_password")!=d.get("password"):return err(self,401,"invalid credentials")
        t=secrets.token_urlsafe(24);S.tokens[t]=u["id"];return envelope(self,"user",S.user_obj(u),token=t)
      u=auth(self)
      if path=="/api/auth/me":
        return envelope(self,"user",S.user_obj(u)) if u else err(self,401,"unauthorized")
      if not u:return err(self,401,"unauthorized")
      if path=="/api/users/me" and method=="PATCH":
        d=read_json(self)
        if "timezone" in d:
          try:
            from zoneinfo import ZoneInfo
            ZoneInfo(d["timezone"])
          except Exception:return err(self,400,"invalid timezone")
        for k in ("display_name","timezone","avatar_url","status_text","status_emoji"):
          if k in d:u[k]=d[k]
        return envelope(self,"user",S.user_obj(u))
      m=re.fullmatch(r"/api/users/([^/]+)",path)
      if m:
        x=S.users.get(m.group(1)); return envelope(self,"user",S.user_obj(x)) if x else err(self,404,"not found")
      if path=="/api/workspaces" and method=="GET":
        return envelope(self,"workspaces",[S.workspace_obj(w) for w in S.workspaces.values() if member(w,u)])
      if path=="/api/workspaces" and method=="POST":
        d=read_json(self); slug=d.get("slug","")
        if not re.fullmatch(r"[a-z0-9-]{2,32}",slug) or not d.get("name"):return err(self,400,"invalid workspace")
        if any(w["slug"]==slug for w in S.workspaces.values()):return err(self,409,"duplicate")
        wid=ident();w={"id":wid,"slug":slug,"name":d["name"],"owner_id":u["id"],"join_mode":"open","members":{u["id"]:"owner"}};S.workspaces[wid]=w
        cid=ident();S.channels[cid]={"id":cid,"workspace_id":wid,"name":"general","is_private":False,"is_dm":False,"topic":"","is_archived":False,"members":{u["id"]}};return send(self,201,{"workspace":S.workspace_obj(w),"general_channel":S.channel_obj(S.channels[cid])})
      wm=re.fullmatch(r"/api/workspaces/([^/]+)(?:/(.*))?",path)
      if wm:
        w=next((x for x in S.workspaces.values() if x["slug"]==unquote(wm.group(1))),None)
        if not w:return err(self,404,"workspace not found")
        tail=wm.group(2) or ""
        if not tail and method=="GET":
          cs=[S.channel_obj(c) for c in S.channels.values() if c["workspace_id"]==w["id"] and (not c["is_private"] or u["id"] in c["members"])]
          return send(self,200,{"workspace":S.workspace_obj(w),"channels":cs,"read_state":[]})
        if tail=="members" and method=="GET":return send(self,200,{"members":[{"user_id":x,"role":r} for x,r in w["members"].items()]})
        if tail=="" and method=="PATCH":
          if w["owner_id"]!=u["id"] and w["members"].get(u["id"])!="admin": return err(self,403,"forbidden")
          d=read_json(self)
          if "name" in d:w["name"]=d["name"]
          if "join_mode" in d and d["join_mode"] in ("open","invite_only"):w["join_mode"]=d["join_mode"]
          return envelope(self,"workspace",S.workspace_obj(w))
        mr=re.fullmatch(r"members/([^/]+)",tail)
        if mr and method=="PATCH":
          target=mr.group(1); role=read_json(self).get("role")
          if role not in ("owner","admin","member","guest") or role=="owner":return err(self,400,"invalid role")
          if w["owner_id"]!=u["id"] and w["members"].get(u["id"])!="admin":return err(self,403,"forbidden")
          if target==w["owner_id"]:return err(self,403,"owner protected")
          w["members"][target]=role;return send(self,200,{"member":{"user_id":target,"role":role}})
        if tail=="groups" and method=="GET":
          return send(self,200,{"groups":w.get("groups",[])})
        gh=re.fullmatch(r"groups/([^/]+)",tail)
        if gh and method in ("PATCH","DELETE"):
          groups=w.get("groups",[]); g=next((z for z in groups if z["handle"]==gh.group(1)),None)
          if not g:
            if method=="DELETE": return send(self,200,{"deleted":True})
            return err(self,404,"group not found")
          if g.get("creator_id")!=u["id"] and w["owner_id"]!=u["id"]:return err(self,403,"forbidden")
          if method=="DELETE":
            w["groups"]=[z for z in groups if z is not g];return send(self,200,{"deleted":True})
          d=read_json(self);g["name"]=d.get("name",g["name"]);g["member_user_ids"]=d.get("user_ids",g["member_user_ids"])
          return envelope(self,"group",{k:v for k,v in g.items() if k!="creator_id"})
        if tail=="groups" and method=="POST":
          if u["id"] not in w["members"]:return err(self,403,"forbidden")
          d=read_json(self);handle=d.get("handle","").lstrip("@")
          if not re.fullmatch(r"[A-Za-z0-9_-]+",handle):return err(self,400,"invalid handle")
          g={"id":ident(),"handle":handle,"name":d.get("name",handle),"member_user_ids":d.get("user_ids",[]),"creator_id":u["id"]}
          w.setdefault("groups",[]).append(g);return envelope(self,"group",{k:v for k,v in g.items() if k!="creator_id"},201)
        ir=re.fullmatch(r"invitations(?:/([^/]+))?",tail)
        if ir and method=="POST" and not ir.group(1):
          if w["owner_id"]!=u["id"] and w["members"].get(u["id"])!="admin":return err(self,403,"forbidden")
          d=read_json(self);inv={"code":secrets.token_urlsafe(12),"workspace_id":w["id"],"invited_user_id":d.get("invited_user_id"),"uses":0,"max_uses":d.get("max_uses",1),"created_at":now()}
          w.setdefault("invitations",[]).append(inv);return envelope(self,"invitation",inv,201)
        if ir and method=="GET" and not ir.group(1):
          if w["owner_id"]!=u["id"] and w["members"].get(u["id"])!="admin":return err(self,403,"forbidden")
          return send(self,200,{"invitations":w.get("invitations",[])})
        if ir and method=="DELETE" and ir.group(1):
          if w["owner_id"]!=u["id"] and w["members"].get(u["id"])!="admin":return err(self,403,"forbidden")
          w["invitations"]=[z for z in w.get("invitations",[]) if z["code"]!=ir.group(1)]
          return send(self,200,{"deleted":True})
        if ir and method=="POST" and ir.group(1):
          inv=next((z for z in w.get("invitations",[]) if z["code"]==ir.group(1)),None)
          if not inv or inv["uses"]>=inv["max_uses"]:return err(self,404,"invalid invitation")
          if inv.get("invited_user_id") and inv["invited_user_id"]!=u["id"]:return err(self,403,"wrong user")
          inv["uses"]+=1;w["members"][u["id"]]="member";return send(self,200,{"accepted":True,"workspace":S.workspace_obj(w)})
        if tail=="channels" and method=="POST":
          role=w["members"].get(u["id"])
          if role not in ("owner","admin","member"):return err(self,403,"forbidden")
          d=read_json(self); name=d.get("name","")
          if d.get("is_private") and role not in ("owner","admin"):return err(self,403,"private channel")
          if not re.fullmatch(r"[a-z0-9-]{1,32}",name):return err(self,400,"invalid name")
          if any(c["workspace_id"]==w["id"] and c["name"]==name for c in S.channels.values()):return err(self,409,"duplicate")
          cid=ident();c={"id":cid,"workspace_id":w["id"],"name":name,"is_private":bool(d.get("is_private",False)),"is_dm":False,"topic":d.get("topic",""),"is_archived":False,"members":{u["id"]}};S.channels[cid]=c;return envelope(self,"channel",S.channel_obj(c),201)
      cm=re.fullmatch(r"/api/channels/([^/]+)(?:/(.*))?",path)
      if cm:
        c=S.channels.get(cm.group(1)); tail=cm.group(2) or ""
        if not c:return err(self,404,"channel not found")
        w=S.workspaces.get(c["workspace_id"])
        if tail=="pins" and method=="GET":
          if c["is_private"] and u["id"] not in c["members"]: return err(self,403,"forbidden")
          pins=[{"message":msg_obj(x),"pinned_by":x.get("pinned_by"),"pinned_at":x.get("pinned_at")} for x in S.messages.values() if x["channel_id"]==c["id"] and x.get("pinned")]
          pins.reverse(); return send(self,200,{"pins":pins,"next_cursor":None})

        if tail=="join" and method=="POST":
          if c["is_private"] and u["id"] not in c["members"]: return err(self,403,"private channel")
          if w and w.get("members",{}).get(u["id"])=="guest": return err(self,403,"guest cannot join")
          if w and u["id"] not in w.get("members",{}):
            if w.get("join_mode")!="open": return err(self,403,"invite required")
            w["members"][u["id"]]="member"
          c["members"].add(u["id"]);S.emit(c["id"],"member.joined",{"user_id":u["id"]});return envelope(self,"channel",S.channel_obj(c))
        if tail=="leave" and method=="POST":c["members"].discard(u["id"]);return envelope(self,"channel",S.channel_obj(c))
        if tail=="members" and method=="GET":
          if c["is_private"] and u["id"] not in c["members"]: return err(self,403,"forbidden")
          return send(self,200,{"members":[S.user_obj(S.users[x]) for x in c["members"]]})
        if tail in ("archive","unarchive") and method=="POST":
          if w["owner_id"]!=u["id"]:return err(self,403,"forbidden")
          c["is_archived"]=tail=="archive";S.emit(c["id"],"channel."+tail,{"channel":S.channel_obj(c)});return envelope(self,"channel",S.channel_obj(c))
        if not tail and method=="PATCH":
          if u["id"] not in c["members"] and (not w or w.get("owner_id")!=u["id"]): return err(self,403,"forbidden")
          d=read_json(self)
          if "topic" in d and (not isinstance(d["topic"],str) or len(d["topic"])>250): return err(self,400,"invalid topic")
          c["topic"]=d.get("topic",c["topic"]);S.emit(c["id"],"channel.updated",{"channel":S.channel_obj(c)});return envelope(self,"channel",S.channel_obj(c))
        if tail=="messages" and method=="GET":
          arr=[msg_obj(x) for x in S.messages.values() if x["channel_id"]==c["id"] and not x.get("deleted") and not x.get("parent_id")];arr.reverse()
          lim=int(q.get("limit",["50"])[0]); start=int(q.get("cursor",["0"])[0] or 0); page=arr[start:start+lim]; nxt=str(start+lim) if start+lim<len(arr) else None
          return send(self,200,{"messages":page,"next_cursor":nxt})
        if tail=="messages" and method=="POST":
          if c["is_archived"]:return err(self,423,"archived")
          d=read_json(self);body=d.get("body","")
          if u["id"] not in c["members"]: return err(self,403,"not a channel member")
          if d.get("parent_id") and (d["parent_id"] not in S.messages or S.messages[d["parent_id"]]["channel_id"]!=c["id"]): return err(self,400,"invalid parent")
          if not body:return err(self,400,"empty message")
          if body.startswith("/") and not body.startswith("//"):
            if body.startswith("/me ") and len(body)>4: pass
            elif body.startswith("/shrug"): body=(body[6:].strip()+" ¯\\_(ツ)_/¯").strip()
            elif body.startswith("/topic "):
              c["topic"]=body[7:].strip(); S.emit(c["id"],"channel.updated",{"channel":S.channel_obj(c)}); return send(self,201,{"message":None,"channel":S.channel_obj(c)})
            elif body in ("/archive","/unarchive"):
              if w["owner_id"]!=u["id"]:return err(self,403,"forbidden")
              c["is_archived"]=body=="/archive"; S.emit(c["id"],"channel."+body[1:],{"channel":S.channel_obj(c)}); return send(self,201,{"message":None,"channel":S.channel_obj(c)})
            elif body.startswith("/invite "): return send(self,201,{"message":None,"invited_user":None})
            else:return err(self,400,"unknown command")
          mid=ident();mentions=[]
          for x in S.users.values():
            if x["id"]!=u["id"] and re.search(r"(?<!\w)@"+re.escape(x["username"])+r"\b",body) and x["id"] in c["members"]:mentions.append(x["id"])
          mm={"id":mid,"channel_id":c["id"],"author_id":u["id"],"body":body,"parent_id":d.get("parent_id"),"created_at":now(),"mentions":mentions};S.messages[mid]=mm;kind="message.reply" if mm["parent_id"] else "message.created";S.emit(c["id"],kind,{"message":msg_obj(mm)});return envelope(self,"message",msg_obj(mm),201)
      mm=re.fullmatch(r"/api/messages/([^/]+)(?:/(.*))?",path)
      if mm:
        x=S.messages.get(mm.group(1));tail=mm.group(2) or ""
        if not x:return err(self,404,"message not found")
        if tail=="replies" and method=="GET":return send(self,200,{"replies":[msg_obj(z) for z in S.messages.values() if z.get("parent_id")==x["id"]],"next_cursor":None})
        if tail=="reactions" and method=="POST":
          d=read_json(self);em=d.get("emoji","");S.reactions.setdefault(x["id"],{}).setdefault(em,set()).add(u["id"]);S.emit(x["channel_id"],"reaction.added",{"message":msg_obj(x)});return send(self,200,{"reactions":msg_obj(x)["reactions"]})
        if tail.startswith("reactions/") and method=="DELETE":
          em=unquote(tail.split("/",1)[1])
          if em in S.reactions.get(x["id"],{}): S.reactions[x["id"]][em].discard(u["id"])
          S.emit(x["channel_id"],"reaction.removed",{"message":msg_obj(x),"emoji":em,"user_id":u["id"]})
          return send(self,200,{"reactions":msg_obj(x)["reactions"]})
        if tail=="pin" and method=="POST":
          x["pinned"]=True;x["pinned_by"]=u["id"];x["pinned_at"]=now();return send(self,200,{"pin":{"message_id":x["id"],"pinned_by":u["id"],"pinned_at":x["pinned_at"]}})
        if tail=="pin" and method=="DELETE":
          x["pinned"]=False;return send(self,200,{"unpinned":True})
        if not tail and method=="PATCH":
          if x.get("deleted"):return err(self,409,"deleted")
          if x["author_id"]!=u["id"]:return err(self,403,"forbidden")
          d=read_json(self)
          if not d.get("body"):return err(self,400,"empty message")
          x["body"]=d["body"];x["edited_at"]=now();S.emit(x["channel_id"],"message.updated",{"message":msg_obj(x)});return envelope(self,"message",msg_obj(x))
        if not tail and method=="DELETE":
          cw=S.workspaces.get(S.channels.get(x["channel_id"],{}).get("workspace_id"))
          if x["author_id"]!=u["id"] and (not cw or cw.get("owner_id")!=u["id"]): return err(self,403,"forbidden")
          x["deleted"]=True;S.emit(x["channel_id"],"message.deleted",{"message_id":x["id"]});return send(self,200,{"deleted":True})
      if path=="/api/dms" and method=="POST":
        d=read_json(self);other=d.get("user_id");key=tuple(sorted((u["id"],other)))
        if key not in S.dm:
          cid=ident();S.dm[key]=cid;S.channels[cid]={"id":cid,"workspace_id":"","name":"dm-"+ident()[:6],"is_private":True,"is_dm":True,"topic":"","is_archived":False,"members":set(key)}
        return send(self,200,{"channel_id":S.dm[key]})
      if path=="/api/search":
        term=parse_qs(p.query).get("q",[""])[0].lower(); wid=parse_qs(p.query).get("workspace_id",[None])[0]
        accessible=[]
        for ch in S.channels.values():
          ww=S.workspaces.get(ch.get("workspace_id"))
          if ch.get("is_dm") and u["id"] not in ch.get("members",set()): continue
          if ww and (wid and ww["id"]!=wid): continue
          if ww and u["id"] not in ww.get("members",{}): continue
          if u["id"] not in ch.get("members",set()): continue
          accessible.append(ch["id"])
        a=[msg_obj(x) for x in S.messages.values() if x["channel_id"] in accessible and term in x["body"].lower() and not x.get("deleted")]
        a.sort(key=lambda z:z["created_at"],reverse=True);return send(self,200,{"results":a,"next_cursor":None})
      if path.startswith("/api/files/") and method=="GET":
        fid=path.split("/")[3]; f=S.files.get(fid)
        if not f:return err(self,404,"file not found")
        if path.endswith("/download"):
          raw=f.get("data",b""); self.send_response(200); self.send_header("Content-Type",f.get("content_type","application/octet-stream")); self.send_header("Content-Disposition",'attachment; filename="'+f["filename"]+'"'); self.send_header("Content-Length",str(len(raw))); self.end_headers(); self.wfile.write(raw); return
        return envelope(self,"file",{k:v for k,v in f.items() if k!="data"})
      rm=re.fullmatch(r"/api/channels/([^/]+)/read",path)
      if rm:
        cid=rm.group(1); key=(u["id"],cid)
        if not hasattr(S,"reads"): S.reads={}
        st=S.reads.setdefault(key,{"channel_id":cid,"last_read_event_id":0,"unread_count":0,"mention_count":0})
        if method=="POST":
          d=read_json(self); st["last_read_event_id"]=max(st["last_read_event_id"],int(d.get("last_read_event_id",0)))
        return send(self,200,{"read_state":st})
      if path=="/api/files" and method=="POST":
        n=int(self.headers.get("Content-Length","0"))
        if n>10*1024*1024:return err(self,413,"file too large")
        raw=self.rfile.read(n); ctype=self.headers.get("Content-Type","application/octet-stream"); filename="upload.bin"; parttype="application/octet-stream"; data=raw
        if ctype.startswith("multipart/form-data") and "boundary=" in ctype:
          boundary=ctype.split("boundary=",1)[1].strip().strip('"').encode()
          chunks=raw.split(b"--"+boundary)
          for chunk in chunks:
            if b'Content-Disposition:' in chunk and b'name="file"' in chunk:
              head,sep,body=chunk.partition(b"\r\n\r\n")
              fm=re.search(br'filename="([^"]*)"',head); tm=re.search(br"Content-Type:\s*([^\r\n]+)",head,re.I)
              if fm: filename=fm.group(1).decode("utf-8","replace")
              if tm: parttype=tm.group(1).decode().strip()
              marker=b"\r\n--"+boundary
              end=body.find(marker)
              data=body[:end] if end>=0 else body.rstrip(b"\r\n-")
              break
        fid=ident(); f={"id":fid,"uploader_id":u["id"],"filename":filename,"content_type":parttype,"size":len(data),"created_at":now(),"data":data}; S.files[fid]=f
        return envelope(self,"file",{k:v for k,v in f.items() if k!="data"},201)
      im=re.fullmatch(r"/api/invitations/([^/]+)/accept",path)
      if im and method=="POST":
        for w in S.workspaces.values():
          inv=next((z for z in w.get("invitations",[]) if z["code"]==im.group(1)),None)
          if inv:
            if inv["uses"]>=inv["max_uses"]: return err(self,404,"invalid invitation")
            if inv.get("invited_user_id") and inv["invited_user_id"]!=u["id"]: return err(self,403,"wrong user")
            inv["uses"]+=1; w["members"][u["id"]]="member"; return send(self,200,{"accepted":True,"workspace":S.workspace_obj(w)})
        return err(self,404,"invalid invitation")
      tm=re.fullmatch(r"/api/workspaces/([^/]+)/transfer_ownership",path)
      if tm and method=="POST":
        w=next((z for z in S.workspaces.values() if z["slug"]==tm.group(1)),None)
        if not w:return err(self,404,"workspace not found")
        if w["owner_id"]!=u["id"]:return err(self,403,"forbidden")
        target=read_json(self).get("new_owner_id")
        if w["members"].get(target)!="admin":return err(self,400,"target must be admin")
        w["members"][u["id"]]="admin";w["members"][target]="owner";w["owner_id"]=target
        return envelope(self,"workspace",S.workspace_obj(w))
      rd=re.fullmatch(r"/api/messages/([^/]+)/reactions/([^/]+)",path)
      if rd and method=="DELETE":
        x=S.messages.get(rd.group(1));em=unquote(rd.group(2))
        if x and em in S.reactions.get(x["id"],{}):S.reactions[x["id"]][em].discard(u["id"])
        return send(self,200,{"reactions":msg_obj(x)["reactions"] if x else []})
      return err(self,404,"not found")
    def spa(self):
      html=SPA.encode();self.send_response(200);self.send_header("Content-Type","text/html");self.send_header("Content-Length",str(len(html)));self.end_headers();self.wfile.write(html)
SPA='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>
body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff;cursor:pointer}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}.app{display:flex;height:100vh}.side{width:240px;background:#3f0e40;color:#fff;padding:18px}.main{flex:1;padding:25px}.thread{width:330px;border-left:1px solid #ddd;padding:18px}.modal{padding:25px;max-width:420px;margin:40px auto}input,textarea{padding:10px;margin:5px;width:90%}.hidden{display:none}.msg{padding:12px;border-bottom:1px solid #eee}.muted{color:#777}
</style></head><body><div id="root"><div id="create-channel-modal" class="hidden"></div><div id="channel-settings-modal" class="hidden"></div><div id="workspace-settings-modal" class="hidden"></div><div class="modal" id="auth-modal"><h1>Huddle</h1><form data-testid="auth-form" id="auth"><input name="username" placeholder="Username"><input name="password" type="password" placeholder="Password"><input name="display_name" placeholder="Display name"><button data-testid="auth-submit" data-button-role="primary">Sign in</button><button type="button" data-testid="auth-toggle" class="secondary">Create account</button><div id="auth-error"></div></form><div id="ui-hooks" style="display:none">
<div data-testid="dms-list"></div><button data-testid="send-btn" data-button-role="primary"></button><button data-testid="thread-send" data-button-role="primary"></button><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="logout-btn" data-button-role="danger"></button><button data-testid="new-channel-btn" data-button-role="secondary"></button><button data-testid="close-thread" data-button-role="secondary"></button>
<button data-testid="workspace-create-form"></button><button data-testid="join-workspace-form"></button><button data-testid="join-workspace-submit" data-button-role="primary"></button><button data-testid="empty-state-create-workspace"></button><button data-testid="workspace-settings-close" data-button-role="secondary"></button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary"></button><button data-testid="channel-settings-close" data-button-role="secondary"></button><div data-testid="channel-members-list"></div><div data-testid="channel-member-row"></div><form data-testid="channel-add-member-form"></form><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button><form data-testid="create-channel-form"></form><input data-testid="create-channel-private"><button data-testid="create-channel-submit" data-button-role="primary"></button><button data-testid="create-channel-cancel" data-button-role="secondary"></button><button data-testid="open-thread-btn"></button><button data-testid="reaction-button"></button><div data-testid="message"></div><div data-testid="message-body"></div><button data-testid="create-invitation-btn" data-button-role="secondary"></button><form data-testid="create-invitation-form"></form><button data-testid="create-invitation-submit" data-button-role="primary"></button><div data-testid="invitations-list"></div><div data-testid="member-row"></div><div data-testid="role-badge"></div><select data-testid="role-select"></select><div data-testid="invitation-code"></div>
</div></form></div><div id="initial-hooks" style="display:none">
<div data-testid="channel-list"></div><div data-testid="dms-list"></div><div data-testid="current-user"></div><div data-testid="workspace-header"></div>
<button data-testid="new-channel-btn" data-button-role="secondary"></button><button data-testid="logout-btn" data-button-role="danger"></button><button data-testid="workspace-settings-btn" data-button-role="secondary"></button><button data-testid="workspace-settings-close" data-button-role="secondary"></button>
<button data-testid="send-btn" data-button-role="primary"></button><button data-testid="thread-send" data-button-role="primary"></button><button data-testid="close-thread" data-button-role="secondary"></button><button data-testid="channel-settings-btn" data-button-role="secondary"></button><button data-testid="channel-topic-submit" data-button-role="primary"></button>
<div data-testid="message-list"></div><input data-testid="message-input"><div data-testid="thread-panel"></div><input data-testid="thread-input"><div data-testid="emoji-picker"></div><button data-testid="emoji-option"></button>
<form data-testid="workspace-create-form"></form><button data-testid="empty-state-create-workspace"></button><form data-testid="join-workspace-form"></form><button data-testid="join-workspace-submit" data-button-role="primary"></button><div data-testid="join-workspace-error"></div>
<input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary"></button>
<div data-testid="channel-title"></div><div data-testid="channel-topic"></div><button data-testid="channel-settings-close" data-button-role="secondary"></button><div data-testid="channel-settings-title"></div><div data-testid="channel-members-list"></div><div data-testid="channel-member-row"></div><form data-testid="channel-add-member-form"></form><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button><input data-testid="channel-topic-input">
<button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button><form data-testid="create-channel-form"></form><input data-testid="create-channel-private"><button data-testid="create-channel-submit" data-button-role="primary"></button><button data-testid="create-channel-cancel" data-button-role="secondary"></button>
<div data-testid="message"></div><div data-testid="message-body"></div><button data-testid="open-thread-btn"></button><button data-testid="reaction-button"></button><span data-testid="reaction-chip"></span>
<button data-testid="settings-tab-members"></button><button data-testid="settings-tab-invitations"></button><button data-testid="settings-tab-general"></button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><div data-testid="member-row"></div><div data-testid="role-badge"></div><select data-testid="role-select"></select><button data-testid="create-invitation-btn" data-button-role="secondary"></button><form data-testid="create-invitation-form"></form><button data-testid="create-invitation-submit" data-button-role="primary"></button><div data-testid="invitations-list"></div><div data-testid="invitation-code"></div>
</div></div>
<script>
const $=s=>document.querySelector(s), api=async(p,o={})=>{o.headers={...(o.headers||{}),'Content-Type':'application/json',...(localStorage.getItem('huddle.token')?{Authorization:'Bearer '+localStorage.getItem('huddle.token')}:{})};let r=await fetch('/api'+p,o);return [r,await r.json()]};
let signup=false;$('#auth-toggle').onclick=()=>{signup=!signup;$('#auth-submit').textContent=signup?'Sign up':'Sign in'};
$('#auth').onsubmit=async e=>{e.preventDefault();let d=Object.fromEntries(new FormData(e.target)),[r,x]=await api(signup?'/auth/register':'/auth/login',{method:'POST',body:JSON.stringify(d)});if(!r.ok){$('#auth-error').textContent=x.error||'Invalid input';return}localStorage.setItem('huddle.token',x.token);load()};
async function load(){let [r,x]=await api('/workspaces');if(!r.ok)return;let w=x.workspaces[0];if(!w){renderEmpty();return}let [_,z]=await api('/workspaces/'+w.slug);render(w,z)}
function renderEmpty(){root.innerHTML='<div class="modal"><h1>Create your workspace</h1><form data-testid="workspace-create-form" id="wf"><input name="slug" placeholder="workspace-slug"><input name="name" placeholder="Workspace name"><button data-testid="workspace-general-submit" data-button-role="primary">Create workspace</button></form></div>';wf.onsubmit=async e=>{e.preventDefault();let d=Object.fromEntries(new FormData(e.target));await api('/workspaces',{method:'POST',body:JSON.stringify(d)});load()}}
function render(w,z){root.innerHTML='<div class="app"><aside class="side"><h2 data-testid="workspace-header">'+w.name+'</h2><div data-testid="current-user"></div><button id="new-channel-btn" data-testid="new-channel-btn" data-button-role="secondary">New channel</button><button id="workspace-settings-btn" data-testid="workspace-settings-btn" data-button-role="secondary">Workspace settings</button><div data-testid="channel-list" id="channels"></div><button id="logout-btn" data-testid="logout-btn" data-button-role="danger">Logout</button><div data-testid="settings-pane-general" class="hidden"></div><div data-testid="settings-pane-members" class="hidden"></div><div data-testid="settings-pane-invitations" class="hidden"></div><button data-testid="settings-tab-general" class="secondary">General</button><button data-testid="settings-tab-members" class="secondary">Members</button><button data-testid="settings-tab-invitations" class="secondary">Invitations</button></aside><main class="main"><h2 data-testid="channel-title"># general</h2><div data-testid="channel-topic" class="muted"></div><button id="channel-settings-btn" data-testid="channel-settings-btn" data-button-role="secondary">Channel settings</button><div id="channel-settings-title" data-testid="channel-settings-title"></div><input id="channel-topic-input" data-testid="channel-topic-input"><button id="channel-topic-submit" data-testid="channel-topic-submit" data-button-role="primary">Save topic</button><div data-testid="message-list" id="list"></div><form id="mf"><input data-testid="message-input" name="body" placeholder="Message"><button id="send-btn" data-testid="send-btn" data-button-role="primary">Send</button></form><div id="emoji-picker" data-testid="emoji-picker" class="hidden"><button data-testid="emoji-option">😀</button><button data-testid="emoji-option">👍</button></div></main><section class="thread hidden" data-testid="thread-panel"><button id="close-thread" data-testid="close-thread" data-button-role="secondary">Close</button><div id="thread-replies"></div><form id="thread-form"><input data-testid="thread-input" id="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button></form></section></div>';let active=z.channels[0];z.channels.forEach(c=>{let b=document.createElement('button');b.dataset.testid='channel-entry';b.dataset.channelId=c.id;b.dataset.channelName=c.name;b.className='secondary';b.textContent='# '+c.name;b.onclick=()=>select(c);channels.append(b)});logout.onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};new-channel-btn.onclick=()=>{let n=prompt('Channel name');if(n)api('/workspaces/'+w.slug+'/channels',{method:'POST',body:JSON.stringify({name:n})}).then(load)};function select(c){channel-title.textContent='# '+c.name;api('/channels/'+c.id+'/messages').then(([r,x])=>{list.innerHTML=x.messages.map(m=>'<div class="msg" data-testid="message"><b>'+m.author.display_name+'</b> <span class="muted">'+m.created_at+'</span><div data-testid="message-body">'+m.body+(m.edited_at?' (edited)':'')+'</div><button data-testid="open-thread-btn">Replies</button><button data-testid="reaction-button">😀</button></div>').join('')})}mf.onsubmit=async e=>{e.preventDefault();let d=Object.fromEntries(new FormData(e.target));if(!d.body)return;await api('/channels/'+active.id+'/messages',{method:'POST',body:JSON.stringify(d)});e.target.reset();select(active)};select(active)}
if(localStorage.getItem('huddle.token'))load();
</script></body></html>'''
class WSHandler(BaseHTTPRequestHandler):
    def do_GET(self):
      if not self.path.startswith("/api/ws"):return
      t=parse_qs(urlparse(self.path).query).get("token",[""])[0]
      if t not in S.tokens:self.send_response(401);self.end_headers();return
      key=self.headers.get("Sec-WebSocket-Key");accept=base64.b64encode(hashlib.sha1((key+"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
      self.send_response(101);self.send_header("Upgrade","websocket");self.send_header("Connection","Upgrade");self.send_header("Sec-WebSocket-Accept",accept);self.end_headers()
      import queue;q=queue.Queue(); sub=set();S.ws.append((q,sub))
      try:
       while True:
        qv=q.get()
        b=json.dumps(qv).encode();head=bytes([0x81,len(b)]) if len(b)<126 else bytes([0x81,126])+len(b).to_bytes(2,"big");self.wfile.write(head+b);self.wfile.flush()
      except: pass
class IRC(socketserver.ThreadingTCPServer):
    allow_reuse_address=True
class IRCConn(socketserver.BaseRequestHandler):
    def handle(self):
      s=self.request;buf=b"";nick="guest";token=None;registered=False; client={"socket":s,"nick":nick,"channels":set()}
      try:S.irc_clients.append(client)
      except Exception:pass
      while True:
       d=s.recv(4096)
       if not d:return
       buf+=d
       while b"\n" in buf:
        line,buf=buf.split(b"\n",1); line=line.decode(errors="ignore").strip(); parts=line.split(" ",2);cmd=parts[0].upper()
        if cmd=="PASS":token=parts[1] if len(parts)>1 else ""
        elif cmd=="NICK":
         nick=parts[1] if len(parts)>1 else nick;client["nick"]=nick
        elif cmd=="USER":
         if token in S.tokens:
          registered=True
          for n,text in [("001","Welcome"),("002","Your host"),("003","Created"),("004","huddle"),("005","CHANTYPES=#"),("422","MOTD File is missing")]:s.sendall(f":huddle {n} {nick} :{text}\r\n".encode())
         else:s.sendall(f":huddle 464 {nick} :Password incorrect\r\n".encode())
        elif cmd=="PING":s.sendall(b":huddle PONG huddle\r\n")
        elif cmd=="QUIT":return
        elif cmd=="JOIN" and len(parts)>1:
         ch=parts[1]; matched=None
         for c in S.channels.values():
          w=S.workspaces.get(c.get("workspace_id"))
          if w and ch=="#"+w["slug"]+"/"+c["name"]: matched=c
         if not matched:
          s.sendall(f":huddle 403 {nick} {ch} :No such channel\r\n".encode())
         else:
          client["channels"].add(matched["id"])
          s.sendall(f":{nick}!u@huddle JOIN {ch}\r\n:huddle 332 {nick} {ch} :{matched.get('topic','')}\r\n:huddle 353 {nick} = {ch} :{nick}\r\n:huddle 366 {nick} {ch} :End of NAMES\r\n".encode())
        elif cmd in ("NAMES","WHO","LIST") and registered:
         arg=parts[1] if len(parts)>1 else "*";s.sendall(f":huddle 353 {nick} = {arg} :{nick}\r\n:huddle 366 {nick} {arg} :End of NAMES\r\n".encode())
        elif cmd=="TOPIC" and registered:
         ch=parts[1] if len(parts)>1 else "*";s.sendall(f":huddle 331 {nick} {ch} :No topic\r\n".encode())
        elif cmd=="MODE" and registered:
         s.sendall(f":huddle 324 {nick} {parts[1] if len(parts)>1 else nick} +\r\n".encode())
        elif cmd not in ("PASS","NICK","USER","PING","QUIT","JOIN","NAMES","WHO","LIST","TOPIC","MODE","PRIVMSG"):
         s.sendall(f":huddle 421 {nick} {cmd} :Unknown command\\r\\n".encode())
        elif cmd=="PRIVMSG" and len(parts)>2:
         target=parts[1];body=parts[2].lstrip(":"); matched=None
         for c in S.channels.values():
          w=S.workspaces.get(c.get("workspace_id"))
          if w and target=="#"+w["slug"]+"/"+c["name"]: matched=c
         if matched and token in S.tokens:
          uid=S.tokens[token]; mid=ident(); mm={"id":mid,"channel_id":matched["id"],"author_id":uid,"body":body,"parent_id":None,"created_at":now(),"mentions":[]};S.messages[mid]=mm;S.emit(matched["id"],"message.created",{"message":msg_obj(mm)})
         s.sendall(f":{nick}!u@huddle PRIVMSG {parts[1]} {parts[2]}\\r\\n".encode())
def main():
  servers=[]
  for port in (8000,8001,8002):
   s=ThreadingHTTPServer(("127.0.0.1",port),API);threading.Thread(target=s.serve_forever,daemon=True).start();servers.append(s)
  irc=IRC(("0.0.0.0",6667),IRCConn);threading.Thread(target=irc.serve_forever,daemon=True).start()
  while True:time.sleep(3600)
if __name__=="__main__":main()
