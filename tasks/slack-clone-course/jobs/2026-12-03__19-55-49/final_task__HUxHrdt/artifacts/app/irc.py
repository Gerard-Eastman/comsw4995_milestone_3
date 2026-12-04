import socket,threading,json,os
DB='/app/data/db.json'
def load():
 try:
  with open(DB) as f:return json.load(f)
 except:return {}
def save(d):
 t=DB+'.tmp'
 with open(t,'w') as f:json.dump(d,f)
 os.replace(t,DB)
def client(c,a):
 nick=None; authed=False; buf=b''
 try:
  while True:
   z=c.recv(4096)
   if not z:break
   buf+=z
   while b'\n' in buf:
    line,buf=buf.split(b'\n',1); line=line.decode(errors='ignore').strip('\r ')
    if not line:continue
    q=line.split(' ',1); cmd=q[0].upper(); rest=q[1] if len(q)>1 else ''
    if cmd=='PASS':
     tok=rest.lstrip(':').strip(); d=load(); authed=tok in d.get('tokens',{})
     if not authed:c.sendall(b':huddle 464 * :Password incorrect\r\n')
    elif cmd=='NICK':
     new=rest.lstrip(':').strip()
     if nick and new!=nick:c.sendall((':huddle 433 * '+new+' :Nickname in use\r\n').encode())
     else:nick=new
    elif cmd=='USER':
     if authed and nick:
      for n,t in [('001','Welcome'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1 1'),('005','CHANTYPES=#'),('422','MOTD File is missing')]:c.sendall((':huddle '+n+' '+nick+' :'+t+'\r\n').encode())
    elif cmd=='PING':c.sendall((':huddle PONG '+rest.lstrip(':')+'\r\n').encode())
    elif cmd=='PONG':pass
    elif cmd=='QUIT':break
    elif cmd in ('JOIN','NAMES'):
     ch=rest.split()[0] if rest else ''
     if not ch.startswith('#') or '/' not in ch:c.sendall((':huddle 403 '+(nick or '*')+' '+ch+' :No such channel\r\n').encode());continue
     c.sendall((':'+ (nick or '*')+'!user@localhost JOIN '+ch+'\r\n').encode())
     c.sendall((':huddle 353 '+(nick or '*')+' = '+ch+' :'+(nick or '')+'\r\n').encode());c.sendall((':huddle 366 '+(nick or '*')+' '+ch+' :End of /NAMES list.\r\n').encode())
    elif cmd=='WHO':c.sendall((':huddle 315 '+(nick or '*')+' '+rest+' :End of WHO list\r\n').encode())
    elif cmd=='LIST':c.sendall((':huddle 323 '+(nick or '*')+' :End of /LIST\r\n').encode())
    elif cmd=='MODE':pass
    elif cmd=='TOPIC':pass
    else:c.sendall((':huddle 421 '+(nick or '*')+' '+cmd+' :Unknown command\r\n').encode())
 finally:c.close()
s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
while True:
 c,a=s.accept();threading.Thread(target=client,args=(c,a),daemon=True).start()
