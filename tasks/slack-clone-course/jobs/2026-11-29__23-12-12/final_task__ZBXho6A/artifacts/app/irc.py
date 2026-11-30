#!/usr/bin/env python3
import socket,threading,sqlite3,datetime,os,time
DB='/app/huddle.db'
def ts():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def conn():
    c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row; return c
clients=[]; guard=threading.Lock(); seen={}
def send(s,line):
    try:s.sendall((':'+line+'\r\n').encode())
    except:pass
def lookup(token):
    c=conn(); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(token,)).fetchone(); c.close(); return r
def channel(name):
    if not name.startswith('#') or '/' not in name:return None
    slug,ch=name[1:].split('/',1); c=conn(); r=c.execute('select c.* from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(slug,ch)).fetchone(); c.close(); return r
def broadcast(cid,line):
    with guard:
        for x in clients[:]:
            if x.get('channel_id')==cid:send(x['sock'],line)
def poll_web():
    while True:
        try:
            c=conn()
            rows=c.execute("select m.*,w.slug,c.name,u.username from messages m join channels c on c.id=m.channel_id join workspaces w on w.id=c.workspace_id join users u on u.id=m.author_id where m.event_id is not null order by m.id").fetchall()
            for r in rows:
                key=(r['channel_id'],r['event_id'])
                if key in seen: continue
                seen[key]=1
                target='#'+r['slug']+'/'+r['name']
                broadcast(r['channel_id'],r['username']+'!'+r['username']+'@localhost PRIVMSG '+target+' :'+r['body'])
            c.close()
        except Exception: pass
        time.sleep(.15)
def client(sock,addr):
    state={'sock':sock,'nick':None,'user':None,'token':None,'channel_id':None,'registered':False}
    with guard:clients.append(state)
    buf=b''
    try:
      while True:
        q=sock.recv(4096)
        if not q:break
        buf+=q
        while b'\n' in buf:
          raw,buf=buf.split(b'\n',1); line=raw.decode(errors='ignore').strip('\r')
          if not line:continue
          z=line.split(' ',2); cmd=z[0].upper(); args=z[1:]
          if cmd=='PASS' and args: state['token']=args[0]; continue
          if cmd=='NICK' and args:
            nick=args[0]
            with guard: collision=any(x is not state and x.get('nick')==nick for x in clients)
            if collision:send(sock,'irc 433 * '+nick+' :Nickname is already in use');continue
            state['nick']=nick
          elif cmd=='USER' and args: state['user']=args[0]
          if not state['registered'] and state['token'] and state['nick'] and state['user']:
            if not lookup(state['token']):
              send(sock,'irc 464 * :Password incorrect');break
            state['registered']=True
            for n,text in [('001','Welcome to Huddle IRC'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1 1'),('005','CHANTYPES=# PREFIX=(ov)@+ :are supported by this server'),('422','MOTD File is missing')]:send(sock,'irc '+n+' '+state['nick']+' :'+text)
            continue
          if not state['registered']:continue
          if cmd=='PING':send(sock,'irc PONG '+(' '.join(args)));continue
          if cmd=='QUIT':break
          if cmd=='JOIN' and args:
            ch=channel(args[0])
            if not ch:send(sock,'irc 403 '+state['nick']+' '+args[0]+' :No such channel');continue
            state['channel_id']=ch['id']; prefix=state['nick']+'!'+state['user']+'@localhost'
            send(sock,prefix+' JOIN '+args[0])
            c=conn(); names=[r['username'] for r in c.execute('select u.username from users u join channel_members m on m.user_id=u.id where m.channel_id=?',(ch['id'],))];c.close()
            send(sock,'irc 353 '+state['nick']+' = '+args[0]+' :'+(' '.join(names)))
            send(sock,'irc 366 '+state['nick']+' '+args[0]+' :End of /NAMES list')
            continue
          if cmd=='NAMES' and args:
            ch=channel(args[0])
            if not ch:send(sock,'irc 403 '+state['nick']+' '+args[0]+' :No such channel');continue
            c=conn(); names=[r['username'] for r in c.execute('select u.username from users u join channel_members m on m.user_id=u.id where m.channel_id=?',(ch['id'],))];c.close()
            send(sock,'irc 353 '+state['nick']+' = '+args[0]+' :'+(' '.join(names)));send(sock,'irc 366 '+state['nick']+' '+args[0]+' :End of /NAMES list');continue
          if cmd not in ('PASS','NICK','USER','PING','QUIT','JOIN','NAMES','PRIVMSG','PONG','WHO','LIST','TOPIC','MODE'):
            send(sock,'irc 421 '+state['nick']+' '+cmd+' :Unknown command'); continue
          if cmd=='PRIVMSG' and len(args)>=2:
            target=args[0]; body=args[1][1:] if args[1].startswith(':') else ' '.join(args[1:])
            ch=channel(target)
            if not ch:send(sock,'irc 403 '+state['nick']+' '+target+' :No such channel');continue
            u=lookup(state['token']); c=conn(); eid=c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(ch['id'],)).fetchone()[0];c.execute('insert into messages(channel_id,author_id,body,created_at,event_id) values(?,?,?,?,?)',(ch['id'],u['id'],body,ts(),eid));c.commit();c.close()
            broadcast(ch['id'],state['nick']+'!'+state['user']+'@localhost PRIVMSG '+target+' :'+body)
    finally:
      with guard:
        if state in clients:clients.remove(state)
      try:sock.close()
      except:pass
def main():
  threading.Thread(target=poll_web,daemon=True).start()
  s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen(100)
  while True:
    x,a=s.accept();threading.Thread(target=client,args=(x,a),daemon=True).start()
if __name__=='__main__':main()
