import socket,threading,sqlite3,time,os,fcntl
DB='/app/chat.db'; clients=[]; lock=threading.RLock(); irc_events=set()
def db():
 c=sqlite3.connect(DB,timeout=2,check_same_thread=False);c.row_factory=sqlite3.Row;return c
def one(s,a=()):
 c=db();r=c.execute(s,a).fetchone();c.close();return r
def all_(s,a=()):
 c=db();r=c.execute(s,a).fetchall();c.close();return r
def run(s,a=()):
 lockf=open('/app/chat.write.lock','a')
 try:
  fcntl.flock(lockf,fcntl.LOCK_EX)
  for i in range(20):
   c=db()
   try:
    r=c.execute(s,a);c.commit();x=r.lastrowid;c.close();return x
   except sqlite3.OperationalError as e:
    try:c.rollback();c.close()
    except:pass
    if 'locked' not in str(e).lower():raise
    time.sleep(.05*(i+1))
  raise RuntimeError('sqlite write locked')
 finally:
  fcntl.flock(lockf,fcntl.LOCK_UN);lockf.close()
def send(c,x):
 try:c.sock.sendall((x+'\r\n').encode())
 except:pass
def numeric(c,n,text):send(c,':huddle '+n+' '+(c.nick or '*')+' '+text)
def find_channel(name):
 if not name.startswith('#') or '/' not in name:return None
 slug,ch=name[1:].split('/',1)
 return one('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?',(slug,ch))
def broadcast(cid,line,skip=None):
 for c in list(clients):
  if cid in c.joined and c is not skip:send(c,line)
def client(sock):
 c=type('C',(),{})();c.sock=sock;c.nick=None;c.uid=None;c.passok=False;c.joined=set();clients.append(c);buf=b''
 try:
  while True:
   z=sock.recv(4096)
   if not z:break
   buf+=z
   while b'\n' in buf:
    raw,buf=buf.split(b'\n',1); line=raw.decode(errors='ignore').strip('\r ')
    if not line:continue
    parts=line.split(' ');cmd=parts[0].upper(); rest=line[len(parts[0]):].lstrip()
    if cmd=='PASS':
     tok=rest.lstrip(':').strip(); c.uid=one('SELECT user_id FROM tokens WHERE token=?',(tok,));c.passok=bool(c.uid)
     if not c.passok:numeric(c,'464',':Password incorrect')
    elif cmd=='NICK':
     nick=rest.lstrip(':').strip()
     if any(x.nick==nick for x in clients if x is not c):numeric(c,'433',nick+' :Nickname is already in use')
     else:c.nick=nick
    elif cmd=='USER':
     if c.passok and c.nick and not getattr(c,'registered',False):
      c.registered=True
      for n,t in [('001',':Welcome to Huddle'),('002',':Your host is huddle'),('003',':This server was created today'),('004',':huddle 1.0 oiwsz biklmnop'),('005',':CHANTYPES=# NETWORK=huddle'),('422',':MOTD File is missing')]:numeric(c,n,t)
    elif cmd=='PING':send(c,':huddle PONG '+(rest or 'huddle'))
    elif cmd in ('JOIN','NAMES'):
     names=rest.split(',')[0];ch=find_channel(names)
     if not ch:numeric(c,'403',names+' :No such channel');continue
     c.joined.add(ch['id']); prefix=(c.nick or '*')+'!user@localhost'
     if cmd=='JOIN':broadcast(ch['id'],':'+prefix+' JOIN '+names)
     rows=all_('SELECT u.username FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=?',(ch['id'],))
     nicknames=' '.join(x['username'] for x in rows)
     numeric(c,'353','= '+names+' :'+nicknames);numeric(c,'366',names+' :End of /NAMES list')
    elif cmd=='PRIVMSG':
     if ' :' not in rest:continue
     target,body=rest.split(' :',1);ch=find_channel(target)
     if not ch: numeric(c,'403',target+' :No such channel');continue
     if not c.uid:numeric(c,'451',':You have not registered');continue
     mid=run('INSERT INTO messages(channel_id,author_id,body,created_at) VALUES(?,?,?,?)',(ch['id'],c.uid['user_id'],body,__import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat().replace('+00:00','Z')))
     eid=run('INSERT INTO seq(channel_id,event_id) VALUES(?,1) ON CONFLICT(channel_id) DO UPDATE SET event_id=event_id+1',(ch['id'],))
     row=one('SELECT event_id FROM seq WHERE channel_id=?',(ch['id'],));run('UPDATE messages SET event_id=? WHERE id=?',(row['event_id'],mid))
     irc_events.add((ch['id'],row['event_id']))
     broadcast(ch['id'],':'+(c.nick or 'user')+'!user@localhost PRIVMSG '+target+' :'+body)
    elif cmd=='QUIT':break
    elif cmd in ('WHO','LIST','TOPIC','MODE'):pass
    else:numeric(c,'421',cmd+' :Unknown command')
 finally:
  if c in clients:clients.remove(c)
  try:sock.close()
  except:pass
def web_bridge():
 seen={}
 while True:
  try:
   rows=all_("SELECT c.id,c.name,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.is_dm=0")
   for ch in rows:
    last=seen.get(ch['id'],0)
    msgs=all_("SELECT m.*,u.username FROM messages m JOIN users u ON u.id=m.author_id WHERE m.channel_id=? AND m.event_id>? AND m.deleted=0 ORDER BY m.event_id",(ch['id'],last))
    for m in msgs:
     if (ch['id'],m['event_id']) in irc_events:
      seen[ch['id']]=m['event_id']; continue
     target='#'+ch['slug']+'/'+ch['name']
     line=':'+m['username']+'!user@localhost PRIVMSG '+target+' :'+m['body']
     broadcast(ch['id'],line)
     seen[ch['id']]=m['event_id']
  except Exception: pass
  time.sleep(.15)
def main():
 threading.Thread(target=web_bridge,daemon=True).start()
 s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen(100)
 while True:
  x,_=s.accept();threading.Thread(target=client,args=(x,),daemon=True).start()
if __name__=='__main__':main()
