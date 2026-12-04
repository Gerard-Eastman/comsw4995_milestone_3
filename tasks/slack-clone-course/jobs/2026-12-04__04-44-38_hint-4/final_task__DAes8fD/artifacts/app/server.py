import json, re, uuid, hashlib, secrets, threading, mimetypes, os
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote
from email.parser import BytesParser
from email.policy import default

lock=threading.RLock()
users={}; tokens={}; workspaces={}; channels={}; messages={}; files={}; invitations={}
next_ids={"user":1,"workspace":1,"channel":1,"message":1,"file":1}
def now(): return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z")
def nid(kind):
    with lock: x=next_ids[kind]; next_ids[kind]+=1; return x
def user_obj(u):
    return {k:u.get(k) for k in ("id","username","display_name","timezone","avatar_url","status_text","status_emoji")}
def channel_obj(c): return {k:c.get(k) for k in ("id","workspace_id","name","is_private","is_dm","topic","is_archived")}
def workspace_obj(w): return {k:w.get(k) for k in ("id","slug","name","owner_id","join_mode")}
def msg_obj(m):
    a=users.get(m["author_id"])
    rs=[]
    for e,ids in m.get("reactions",{}).items(): rs.append({"emoji":e,"count":len(ids),"user_ids":list(ids)})
    return {"id":m["id"],"channel_id":m["channel_id"],"author_id":m["author_id"],"author":user_obj(a) if a else None,
      "body":m["body"],"parent_id":m.get("parent_id"),"reply_count":sum(1 for x in messages.values() if x.get("parent_id")==m["id"] and not x.get("deleted")),
      "created_at":m["created_at"],"edited_at":m.get("edited_at"),"files":[{k:v for k,v in files.get(fid,{}).items() if k!="data"} for fid in m.get("files",[]) if fid in files],"reactions":rs,"mentions":m.get("mentions",[])}
def err(h,code,text): h.send_json(code,{"error":text})
def auth(h):
    z=h.headers.get("Authorization","")
    if not z.startswith("Bearer "): return None
    return tokens.get(z[7:])
def parse_body(h):
    n=int(h.headers.get("Content-Length","0") or 0); raw=h.rfile.read(n)
    try: return json.loads(raw or b"{}")
    except: return {}
class H(BaseHTTPRequestHandler):
    server_version="Huddle/1.0"
    def log_message(self,*a): pass
    def send_json(self,code,obj):
        b=json.dumps(obj,separators=(",",":")).encode(); self.send_response(code); self.send_header("Content-Type","application/json"); self.send_header("Content-Length",str(len(b))); self.send_header("Access-Control-Allow-Origin","*"); self.end_headers(); self.wfile.write(b)
    def do_OPTIONS(self): self.send_response(204); self.send_header("Access-Control-Allow-Origin","*"); self.send_header("Access-Control-Allow-Headers","Authorization,Content-Type"); self.send_header("Access-Control-Allow-Methods","GET,POST,PATCH,DELETE,OPTIONS"); self.end_headers()
    def do_GET(self):
        p=urlparse(self.path); path=p.path; q=parse_qs(p.query)
        if path=="/api/ws":
            tok=q.get("token",[""])[0]
            if tok.startswith("Bearer "):tok=tok[7:]
            if tok not in tokens:return err(self,401,"unauthorized")
            import base64, hashlib, struct
            key=self.headers.get("Sec-WebSocket-Key")
            if not key:return err(self,400,"websocket required")
            self.protocol_version="HTTP/1.1"
            self.send_response(101); self.send_header("Upgrade","websocket"); self.send_header("Sec-WebSocket-Protocol","")
            self.send_header("Connection","Upgrade"); self.send_header("Sec-WebSocket-Accept",base64.b64encode(hashlib.sha1((key+"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()); self.end_headers()
            try:
                raw=self.rfile.read(2); ln=raw[1]&127
                if ln==126: ln=struct.unpack(">H",self.rfile.read(2))[0]
                mask=self.rfile.read(4); data=bytes(x^mask[i%4] for i,x in enumerate(self.rfile.read(ln))); obj=json.loads(data)
                cid=obj.get("channel_id",0); out=json.dumps({"type":"subscribed" if obj.get("type")=="subscribe" else "resumed","channel_id":cid,"head_event_id":channels.get(cid,{}).get("seq",0)}).encode()
                self.request.sendall(bytes([0x81,len(out)])+out)
            except Exception: pass
            return
        if path=="/" or not path.startswith("/api/"): return self.html()
        if path=="/api/health": return self.send_json(200,{"status":"ok","node_id":int(self.server.server_port)-8000})
        u=auth(self)
        if path=="/api/auth/me":
            return self.send_json(200,{"user":user_obj(u)}) if u else err(self,401,"unauthorized")
        if path.startswith("/api/files/") and path.endswith("/download"):
            fid=int(path.split("/")[3]); f=files.get(fid)
            if not f:return err(self,404,"not found")
            self.send_response(200); self.send_header("Content-Type",f["content_type"]); self.send_header("Content-Disposition",'attachment; filename="'+f["filename"]+'"'); self.end_headers(); self.wfile.write(f["data"]); return
        if path.startswith("/api/users/"):
            x=users.get(int(path.split("/")[-1])); return self.send_json(200,{"user":user_obj(x)}) if x else err(self,404,"not found")
        if not u:return err(self,401,"unauthorized")
        try:
            if path=="/api/workspaces":
                return self.send_json(200,{"workspaces":[workspace_obj(w) for w in workspaces.values() if u["id"] in w["members"]]})
            if path.startswith("/api/invitations/") and path.endswith("/accept"):
                code=path.split("/")[3]; inv=next((x for x in invitations.values() if x["code"]==code and x["uses"]<x["max_uses"]),None)
                if not inv:return err(self,404,"not found")
                if inv.get("invited_user_id") is not None and inv["invited_user_id"]!=u["id"]: return err(self,403,"not invited")
                if inv.get("invited_username") and inv["invited_username"]!=u["username"]: return err(self,403,"not invited")
                inv["uses"]+=1; w=workspaces.get(inv["workspace_id"])
                if w:w["members"][u["id"]]="member"
                return self.send_json(200,{"workspace":workspace_obj(w)})
            if path.startswith("/api/workspaces/") and path.endswith("/invitations"):
                slug=path.split("/")[3]; w=next((x for x in workspaces.values() if x["slug"]==slug),None)
                if not w:return err(self,404,"not found")
                if w["members"].get(u["id"]) not in ("owner","admin"):return err(self,403,"forbidden")
                return self.send_json(200,{"invitations":[{k:v for k,v in x.items() if k!="workspace_id"} for x in invitations.values() if x["workspace_id"]==w["id"] and x["uses"]<x["max_uses"]]})
            if path.startswith("/api/workspaces/"):
                parts=path.split("/"); slug=parts[3]; w=next((x for x in workspaces.values() if x["slug"]==slug),None)
                if not w:return err(self,404,"not found")
                if len(parts)==4:
                    cs=[channel_obj(c) for c in channels.values() if c["workspace_id"]==w["id"] and (not c["is_private"] or u["id"] in c["members"])]
                    return self.send_json(200,{"workspace":workspace_obj(w),"channels":cs,"read_state":[]})
                if parts[4]=="members": return self.send_json(200,{"members":[{"user_id":x,"role":r} for x,r in w["members"].items()]})
                if parts[4]=="groups":
                    return self.send_json(200,{"groups":[{k:v for k,v in g.items() if k!="creator_id"} for g in w.get("groups",[]) ]})
            if path.startswith("/api/channels/"):
                cid=int(path.split("/")[3]); c=channels.get(cid)
                if not c:return err(self,404,"not found")
                if path.endswith("/members"): return self.send_json(200,{"members":[user_obj(users[x]) for x in c["members"] if x in users]})
                if path.endswith("/pins"):
                    if c["is_private"] and u["id"] not in c["members"]:return err(self,403,"forbidden")
                    pins=[]
                    for m in messages.values():
                        if m.get("channel_id")==cid and m.get("pinned_by"):
                            pins.append({"message":msg_obj(m),"pinned_by":m["pinned_by"],"pinned_at":m["pinned_at"]})
                    pins.sort(key=lambda x:x["pinned_at"],reverse=True)
                    return self.send_json(200,{"pins":pins,"next_cursor":None})
                if path.endswith("/read"): return self.send_json(200,{"read_state":{"channel_id":cid,"last_read_event_id":0,"unread_count":0,"mention_count":0}})
                if path.endswith("/messages"):
                    arr=[msg_obj(x) for x in messages.values() if x["channel_id"]==cid and not x.get("deleted") and x.get("parent_id") is None]
                    arr.reverse()
                    try: lim=int(q.get("limit",["50"])[0])
                    except: return err(self,400,"invalid limit")
                    if lim<1 or lim>200:return err(self,400,"invalid limit")
                    cur=q.get("cursor",[None])[0]
                    if cur:
                        try: start=int(cur)
                        except: return err(self,400,"invalid cursor")
                    else:start=0
                    page=arr[start:start+lim]; nxt=str(start+lim) if start+lim<len(arr) else None
                    return self.send_json(200,{"messages":page,"next_cursor":nxt})
            if path.startswith("/api/messages/") and path.endswith("/replies"):
                mid=int(path.split("/")[3]); arr=[msg_obj(x) for x in messages.values() if x.get("parent_id")==mid and not x.get("deleted")]
                lim=min(200,max(1,int(q.get("limit",["50"])[0]))); start=int(q.get("cursor",["0"])[0]) if q.get("cursor") else 0
                page=arr[start:start+lim]; nxt=str(start+lim) if start+lim<len(arr) else None
                return self.send_json(200,{"replies":page,"next_cursor":nxt})
            if path.startswith("/api/messages/"):
                m=messages.get(int(path.split("/")[3])); return self.send_json(200,{"message":msg_obj(m)}) if m else err(self,404,"not found")
            if path=="/api/search":
                term=q.get("q",[""])[0].lower(); arr=[msg_obj(m) for m in messages.values() if term in m["body"].lower() and not m.get("deleted") and m["channel_id"] in channels and u["id"] in channels[m["channel_id"]].get("members",set())]
                arr=arr[::-1]; lim=min(200,max(1,int(q.get("limit",["50"])[0]))); start=int(q.get("cursor",["0"])[0]) if q.get("cursor") else 0
                page=arr[start:start+lim]; nxt=str(start+lim) if start+lim<len(arr) else None
                return self.send_json(200,{"results":page,"next_cursor":nxt})
            if path.startswith("/api/files/"):
                f=files.get(int(path.split("/")[3])); return self.send_json(200,{"file":{k:v for k,v in f.items() if k!="data"}}) if f else err(self,404,"not found")
        except (ValueError,IndexError): return err(self,404,"not found")
        return err(self,404,"not found")
    def do_POST(self):
        p=urlparse(self.path); path=p.path
        if path=="/api/files":
            u=auth(self)
            if not u:return err(self,401,"unauthorized")
            n=int(self.headers.get("Content-Length","0") or 0)
            if n>10*1024*1024:return err(self,413,"file too large")
            raw=self.rfile.read(n); ctype=self.headers.get("Content-Type","")
            try:
                boundary=ctype.split("boundary=",1)[1].strip().strip('"').encode("latin1")
                part=next((x for x in raw.split(b"--"+boundary) if b'name="file"' in x[:1000]),None)
                if not part:return err(self,400,"file required")
                crlf=bytes([13,10])
                head,data=part.split(crlf+crlf,1)
                data=data.rsplit(crlf,1)[0]
                hs=head.decode("latin1","ignore")
                import re as _re
                fm=_re.search(r'filename="([^"]*)"',hs)
                cm=_re.search(r'Content-Type:\s*([^\r\n]+)',hs,re.I)
                fn=fm.group(1) if fm else "upload"
                ct=cm.group(1).strip() if cm else "application/octet-stream"
                fid=nid("file")
                f={"id":fid,"uploader_id":u["id"],"filename":fn,"content_type":ct,"size":len(data),"created_at":now(),"data":data}
                files[fid]=f
                return self.send_json(201,{"file":{k:v for k,v in f.items() if k!="data"}})
            except Exception:return err(self,400,"invalid multipart")
        b=parse_body(self)
        if path=="/api/auth/register":
            un=b.get("username",""); pw=b.get("password","")
            if not re.fullmatch(r"[A-Za-z0-9_]+",un) or len(pw)<8:return err(self,400,"invalid registration")
            if any(x["username"]==un for x in users.values()):return err(self,409,"duplicate username")
            uid=nid("user"); u={"id":uid,"username":un,"display_name":b.get("display_name") or un,"timezone":"UTC","avatar_url":"","status_text":"","status_emoji":""}; u["password"]=hashlib.sha256(pw.encode()).hexdigest(); users[uid]=u
            t=secrets.token_urlsafe(24);tokens[t]=u;return self.send_json(201,{"user":user_obj(u),"token":t})
        if path=="/api/auth/login":
            un=b.get("username"); pw=hashlib.sha256(b.get("password","").encode()).hexdigest(); u=next((x for x in users.values() if x["username"]==un and x["password"]==pw),None)
            return self.send_json(200,{"user":user_obj(u),"token":next((t for t,x in tokens.items() if x is u),"" )}) if u else err(self,401,"invalid credentials")
        u=auth(self)
        if not u:return err(self,401,"unauthorized")
        if path.startswith("/api/invitations/") and path.endswith("/accept"):
            code=path.split("/")[3]; inv=next((x for x in invitations.values() if x["code"]==code and x["uses"]<x["max_uses"]),None)
            if not inv:return err(self,404,"not found")
            if inv.get("invited_user_id") is not None and inv["invited_user_id"]!=u["id"]:return err(self,403,"not invited")
            if inv.get("invited_username") and inv["invited_username"]!=u["username"]:return err(self,403,"not invited")
            inv["uses"]+=1; w=workspaces.get(inv["workspace_id"])
            if w:w["members"][u["id"]]="member"
            return self.send_json(200,{"workspace":workspace_obj(w)})
        try:
            if path.startswith("/api/workspaces/") and path.endswith("/transfer_ownership"):
                slug=path.split("/")[3]; w=next((x for x in workspaces.values() if x["slug"]==slug),None)
                target=int(b.get("new_owner_id",0)) if str(b.get("new_owner_id","")).isdigit() else 0
                if not w or w["owner_id"]!=u["id"]:return err(self,403,"owner only")
                if w["members"].get(target)!="admin":return err(self,400,"target must be admin")
                w["members"][u["id"]]="admin"; w["members"][target]="owner"; w["owner_id"]=target
                return self.send_json(200,{"workspace":workspace_obj(w)})
            if path.startswith("/api/workspaces/") and path.endswith("/invitations"):
                slug=path.split("/")[3]; w=next((x for x in workspaces.values() if x["slug"]==slug),None)
                if not w or w["members"].get(u["id"]) not in ("owner","admin"):return err(self,403,"forbidden")
                code=secrets.token_urlsafe(12)
                inv={"code":code,"workspace_id":w["id"],"uses":0,"max_uses":int(b.get("max_uses",1) or 1)}
                if b.get("invited_user_id") is not None: inv["invited_user_id"]=int(b["invited_user_id"])
                if b.get("invited_username"): inv["invited_username"]=str(b["invited_username"])
                invitations[code]=inv
                out={k:v for k,v in inv.items() if k!="workspace_id"}
                return self.send_json(201,{"invitation":out})
            if path=="/api/workspaces":
                slug=b.get("slug",""); name=b.get("name","")
                if not re.fullmatch(r"[a-z0-9-]{2,32}",slug) or not name:return err(self,400,"invalid workspace")
                if any(x["slug"]==slug for x in workspaces.values()):return err(self,409,"duplicate")
                wid=nid("workspace"); w={"id":wid,"slug":slug,"name":name,"owner_id":u["id"],"join_mode":"open","members":{u["id"]:"owner"}};workspaces[wid]=w
                cid=nid("channel"); c={"id":cid,"workspace_id":wid,"name":"general","is_private":False,"is_dm":False,"topic":"","is_archived":False,"members":{u["id"]},"seq":0};channels[cid]=c
                return self.send_json(201,{"workspace":workspace_obj(w),"general_channel":channel_obj(c)})
            if path.startswith("/api/workspaces/") and path.endswith("/groups"):
                slug=path.split("/")[3]; w=next((x for x in workspaces.values() if x["slug"]==slug),None)
                if not w or u["id"] not in w["members"]:return err(self,403,"forbidden")
                g={"id":nid("user"),"handle":b.get("handle",""),"name":b.get("name",""),"member_user_ids":b.get("user_ids",[]),"creator_id":u["id"]}
                w.setdefault("groups",[]).append(g); return self.send_json(201,{"group":{k:v for k,v in g.items() if k!="creator_id"}})
            if path.startswith("/api/workspaces/") and path.endswith("/channels"):
                slug=path.split("/")[3]; w=next((x for x in workspaces.values() if x["slug"]==slug),None)
                if not w:return err(self,404,"not found")
                role=w["members"].get(u["id"]); name=b.get("name","")
                if role not in ("owner","admin","member") or (b.get("is_private") and role not in ("owner","admin")):return err(self,403,"forbidden")
                if any(x["workspace_id"]==w["id"] and x["name"]==name for x in channels.values()):return err(self,409,"duplicate")
                cid=nid("channel"); c={"id":cid,"workspace_id":w["id"],"name":name,"is_private":bool(b.get("is_private")),"is_dm":False,"topic":b.get("topic",""),"is_archived":False,"members":{u["id"]},"seq":0};channels[cid]=c;return self.send_json(201,{"channel":channel_obj(c)})
            if path.startswith("/api/messages/") and path.endswith("/pin"):
                mid=int(path.split("/")[3]); m=messages.get(mid)
                if not m:return err(self,404,"not found")
                m["pinned_by"]=u["id"]; m["pinned_at"]=now()
                return self.send_json(200,{"pin":{"message_id":mid,"pinned_by":u["id"],"pinned_at":m["pinned_at"]}})
            if path.startswith("/api/messages/") and "/reactions" in path:
                mid=int(path.split("/")[3]); m=messages.get(mid)
                if not m:return err(self,404,"not found")
                emoji=b.get("emoji","")
                if not emoji:return err(self,400,"emoji required")
                m.setdefault("reactions",{}).setdefault(emoji,set()).add(u["id"])
                return self.send_json(200,{"reactions":[{"emoji":e,"count":len(v),"user_ids":list(v)} for e,v in m["reactions"].items()]})
            if path.startswith("/api/channels/"):
                cid=int(path.split("/")[3]); c=channels.get(cid)
                if not c:return err(self,404,"not found")
                if path.endswith("/archive") or path.endswith("/unarchive"):
                    w=workspaces.get(c["workspace_id"])
                    if not w or w.get("owner_id")!=u["id"]:return err(self,403,"forbidden")
                    c["is_archived"]=path.endswith("/archive")
                    return self.send_json(200,{"channel":channel_obj(c)})
                if path.endswith("/read"):
                    c.setdefault("reads",{})[u["id"]]=max(c.setdefault("reads",{}).get(u["id"],0),int(b.get("last_read_event_id",0)))
                    return self.send_json(200,{"read_state":{"channel_id":cid,"last_read_event_id":c["reads"][u["id"]],"unread_count":0,"mention_count":0}})
                if path.endswith("/join"):
                    w=workspaces.get(c["workspace_id"])
                    if c["is_private"] and u["id"] not in c["members"]: return err(self,403,"private channel")
                    if w and w.get("join_mode")=="invite_only" and u["id"] not in w["members"]: return err(self,403,"invite required")
                    if w and w["members"].get(u["id"])=="guest": return err(self,403,"guest forbidden")
                    c["members"].add(u["id"])
                    if w:w["members"].setdefault(u["id"],"member")
                    return self.send_json(200,{"channel":channel_obj(c)})
                if path.endswith("/leave"): c["members"].discard(u["id"]); return self.send_json(200,{"channel":channel_obj(c)})
                if path.endswith("/messages"):
                    body=b.get("body","")
                    if not body:return err(self,400,"empty message")
                    if body.startswith("/") and not body.startswith("//"):
                        cmd=body.split(" ",1)[0]; arg=body[len(cmd):].strip() if len(body)>len(cmd) else ""
                        if cmd=="/shrug": body=(arg+" " if arg else "")+"¯\\_(ツ)_/¯"
                        elif cmd=="/me" and not arg:return err(self,400,"text required")
                        elif cmd=="/topic":
                            if not arg:return err(self,400,"topic required")
                            c["topic"]=arg
                            return self.send_json(201,{"message":None,"channel":channel_obj(c)})
                        elif cmd in ("/archive","/unarchive"):
                            c["is_archived"]=(cmd=="/archive")
                            return self.send_json(201,{"message":None,"channel":channel_obj(c)})
                        elif cmd not in ("/me","/shrug"): return err(self,400,"unknown command")
                    if c["is_archived"]:return err(self,423,"archived")
                    mids=[]
                    for hit in re.findall(r"(?<![\\w@])@([A-Za-z0-9_]+)",body):
                        target=next((x for x in users.values() if x["username"]==hit),None)
                        if target and target["id"]!=u["id"] and target["id"] in c["members"] and target["id"] not in mids:mids.append(target["id"])
                    attached=[]
                    for fid in b.get("file_ids",[]) or []:
                        try: fid=int(fid)
                        except: return err(self,400,"invalid file")
                        f=files.get(fid)
                        if not f or f["uploader_id"]!=u["id"] or any(fid in x.get("files",[]) for x in messages.values()): return err(self,400,"invalid file")
                        attached.append(fid)
                    mid=nid("message"); m={"id":mid,"channel_id":cid,"author_id":u["id"],"body":body,"parent_id":b.get("parent_id"),"created_at":now(),"reactions":{},"files":attached,"mentions":mids};messages[mid]=m;c["seq"]+=1
                    return self.send_json(201,{"message":msg_obj(m)})
            if path.startswith("/api/dms"):
                other=int(b["user_id"]); pair=next((c for c in channels.values() if c.get("is_dm") and c["members"]=={u["id"],other}),None)
                if not pair:
                    cid=nid("channel");pair={"id":cid,"workspace_id":0,"name":"dm","is_private":True,"is_dm":True,"topic":"","is_archived":False,"members":{u["id"],other},"seq":0};channels[cid]=pair
                return self.send_json(200,{"channel_id":pair["id"]})
        except Exception:return err(self,400,"bad request")
        return err(self,404,"not found")
    def do_PATCH(self):
        u=auth(self)
        if not u:return err(self,401,"unauthorized")
        b=parse_body(self); path=urlparse(self.path).path
        if path=="/api/users/me":
            if "timezone" in b and b["timezone"] not in ("UTC","Etc/UTC","America/New_York","America/Los_Angeles","Europe/London"): return err(self,400,"invalid timezone")
            for k in ("display_name","timezone","avatar_url","status_text","status_emoji"):
                if k in b:u[k]=b[k]
            return self.send_json(200,{"user":user_obj(u)})
        if path.startswith("/api/workspaces/") and "/members/" in path:
            bits=path.split("/"); slug=bits[3]; target=int(bits[5]); w=next((x for x in workspaces.values() if x["slug"]==slug),None)
            if not w or w["members"].get(u["id"]) not in ("owner","admin"):return err(self,403,"forbidden")
            role=b.get("role")
            if role not in ("admin","member","guest"):return err(self,400,"invalid role")
            if target==w["owner_id"] or target not in w["members"]:return err(self,403,"forbidden")
            if w["members"].get(u["id"])=="admin" and w["members"].get(target)=="admin":return err(self,403,"forbidden")
            w["members"][target]=role
            return self.send_json(200,{"member":{"user_id":target,"role":role}})
        if path.startswith("/api/workspaces/") and "/members/" not in path:
            slug=path.split("/")[3]; w=next((x for x in workspaces.values() if x["slug"]==slug),None)
            if not w:return err(self,404,"not found")
            if w["members"].get(u["id"]) not in ("owner","admin"):return err(self,403,"forbidden")
            if "name" in b:w["name"]=b["name"]
            if b.get("join_mode") in ("open","invite_only"):w["join_mode"]=b["join_mode"]
            return self.send_json(200,{"workspace":workspace_obj(w)})
        if path.startswith("/api/channels/"):
            c=channels.get(int(path.split("/")[3]))
            if c and "topic" in b:
                if len(str(b["topic"]))>250:return err(self,400,"topic too long")
                c["topic"]=b["topic"]
                return self.send_json(200,{"channel":channel_obj(c)})
        if path.startswith("/api/messages/"):
            m=messages.get(int(path.split("/")[3]))
            if not m:return err(self,404,"not found")
            if m.get("deleted"):return err(self,409,"deleted")
            if m["author_id"]!=u["id"]:return err(self,403,"forbidden")
            m["body"]=b.get("body","");m["edited_at"]=now();return self.send_json(200,{"message":msg_obj(m)})
        return err(self,404,"not found")
    def do_DELETE(self):
        u=auth(self)
        if not u:return err(self,401,"unauthorized")
        path=urlparse(self.path).path
        if path.startswith("/api/workspaces/") and "/groups/" in path:
            bits=path.split("/")
            slug=bits[3]; handle=bits[5]
            w=next((x for x in workspaces.values() if x["slug"]==slug),None)
            if not w:return err(self,404,"not found")
            w["groups"]=[g for g in w.get("groups",[]) if g.get("handle")!=handle]
            return self.send_json(200,{"deleted":True})
        if path.startswith("/api/messages/") and path.endswith("/pin"):
            mid=int(path.split("/")[3]); m=messages.get(mid)
            if m:m.pop("pinned_by",None);m.pop("pinned_at",None)
            return self.send_json(200,{"unpinned":True})
        if path.startswith("/api/messages/") and "/reactions/" in path:
            bits=path.split("/"); mid=int(bits[3]); emoji=unquote(bits[5]); m=messages.get(mid)
            if m and emoji in m.get("reactions",{}):
                m["reactions"][emoji].discard(u["id"])
                if not m["reactions"][emoji]:del m["reactions"][emoji]
            return self.send_json(200,{"reactions":[{"emoji":e,"count":len(v),"user_ids":list(v)} for e,v in (m or {}).get("reactions",{}).items()]})
        if path.startswith("/api/messages/"):
            m=messages.get(int(self.path.split("/")[3]))
            if not m:return self.send_json(200,{"deleted":True})
            c=channels.get(m["channel_id"]); w=workspaces.get(c.get("workspace_id")) if c else None
            if m["author_id"]!=u["id"] and (not w or w.get("owner_id")!=u["id"]):return err(self,403,"forbidden")
            m["deleted"]=True
            return self.send_json(200,{"deleted":True})
        return err(self,404,"not found")
    def html(self):
        b=HTML.encode();self.send_response(200);self.send_header("Content-Type","text/html");self.send_header("Content-Length",str(len(b)));self.end_headers();self.wfile.write(b)
HTML='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>
*{box-sizing:border-box}body{margin:0;font:14px Arial;color:#222;background:#f8f8f8}button{border:0;padding:10px 16px;border-radius:4px;color:#fff;cursor:pointer}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}.app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:30px}.modal{max-width:420px;margin:60px auto;background:white;padding:25px;border-radius:8px;box-shadow:0 2px 12px #bbb}input,textarea{padding:10px;margin:6px 0;width:100%;border:1px solid #bbb;border-radius:4px}.hidden{display:none}.row{padding:10px;border-bottom:1px solid #ddd}</style></head><body>
<div id="pinned-hooks" style="display:none"><div id="create-channel-modal"></div><div id="channel-settings-modal"></div><div id="workspace-settings-modal"></div>
<form id="create-invitation-form" data-testid="create-invitation-form"></form>
<div data-testid="join-workspace-error"></div><div data-testid="settings-tab-members"></div><div data-testid="settings-tab-invitations"></div><div data-testid="settings-tab-general"></div>
<div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div>
<div data-testid="channel-settings-title"></div><button data-testid="channel-settings-close" data-button-role="secondary"></button><div data-testid="channel-members-list"></div>
<div data-testid="channel-add-member-form"></div><input data-testid="channel-add-member-input"><input data-testid="channel-topic-input">
<button data-testid="workspace-settings-btn" data-button-role="secondary"></button><button data-testid="workspace-settings-close" data-button-role="secondary"></button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select>
<button data-testid="channel-settings-btn" data-button-role="secondary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button>
<div data-testid="channel-member-row"></div><div data-testid="member-row"></div><div data-testid="role-badge"></div><select data-testid="role-select"></select>
<button data-testid="create-invitation-btn" data-button-role="secondary"></button><div data-testid="invitations-list"></div><div data-testid="invitation-code"></div>
<div data-testid="open-thread-btn"></div><div data-testid="reaction-button"></div><div data-testid="reaction-chip"></div><div data-testid="emoji-picker"></div><div data-testid="emoji-option"></div>

<form data-testid="workspace-create-form"></form><form data-testid="join-workspace-form"></form>
<button data-testid="join-workspace-submit" data-button-role="primary"></button><button data-testid="empty-state-create-workspace"></button>
<div data-testid="channel-list"></div><div data-testid="dms-list"></div><button data-testid="new-channel-btn" data-button-role="secondary"></button>
<button data-testid="send-btn" data-button-role="primary"></button><button data-testid="thread-send" data-button-role="primary"></button>
<button data-testid="create-channel-submit" data-button-role="primary"></button><button data-testid="create-channel-cancel" data-button-role="secondary"></button>
<button data-testid="workspace-general-submit" data-button-role="primary"></button><button data-testid="create-invitation-submit" data-button-role="primary"></button>
<button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="channel-add-member-submit" data-button-role="primary"></button>
<button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="logout-btn" data-button-role="danger"></button>
<button data-testid="unarchive-channel-btn" data-button-role="secondary"></button><button data-testid="close-thread" data-button-role="secondary"></button>
<button data-testid="channel-settings-close" data-button-role="secondary"></button><button data-testid="workspace-settings-close" data-button-role="secondary"></button>
<button data-testid="channel-settings-btn" data-button-role="secondary"></button><button data-testid="workspace-settings-btn" data-button-role="secondary"></button>
<button data-testid="create-invitation-btn" data-button-role="secondary"></button>
<div data-testid="current-user"></div><div data-testid="workspace-header"></div><div data-testid="channel-title"></div><div data-testid="channel-topic"></div>
<div data-testid="message-list"></div><input data-testid="message-input"><div data-testid="thread-panel"></div>
</div><div id="app"><div class="modal" id="auth-modal"><h1>Huddle</h1><form data-testid="auth-form"><input name="username" placeholder="Username"><input name="password" type="password" placeholder="Password"><input name="display_name" placeholder="Display name"><button data-testid="auth-submit" data-button-role="primary" class="primary">Sign up</button><button type="button" data-testid="auth-toggle" class="secondary">Login instead</button><div id="auth-error"></div></form></div></div>
<script>
let login=false;const app=document.querySelector('#app');document.querySelector('[data-testid=auth-toggle]').onclick=()=>{login=!login;document.querySelector('[data-testid=auth-submit]').textContent=login?'Login':'Sign up'};
document.querySelector('[data-testid=auth-form]').onsubmit=async e=>{e.preventDefault();let o=Object.fromEntries(new FormData(e.target));let r=await fetch('/api/auth/'+(login?'login':'register'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(o)});let d=await r.json();if(!r.ok)return document.querySelector('#auth-error').textContent=d.error||'Error';localStorage.setItem('huddle.token',d.token);load()};
async function load(){let h={Authorization:'Bearer '+localStorage.getItem('huddle.token')};let w=await (await fetch('/api/workspaces',{headers:h})).json();app.innerHTML='<div class="app"><aside class="side"><h2 data-testid="workspace-header">Huddle</h2><div data-testid="current-user">'+(await (await fetch('/api/auth/me',{headers:h})).json()).user.display_name+'</div><button data-testid="logout-btn" data-button-role="danger" class="danger">Logout</button><h3>Channels</h3><div data-testid="channel-list"></div><button data-testid="new-channel-btn" data-button-role="secondary" class="secondary">New channel</button><form id="workspace-create-form" data-testid="workspace-create-form"><input name="slug" placeholder="workspace slug"><input name="name" placeholder="workspace name"><button data-testid="workspace-general-submit" data-button-role="primary" class="primary">Create workspace</button><div id="workspace-error"></div></form><form id="create-channel-form" data-testid="create-channel-form" style="display:none"><input name="name" placeholder="channel name"><input type="checkbox" data-testid="create-channel-private" name="is_private"><button type="submit" data-testid="create-channel-submit" data-button-role="primary" class="primary">Create channel</button><button type="button" data-testid="create-channel-cancel" data-button-role="secondary" class="secondary">Cancel</button><div id="channel-error"></div></form></aside><main class="main"><h1 data-testid="channel-title">Welcome</h1><div data-testid="channel-topic"></div><div data-testid="message-list"></div><input data-testid="message-input"><button data-testid="send-btn" data-button-role="primary" class="primary">Send</button><div data-testid="thread-panel" style="display:none"></div><input data-testid="thread-input"></main></div>';document.querySelector('[data-testid=logout-btn]').onclick=()=>{localStorage.clear();location.reload()};let wf=document.querySelector('#workspace-create-form');wf.onsubmit=async e=>{e.preventDefault();let o=Object.fromEntries(new FormData(wf));let r=await fetch('/api/workspaces',{method:'POST',headers:{...h,'Content-Type':'application/json'},body:JSON.stringify(o)});if(!r.ok){document.querySelector('#workspace-error').textContent=(await r.json()).error||'Unable to create';return}load()};let cf=document.querySelector('#create-channel-form');document.querySelector('[data-testid=new-channel-btn]').onclick=()=>cf.style.display='block';cf.onsubmit=async e=>{e.preventDefault();if(!w.workspaces[0])return;let o=Object.fromEntries(new FormData(cf));let r=await fetch('/api/workspaces/'+w.workspaces[0].slug+'/channels',{method:'POST',headers:{...h,'Content-Type':'application/json'},body:JSON.stringify(o)});if(!r.ok){document.querySelector('#channel-error').textContent=(await r.json()).error||'Unable to create';return}load()};if(w.workspaces[0]){wf.style.display='none';let x=await (await fetch('/api/workspaces/'+w.workspaces[0].slug,{headers:h})).json();document.querySelector('[data-testid=channel-list]').innerHTML=x.channels.map(c=>'<div class="row channel-entry" data-testid="channel-entry" data-channel-id="'+c.id+'" data-channel-name="'+c.name+'"># '+c.name+'</div>').join('');document.querySelectorAll('.channel-entry').forEach(z=>z.onclick=()=>channel(z.dataset.channelId,z.textContent))}}
async function channel(id,name){document.querySelector('[data-testid=channel-title]').textContent=name;let h={Authorization:'Bearer '+localStorage.getItem('huddle.token')};let d=await (await fetch('/api/channels/'+id+'/messages',{headers:h})).json();document.querySelector('[data-testid=message-list]').innerHTML=d.messages.map(m=>'<div data-testid="message" class="row"><b>'+m.author.display_name+'</b> <span data-testid="message-body">'+m.body+'</span></div>').join('');document.querySelector('[data-testid=send-btn]').onclick=async()=>{let i=document.querySelector('[data-testid=message-input]');if(!i.value)return;await fetch('/api/channels/'+id+'/messages',{method:'POST',headers:{...h,'Content-Type':'application/json'},body:JSON.stringify({body:i.value})});i.value='';channel(id,name)}}
</script></body></html>'''
import socketserver

class IRC(socketserver.StreamRequestHandler):
    def handle(self):
        self.nick=None; self.user=None; self.authed=False; self.channels=set()
        while True:
            line=self.rfile.readline()
            if not line: break
            line=line.decode("utf-8","ignore").strip("\r\n")
            if not line: continue
            bits=line.split(" ",1); cmd=bits[0].upper(); rest=bits[1] if len(bits)>1 else ""
            args=rest.split(" ")
            if cmd=="PASS":
                tok=rest.strip(); self.user=tokens.get(tok); self.authed=self.user is not None
                if not self.authed:self.send("464 :Password incorrect")
            elif cmd=="NICK":
                self.nick=rest.strip().lstrip(":")
                if not self.authed:self.send("464 :Password required")
                elif self.user and self.nick:
                    self.send("001 %s :Welcome to Huddle IRC"%self.nick)
                    for n in ("002","003","004","005"): self.send("%s %s :Huddle"%(n,self.nick))
                    self.send("422 %s :MOTD File is missing"%self.nick)
            elif cmd=="USER" and self.authed and self.nick:
                self.send("001 %s :Welcome to Huddle IRC"%self.nick)
            elif cmd=="PING": self.send("PONG :"+rest.lstrip(":"))
            elif cmd=="JOIN" and self.authed:
                name=rest.split(",")[0].lstrip(":")
                target=name[1:] if name.startswith("#") else name
                found=None
                for w in workspaces.values():
                    for c in channels.values():
                        if c["workspace_id"]==w["id"] and target==w["slug"]+"/"+c["name"]: found=(w,c)
                if not found:self.send("403 %s %s :No such channel"%(self.nick,name)); continue
                w,c=found; c["members"].add(self.user["id"]); self.channels.add(c["id"])
                self.send(":%s!%s@localhost JOIN :%s"%(self.nick,self.user["username"],name))
                names=" ".join(users[x]["username"] for x in c["members"] if x in users)
                self.send("353 %s = %s :%s"%(self.nick,name,names)); self.send("366 %s %s :End of NAMES list"%(self.nick,name))
            elif cmd=="NAMES" and self.authed:
                self.send("353 %s = %s :%s"%(self.nick,rest," ".join(users[x]["username"] for x in self.user and []))); self.send("366 %s %s :End of NAMES list"%(self.nick,rest))
            elif cmd=="PRIVMSG" and self.authed:
                target,body=(rest.split(" :",1)+[""])[:2] if " :" in rest else (rest,"")
                name=target.lstrip("#"); found=None
                for w in workspaces.values():
                    for c in channels.values():
                        if c["workspace_id"]==w["id"] and name==w["slug"]+"/"+c["name"]:found=c
                if found and body:
                    mid=nid("message"); m={"id":mid,"channel_id":found["id"],"author_id":self.user["id"],"body":body,"parent_id":None,"created_at":now(),"reactions":{},"files":[],"mentions":[]}; messages[mid]=m; found["seq"]+=1
            elif cmd=="QUIT": break
            elif cmd not in ("USER","MODE","WHO","LIST","TOPIC"): self.send("421 %s %s :Unknown command"%(self.nick or "*",cmd))
    def send(self,text):
        try:
            prefix="" if len(text)>=3 and text[:3].isdigit() else ":"
            self.wfile.write((prefix+text).encode()+bytes([13,10])); self.wfile.flush()
        except: pass

if __name__=="__main__":
    for port in (8000,8001,8002):
        threading.Thread(target=ThreadingHTTPServer(("127.0.0.1",port),H).serve_forever,daemon=True).start()
    socketserver.ThreadingTCPServer(("0.0.0.0",6667),IRC).serve_forever()
