import socket,threading,json,os,re,datetime
from pathlib import Path
DB='/app/state.json'
def load():
 try:return json.loads(Path(DB).read_text())
 except:return {}
def save(d):Path(DB).write_text(json.dumps(d))
def ts():return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
clients=[];mu=threading.Lock()
def send(c,s):
 try:c.sendall((s+'\r\n').encode())
 except:pass
def client(sock,addr):
 token=None;nick=None;uid=None;joined=[]
 with mu:clients.append((sock,lambda:joined))
 try:
  f=sock.makefile('r',encoding='utf8',errors='ignore')
  for line in f:
   a=line.rstrip('\r\n'); parts=a.split(' ',2); cmd=parts[0].upper()
   if cmd=='PASS' and len(parts)>1: token=parts[1]
   elif cmd=='NICK' and len(parts)>1:
    n=parts[1]
    with mu: collision=any(x[1]() and x[1]()[0]==n for x in clients if x[0]!=sock)
    if collision:send(sock,':huddle 433 * '+n+' :Nickname is already in use')
    else:nick=n
   elif cmd=='USER' and nick and token:
    d=load();uid=d.get('tokens',{}).get(token)
    if not uid:send(sock,':huddle 464 * :Password incorrect');break
    send(sock,':huddle 001 '+nick+' :Welcome to Huddle');send(sock,':huddle 002 '+nick+' :Your host is huddle');send(sock,':huddle 003 '+nick+' :This server was created today');send(sock,':huddle 004 '+nick+' huddle 1.0 oi');send(sock,':huddle 005 '+nick+' CHANTYPES=# :are supported');send(sock,':huddle 422 '+nick+' :MOTD File is missing')
   elif cmd=='PING':send(sock,':huddle PONG '+(parts[1] if len(parts)>1 else 'huddle'))
   elif cmd=='JOIN' and len(parts)>1:
    target=parts[1];d=load();c=next((x for x in d.get('channels',{}).values() if '#'+next((w['slug'] for w in d.get('workspaces',{}).values() if w['id']==x.get('workspace_id')),'')+'/'+x['name']==target),None)
    if not c:send(sock,':huddle 403 '+(nick or '*')+' '+target+' :No such channel');continue
    joined.append((nick,target,c['id']));send(sock,':'+(nick or '*')+'!'+str(uid or '*')+'@localhost JOIN '+target)
    names=' '.join([nick or '*']);send(sock,':huddle 353 '+(nick or '*')+' = '+target+' :'+names);send(sock,':huddle 366 '+(nick or '*')+' '+target+' :End of /NAMES list.')
   elif cmd=='PRIVMSG' and len(parts)>2 and uid:
    target=parts[1];body=parts[2][1:] if parts[2].startswith(':') else parts[2];d=load();c=next((z for z in d.get('channels',{}).values() if z['id'] in [q[2] for q in joined] and target==('#'+next((w['slug'] for w in d.get('workspaces',{}).values() if w['id']==z.get('workspace_id')),'')+'/'+z['name'])),None)
    if c:
     mid=str(d.get('next',1));d['next']=int(mid)+1;d.setdefault('messages',{})[mid]={'id':mid,'channel_id':c['id'],'author_id':uid,'body':body,'parent_id':None,'created_at':ts(),'edited_at':None,'deleted':False};save(d)
     with mu:
      for other,getj in clients:
       if other!=sock and any(q[2]==c['id'] for q in getj()):send(other,':'+(nick or 'irc')+'!'+str(uid)+'@localhost PRIVMSG '+target+' :'+body)
   elif cmd=='QUIT':break
 finally:
  with mu:
   clients[:]=[x for x in clients if x[0]!=sock]
  sock.close()
def run():
 s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
 while True:
  c,a=s.accept();threading.Thread(target=client,args=(c,a),daemon=True).start()
if __name__=='__main__':run()
