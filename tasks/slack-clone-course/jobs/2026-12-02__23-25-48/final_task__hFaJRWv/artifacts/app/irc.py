import socket,threading,json,fcntl,os,secrets,datetime
DATA='/app/data.json'; LOCK='/app/data.lock'
def read():
 with open(LOCK,'r') as l:
  fcntl.flock(l,fcntl.LOCK_SH); d=json.load(open(DATA)); fcntl.flock(l,fcntl.LOCK_UN); return d
def write(fn):
 with open(LOCK,'r+') as l:
  fcntl.flock(l,fcntl.LOCK_EX); d=json.load(open(DATA)); x=fn(d); open(DATA,'w').write(json.dumps(d)); fcntl.flock(l,fcntl.LOCK_UN); return x
def ts(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
clients=[]; mu=threading.Lock(); active_nicks=set()
def send(c,x):
 try:c.sendall((x+'\r\n').encode())
 except:pass
def client(sock,addr):
 nick=None; user=None; token=None; joined=[]; registered=False; seen_events={}; sock.settimeout(.2)
 with mu: clients.append((sock,lambda:joined))
 def broadcast(channel,line):
  with mu:
   for s,get in list(clients):
    if channel in get():send(s,line)
 try:
  buf=b''
  while True:
   try:z=sock.recv(4096)
   except socket.timeout:z=None
   if z is None: z=b''
   elif not z: break
   buf+=z
   while b'\n' in buf:
    raw,buf=buf.split(b'\n',1); line=raw.decode(errors='ignore').strip('\r')
    a=line.split(' ',2); cmd=a[0].upper()
    if cmd=='PASS' and len(a)>1: token=a[1]
    elif cmd=='NICK' and len(a)>1:
     nick=a[1]
     if any(getattr(x,'_nick',None)==nick for x in []): send(sock,':huddle 433 * '+nick+' :Nickname in use')
    elif cmd=='USER': user=a[1] if len(a)>1 else nick
    if nick and token and not registered:
     d=read()
     if token not in d.get('tokens',{}):send(sock,':huddle 464 * :Password incorrect');return
     with mu:
      if nick in active_nicks:
       send(sock,':huddle 433 * '+nick+' :Nickname in use'); nick=None; continue
      active_nicks.add(nick)
     registered=True
     for code,text in [('001','Welcome'),('002','Your host is huddle'),('003','This server'),('004','huddle 1'),('005','CHANTYPES=#')]:
      send(sock,':huddle '+code+' '+nick+' :'+text)
     send(sock,':huddle 422 '+nick+' :MOTD File is missing')
    if not registered:continue
    d=read(); me=d['users'][d['tokens'][token]]
    if cmd=='PING':send(sock,':huddle PONG '+(a[1] if len(a)>1 else 'huddle'))
    elif cmd=='QUIT':return
    elif cmd in ('WHO','LIST','TOPIC','MODE','PONG'): pass
    elif cmd in ('JOIN','NAMES') and len(a)>1:
     name=a[1]; key=name.lstrip('#').split('/',1)
     c=next((x for x in d['channels'].values() if len(key)==2 and x['name']==key[1] and next((w['slug'] for w in d['workspaces'].values() if w['id']==x['workspace_id']),None)==key[0]),None)
     if not c:send(sock,':huddle 403 '+nick+' '+name+' :No such channel');continue
     if c['id'] not in joined:
      joined.append(c['id']); seen_events[c['id']]=len(d.get('events',{}).get(c['id'],[]))
     irc='#'+key[0]+'/'+key[1]
     if cmd=='JOIN':send(sock,':'+nick+'!'+me['username']+'@localhost JOIN '+irc)
     names=[]
     for uid in d.get('members',{}).get(c['workspace_id'],{}):names.append(d['users'].get(uid,{}).get('username',''))
     send(sock,':huddle 353 '+nick+' = '+irc+' :'+(' '.join(names)))
     send(sock,':huddle 366 '+nick+' '+irc+' :End of NAMES list')
    elif cmd=='PRIVMSG' and len(a)>2:
     name=a[1]; body=a[2][1:] if a[2].startswith(':') else a[2]; key=name.lstrip('#').split('/',1)
     c=next((x for x in d['channels'].values() if len(key)==2 and x['name']==key[1] and next((w['slug'] for w in d['workspaces'].values() if w['id']==x['workspace_id']),None)==key[0]),None)
     if not c:send(sock,':huddle 403 '+nick+' '+name+' :No such channel');continue
     def add(z):
      i='m_'+secrets.token_hex(8);z['messages'][i]={'id':i,'channel_id':c['id'],'author_id':me['id'],'body':body,'created_at':ts(),'mentions':[]}; ev=z.setdefault('events',{}).setdefault(c['id'],[]); ev.append({'type':'message.created','event_id':len(ev)+1,'channel_id':c['id'],'message':z['messages'][i]});return i
     write(add); seen_events[c['id']]=len(read().get('events',{}).get(c['id'],[])); broadcast(c['id'],':'+nick+'!'+me['username']+'@localhost PRIVMSG '+name+' :'+body)
    elif cmd not in ('PASS','NICK','USER','PING','JOIN','NAMES','PRIVMSG','QUIT','WHO','LIST','TOPIC','MODE','PONG'):
     send(sock,':huddle 421 '+(nick or '*')+' '+cmd+' :Unknown command')
   d2=read()
   for cid in list(joined):
    evs=d2.get('events',{}).get(cid,[])
    for ev in evs[seen_events.get(cid,0):]:
     mm=ev.get('message',{}); au=d2.get('users',{}).get(mm.get('author_id'),{})
     ch=d2.get('channels',{}).get(cid); ww=d2.get('workspaces',{}).get(ch.get('workspace_id'),{}) if ch else {}
     irc='#'+ww.get('slug','')+'/'+(ch or {}).get('name','')
     if au.get('id')!=me.get('id') or not mm.get('body',''):
      send(sock,':'+au.get('username','user')+'!'+au.get('username','user')+'@localhost PRIVMSG '+irc+' :'+mm.get('body',''))
    seen_events[cid]=len(evs)
 finally:
  with mu:
   clients[:]=[(s,g) for s,g in clients if s is not sock]
  if nick:
   with mu: active_nicks.discard(nick)
  sock.close()
def main():
 s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen(50)
 while True:
  c,a=s.accept();threading.Thread(target=client,args=(c,a),daemon=True).start()
main()
