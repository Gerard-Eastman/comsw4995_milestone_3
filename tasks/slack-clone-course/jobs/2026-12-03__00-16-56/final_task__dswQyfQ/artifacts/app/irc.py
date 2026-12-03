import socket,threading,sqlite3,os,re,datetime
DB='/app/huddle.db'
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row; return c
clients=[]; lock=threading.Lock()
def send(s,line): 
 try:s.sendall((line+'\r\n').encode())
 except:pass
class Client:
 def __init__(self,s):
  self.s=s; self.nick=''; self.uid=None; self.token=''; self.registered=False; self.channels=set()
 def run(self):
  global clients
  buf=b''
  try:
   while True:
    x=self.s.recv(4096)
    if not x:break
    buf+=x
    while b'\n' in buf:
     raw,buf=buf.split(b'\n',1); line=raw.decode(errors='ignore').strip('\r')
     self.command(line)
     if line.upper().startswith('QUIT'):return
  except:pass
  finally:
   with lock:
    if self in clients: clients.remove(self)
   try:self.s.close()
   except:pass
 def command(self,line):
  a=line.split(' ',2); cmd=a[0].upper(); rest=a[1:]
  if cmd=='PASS' and rest:self.token=rest[0].lstrip(':'); return
  if cmd=='NICK' and rest:
   n=rest[0].lstrip(':')
   with lock:
    if any(x.nick.lower()==n.lower() and x is not self for x in clients): send(self.s,':irc 433 * '+n+' :Nickname in use'); return
   self.nick=n
  elif cmd=='USER' and rest and self.nick and self.token:
   c=db(); r=c.execute('select user_id from tokens where token=?',(self.token,)).fetchone()
   if not r:send(self.s,':irc 464 * :Password incorrect'); return
   self.uid=r['user_id']; self.registered=True
   for code,text in [('001','Welcome'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle 1.0 ao'),('005','CHANTYPES=# :are supported by this server'),('422',':MOTD File is missing')]:send(self.s,':irc '+code+' '+self.nick+' '+text)
   return
  if not self.registered:return
  if cmd=='PING':send(self.s,'PONG '+(' '.join(rest))); return
  if cmd=='QUIT':return
  if cmd=='JOIN' and rest:
   name=rest[0]; c=db(); m=re.match(r'^#([^/]+)/(.+)$',name)
   if not m:send(self.s,':irc 403 '+self.nick+' '+name+' :No such channel'); return
   r=c.execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(m.group(1),m.group(2))).fetchone()
   if not r:send(self.s,':irc 403 '+self.nick+' '+name+' :No such channel'); return
   self.channels.add(r['id']); c.execute('insert or ignore into channel_members values(?,?)',(r['id'],self.uid)); c.commit()
   send(self.s,':'+self.nick+'!user@localhost JOIN '+name)
   names=[x['username'] for x in c.execute('select u.username from users u join channel_members m on u.id=m.user_id where m.channel_id=?',(r['id'],))]
   send(self.s,':irc 353 '+self.nick+' = '+name+' :'+(' '.join(names))); send(self.s,':irc 366 '+self.nick+' '+name+' :End of NAMES list'); return
  if cmd=='PRIVMSG' and len(a)>=3:
   name,text=rest[0],rest[1].lstrip(':'); m=re.match(r'^#([^/]+)/(.+)$',name)
   if not m:return
   c=db(); r=c.execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(m.group(1),m.group(2))).fetchone()
   if not r:return
   ev=c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(r['id'],)).fetchone()[0]
   c.execute('insert into messages(channel_id,author_id,body,created_at,event_id) values(?,?,?,?,?)',(r['id'],self.uid,text,now(),ev)); c.commit()
   with lock:
    for x in clients:
     if x is not self and r['id'] in x.channels:send(x.s,':'+self.nick+'!user@localhost PRIVMSG '+name+' :'+text)
def main():
 q=socket.socket(); q.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); q.bind(('0.0.0.0',6667)); q.listen()
 while True:
  s,_=q.accept(); x=Client(s)
  with lock:clients.append(x)
  threading.Thread(target=x.run,daemon=True).start()
if __name__=='__main__':main()
