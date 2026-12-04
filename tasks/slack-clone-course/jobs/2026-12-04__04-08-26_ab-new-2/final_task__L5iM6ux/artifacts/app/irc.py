import socket, threading, sqlite3, json, re, os
DB='/app/huddle.db'
def conn():
    c=sqlite3.connect(DB,timeout=30); c.row_factory=sqlite3.Row; c.execute('PRAGMA busy_timeout=30000'); return c
def send(s,x): s.sendall((x+'\r\n').encode())
def client(sock,addr):
    c=conn(); uid=None; nick='guest'; registered=False; joined=[]
    try:
        buf=b''
        while True:
            x=sock.recv(4096)
            if not x: break
            buf+=x
            while b'\r\n' in buf or b'\n' in buf:
                if b'\r\n' in buf: raw,buf=buf.split(b'\r\n',1)
                else: raw,buf=buf.split(b'\n',1)
                line=raw.decode(errors='replace').strip(); parts=line.split(' ',1); cmd=parts[0].upper(); rest=parts[1] if len(parts)>1 else ''
                if cmd=='PASS':
                    tok=rest.lstrip(':').strip(); r=c.execute('select user_id from tokens where token=?',(tok,)).fetchone()
                    if not r: send(sock,':huddle 464 * :Password incorrect')
                    else: uid=r[0]
                elif cmd=='NICK':
                    nick=rest.split()[0] if rest else nick
                    if c.execute('select 1 from users where username=?',(nick,)).fetchone() and not uid: send(sock,':huddle 433 * '+nick+' :Nickname in use')
                elif cmd=='USER':
                    if uid and not registered:
                        registered=True
                        for n,text in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle o o'),('005','CHANTYPES=# :are supported'),('422','MOTD File is missing')]: send(sock,':huddle '+n+' '+nick+' :'+text)
                elif cmd=='PING': send(sock,':huddle PONG huddle :'+rest.lstrip(':'))
                elif cmd=='PONG': pass
                elif cmd=='QUIT': return
                elif cmd in ('JOIN','NAMES'):
                    target=rest.split()[0].lstrip(':')
                    if not target.startswith('#') or '/' not in target:
                        send(sock,':huddle 403 '+nick+' '+target+' :No such channel'); continue
                    slug,name=target[1:].split('/',1); ch=c.execute('select ch.*,w.slug from channels ch join workspaces w on w.id=ch.workspace_id where w.slug=? and ch.name=?',(slug,name)).fetchone()
                    if not ch: send(sock,':huddle 403 '+nick+' '+target+' :No such channel'); continue
                    if cmd=='JOIN':
                        joined.append(ch['id']); send(sock,':'+nick+'!user@localhost JOIN '+target)
                    names=' '.join([r['username'] for r in c.execute('select u.username from users u join channel_members m on m.user_id=u.id where m.channel_id=?',(ch['id'],))])
                    send(sock,':huddle 353 '+nick+' = '+target+' :'+names);send(sock,':huddle 366 '+nick+' '+target+' :End of /NAMES list.')
                elif cmd=='PRIVMSG':
                    bits=rest.split(' :',1)
                    if len(bits)!=2: continue
                    target,body=bits; target=target.strip()
                    if target.startswith('#') and '/' in target:
                        slug,name=target[1:].split('/',1); ch=c.execute('select ch.* from channels ch join workspaces w on w.id=ch.workspace_id where w.slug=? and ch.name=?',(slug,name)).fetchone()
                        if ch and uid:
                            n=c.execute('select coalesce(n,0) from seq where channel_id=?',(ch['id'],)).fetchone()[0]+1
                            c.execute('insert or replace into seq values(?,?)',(ch['id'],n));c.execute('insert into messages(channel_id,author_id,body,created_at,event_id) values(?,?,?,?,?)',(ch['id'],uid,body,__import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat(),n));c.commit()
                else:
                    send(sock,':huddle 421 '+nick+' '+cmd+' :Unknown command')
    finally:
        c.close();sock.close()
def run():
    s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen(100)
    while True:
        x,a=s.accept();threading.Thread(target=client,args=(x,a),daemon=True).start()
if __name__=='__main__': run()
