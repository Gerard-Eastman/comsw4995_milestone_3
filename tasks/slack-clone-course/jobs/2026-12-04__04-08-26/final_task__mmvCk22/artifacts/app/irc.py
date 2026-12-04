import socket, threading, sqlite3, os, time
DB='/app/huddle.db'
clients=[]; mu=threading.Lock()
def db():
    c=sqlite3.connect(DB,timeout=15); c.row_factory=sqlite3.Row; return c
def send(s,text):
    try:s.sendall((text+'\r\n').encode())
    except:pass
def user_for_token(t):
    c=db(); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone();c.close();return r
def channel(name):
    if not name.startswith('#') or '/' not in name:return None
    slug,cn=name[1:].split('/',1);c=db();r=c.execute('select c.*,w.slug,w.name wname from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(slug,cn)).fetchone();c.close();return r
def broadcast(channel_id,line,exclude=None):
    with mu:
        for x in list(clients):
            if x is not exclude and channel_id in x[2]:send(x[0],line)
def commit(ch,u,body):
    c=db(); n=c.execute('select n from seq where channel_id=?',(ch['id'],)).fetchone();eid=(n['n']+1 if n else 1)
    c.execute('insert or replace into seq values(?,?)',(ch['id'],eid));cur=c.execute('insert into messages(channel_id,author_id,body,created_at,event_id) values(?,?,?,?,?)',(ch['id'],u['id'],body,__import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat().replace('+00:00','Z'),eid));c.commit();c.close();return eid
def client(sock):
    state={'pass':None,'nick':None,'user':None,'badpass':False}; joined=set()
    rec=b''
    with mu: clients.append((sock,state,joined))
    try:
      while True:
        data=sock.recv(4096)
        if not data:break
        rec+=data
        while b'\n' in rec:
          raw,rec=rec.split(b'\n',1); line=raw.decode(errors='ignore').strip('\r')
          if not line:continue
          parts=line.split(' ',2); cmd=parts[0].upper(); arg=parts[1:] if len(parts)>1 else []
          if cmd=='PASS':
            state['pass']=parts[1] if len(parts)>1 else ''
            if not user_for_token(state['pass']):
              state['badpass']=True
              send(sock,':huddle 464 * :Password incorrect')
          elif cmd=='NICK':
            nick=parts[1] if len(parts)>1 else ''
            with mu: collision=any(x[1].get('nick')==nick and x[0] is not sock for x in clients)
            if collision:send(sock,':huddle 433 * '+nick+' :Nickname is already in use')
            else:
              state['nick']=nick
              if state['user'] and state['pass']: register(sock,state)
          elif cmd=='USER':
            state['user']=user_for_token(state['pass']) if state['pass'] else None
            if state['nick'] and state['user']: register(sock,state)
          elif cmd=='PING':send(sock,':huddle PONG huddle '+(parts[1] if len(parts)>1 else ''))
          elif cmd=='QUIT':return
          elif cmd=='JOIN':
            for nm in (parts[1].split(',') if len(parts)>1 else []):
              ch=channel(nm)
              if not ch:send(sock,':huddle 403 '+(state['nick'] or '*')+' '+nm+' :No such channel');continue
              joined.add(ch['id']);send(sock,':'+(state['nick'] or '*')+'!'+state['user']['username']+'@localhost JOIN '+nm)
              c=db(); rows=c.execute('select u.username from users u join cmembers m on m.user_id=u.id where m.channel_id=?',(ch['id'],)).fetchall();c.close()
              names=' '.join(x['username'] for x in rows);send(sock,':huddle 353 '+state['nick']+' = '+nm+' :'+names);send(sock,':huddle 366 '+state['nick']+' '+nm+' :End of NAMES list')
          elif cmd=='NAMES':
            nm=parts[1] if len(parts)>1 else '';ch=channel(nm)
            if ch:
              c=db();names=' '.join(x['username'] for x in c.execute('select u.username from users u join cmembers m on m.user_id=u.id where m.channel_id=?',(ch['id'],)));c.close();send(sock,':huddle 353 '+state['nick']+' = '+nm+' :'+names);send(sock,':huddle 366 '+state['nick']+' '+nm+' :End of NAMES list')
          elif cmd=='PRIVMSG' and len(parts)>2:
            nm=parts[1];body=parts[2].lstrip(':');ch=channel(nm)
            if ch and ch['id'] in joined:
              eid=commit(ch,state['user'],body);broadcast(ch['id'],':'+state['nick']+'!'+state['user']['username']+'@localhost PRIVMSG '+nm+' :'+body)
            else:send(sock,':huddle 404 '+state['nick']+' '+nm+' :Cannot send to channel')
          elif cmd in ('WHO','LIST','TOPIC','MODE'): pass
          else:send(sock,':huddle 421 '+(state['nick'] or '*')+' '+cmd+' :Unknown command')
    finally:
      with mu:
        for x in clients[:]:
          if x[0] is sock:clients.remove(x)
      try:sock.close()
      except:pass
def register(s,st):
    if st.get('registered'):return
    st['registered']=True; n=st['nick']
    for code,text in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle 1.0 oi'),('005','CHANTYPES=# :are supported by this server'),('422','MOTD File is missing')]:send(s,':huddle '+code+' '+n+' :'+text)
def main():
    z=socket.socket();z.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);z.bind(('0.0.0.0',6667));z.listen()
    while True:
      s,_=z.accept();threading.Thread(target=client,args=(s,),daemon=True).start()
if __name__=='__main__':main()
