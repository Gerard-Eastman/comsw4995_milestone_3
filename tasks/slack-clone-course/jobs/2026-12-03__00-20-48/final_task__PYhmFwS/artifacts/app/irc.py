import socket, threading, sqlite3, os, time
DB='/app/data/huddle.db'
clients=[]; lock=threading.Lock()
def q(sql,args=(),one=False):
 c=sqlite3.connect(DB); c.row_factory=sqlite3.Row
 r=c.execute(sql,args).fetchone() if one else c.execute(sql,args).fetchall(); c.commit(); c.close(); return r
def send(s,x): s.sendall((x+'\r\n').encode())
def worker(s):
 user=None; nick=None; joined={}
 with lock: clients.append((s,lambda:joined))
 try:
  buf=b''
  while True:
   z=s.recv(4096)
   if not z: break
   buf+=z
   while b'\n' in buf:
    line,buf=buf.split(b'\n',1); line=line.decode(errors='ignore').strip('\r ')
    a=line.split(' '); cmd=a[0].upper() if a else ''
    if cmd=='PASS':
     tok=a[1] if len(a)>1 else ''
     r=q('SELECT user_id FROM tokens WHERE token=?',(tok,),True); user=r['user_id'] if r else None
     if not user: send(s,':huddle 464 * :Password incorrect')
    elif cmd=='NICK':
     nick=a[1] if len(a)>1 else 'guest'
     if any(x[1]==nick for x in clients if x[0]!=s): send(s,':huddle 433 * '+nick+' :Nickname in use')
    elif cmd=='USER':
     if user and nick:
      for n,msg in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle'),('005','CHANTYPES=#')]: send(s,':huddle '+n+' '+nick+' :'+msg)
      send(s,':huddle 422 '+nick+' :No MOTD')
    elif cmd=='PING': send(s,':huddle PONG '+(' '.join(a[1:]) if len(a)>1 else 'huddle'))
    elif cmd=='JOIN' and len(a)>1:
     name=a[1]; key=name[1:].split('/',1) if name.startswith('#') else []
     if len(key)!=2: send(s,':huddle 403 '+str(nick)+' '+name+' :No such channel'); continue
     w,ch=key; r=q('SELECT c.id FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?',(w,ch),True)
     if not r: send(s,':huddle 403 '+str(nick)+' '+name+' :No such channel'); continue
     joined[name]=r['id']; send(s,':'+str(nick)+'!user@huddle JOIN '+name)
     names=q('SELECT u.username FROM channel_members cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=?',(r['id'],))
     send(s,':huddle 353 '+str(nick)+' = '+name+' :'+ ' '.join(x['username'] for x in names)); send(s,':huddle 366 '+str(nick)+' '+name+' :End of NAMES list')
    elif cmd=='NAMES' and len(a)>1:
     name=a[1]; cid=joined.get(name)
     if cid:
      names=q('SELECT u.username FROM channel_members cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=?',(cid,))
      send(s,':huddle 353 '+str(nick)+' = '+name+' :'+ ' '.join(x['username'] for x in names)); send(s,':huddle 366 '+str(nick)+' '+name+' :End of NAMES list')
    elif cmd=='PRIVMSG' and len(a)>2 and a[1] in joined:
     body=line.split(' :',1)[1] if ' :' in line else ' '.join(a[2:])
     cid=joined[a[1]]
     c=sqlite3.connect(DB); c.row_factory=sqlite3.Row
     row=c.execute('SELECT n FROM seq WHERE channel_id=?',(cid,)).fetchone(); ev=(row['n']+1) if row else 1
     c.execute('INSERT OR REPLACE INTO seq(channel_id,n) VALUES(?,?)',(cid,ev)); c.execute('INSERT INTO messages(channel_id,author_id,body,created_at,event_id) VALUES(?,?,?,?,?)',(cid,user,body,time.strftime('%Y-%m-%dT%H:%M:%SZ'),ev)); c.commit(); c.close()
     with lock:
      for other,_ in clients:
       if other!=s: 
        try: send(other,':'+str(nick)+'!user@huddle PRIVMSG '+a[1]+' :'+body)
        except: pass
    elif cmd=='QUIT': break
    elif cmd in ('WHO','LIST','TOPIC','MODE'): pass
    elif cmd: send(s,':huddle 421 '+str(nick)+' '+cmd+' :Unknown command')
 finally:
  with lock:
   try: clients.remove(next(x for x in clients if x[0] is s))
   except: pass
  s.close()
def main():
 x=socket.socket(); x.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); x.bind(('0.0.0.0',6667)); x.listen()
 while True:
  s,_=x.accept(); threading.Thread(target=worker,args=(s,),daemon=True).start()
if __name__=='__main__': main()
