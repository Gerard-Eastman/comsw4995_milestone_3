import asyncio,json
from db import conn,now_iso
from common import emit_event
clients=[]; nicks={}
def line(w,s): w.write((s+'\r\n').encode())
def user_by_token(t):
 return conn.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t,)).fetchone()
def channel(name):
 if not name.startswith('#') or '/' not in name[1:]: return None
 slug,cn=name[1:].split('/',1)
 return conn.execute('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=? AND c.is_dm=0',(slug,cn)).fetchone()
async def broadcast_web():
 last=0
 while True:
  try:
   rows=conn.execute("SELECT seq,payload FROM events WHERE seq>? ORDER BY seq",(last,)).fetchall()
   for r in rows:
    try:d=json.loads(r['payload'])
    except:
     last=r['seq']; continue
    if d.get('type')=='message.created':
     m=d.get('message') or {}; c=conn.execute('SELECT c.name,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(d.get('channel_id'),)).fetchone()
     if c:
      nm='#'+c['slug']+'/'+c['name']; u=conn.execute('SELECT username FROM users WHERE id=?',(m.get('author_id'),)).fetchone()
      if u:
       for cl in list(clients):
        if d.get('channel_id') in cl['joined'] and not (d.get('source')=='irc' and m.get('author_id')==cl['user']['id']):
         try:
          line(cl['writer'],':'+u['username']+'!'+u['username']+'@huddle PRIVMSG '+nm+' :'+m.get('body','')); await cl['writer'].drain()
         except Exception:
          if cl in clients: clients.remove(cl)
    last=r['seq']
  except Exception:
   await asyncio.sleep(.05)
  await asyncio.sleep(.05)
async def handle(reader,writer):
 st={'writer':writer,'user':None,'nick':None,'pass':None,'joined':set(),'registered':False};clients.append(st)
 async def send(x):line(writer,x);await writer.drain()
 try:
  while True:
   raw=await reader.readline()
   if not raw:break
   z=raw.decode(errors='ignore').strip('\r\n'); parts=z.split(' ',1); cmd=parts[0].upper(); rest=parts[1] if len(parts)>1 else ''
   if cmd=='PASS': st['pass']=rest.lstrip(':').strip()
   elif cmd=='NICK':
    nick=rest.split()[0] if rest else ''
    if any((k.lower()==nick.lower()) for k in nicks):
     await send(':huddle 433 * '+nick+' :Nickname is already in use');continue
    st['nick']=nick
   elif cmd=='USER':
    st['user']=user_by_token(st['pass']) if st['pass'] else None
    if not st['pass'] or not st['nick'] or not st['user']:
     await send(':huddle 464 * :Password incorrect');break
    if not st['registered']:
     nicks[st['nick']]=st;st['registered']=True
     for num,text in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle iow'),('005','CHANTYPES=# :are supported'),('422','MOTD File is missing')]:
      await send(':huddle '+num+' '+st['nick']+' :'+text)
   elif cmd=='PING': await send(':huddle PONG huddle :'+rest.lstrip(':'))
   elif cmd=='PONG': pass
   elif cmd=='QUIT': break
   elif not st['registered']:
    await send(':huddle 451 * :You have not registered')
   elif cmd=='JOIN':
    nm=rest.split()[0];c=channel(nm)
    if not c: await send(':huddle 403 '+st['nick']+' '+nm+' :No such channel');continue
    if c['is_private'] and not conn.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(c['id'],st['user']['id'])).fetchone():
     await send(':huddle 403 '+st['nick']+' '+nm+' :No such channel');continue
    if not conn.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(c['id'],st['user']['id'])).fetchone():
     await send(':huddle 442 '+st['nick']+' '+nm+' :You are not on that channel');continue
    st['joined'].add(c['id']); names=[x['username'] for x in conn.execute('SELECT u.username FROM channel_members cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=?',(c['id'],)).fetchall()]
    await send(':'+st['nick']+'!'+st['user']['username']+'@huddle JOIN '+nm);await send(':huddle 332 '+st['nick']+' '+nm+' :'+(c['topic'] or ''));await send(':huddle 353 '+st['nick']+' = '+nm+' : '+' '.join(names));await send(':huddle 366 '+st['nick']+' '+nm+' :End of NAMES list')
   elif cmd=='NAMES':
    c=channel(rest.split()[0]);await send(':huddle 353 '+st['nick']+' = '+rest.split()[0]+' :'+st['nick']);await send(':huddle 366 '+st['nick']+' '+rest.split()[0]+' :End of NAMES list')
   elif cmd=='PRIVMSG':
    a=rest.split(' ',1);nm=a[0];body=a[1].lstrip(':') if len(a)>1 else '';c=channel(nm)
    if not c or c['id'] not in st['joined']: await send(':huddle 442 '+st['nick']+' '+nm+' :You are not on that channel');continue
    mid=conn.execute('INSERT INTO messages(channel_id,author_id,body,created_at,mentions) VALUES(?,?,?,?,?)',(c['id'],st['user']['id'],body,now_iso(),'[]')).lastrowid
    m=dict(conn.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone());m['author']=dict(st['user']);m['reply_count']=0;m['files']=[];m['reactions']=[];m['mentions']=[];emit_event(c['id'],'message.created',{'message':m,'source':'irc'})
   elif cmd=='TOPIC':
    c=channel(rest.split()[0]);await send(':huddle 331 '+st['nick']+' '+rest.split()[0]+' :No topic is set' if c and not c['topic'] else ':huddle 332 '+st['nick']+' '+rest.split()[0]+' :'+(c['topic'] if c else ''))
   elif cmd=='WHO': await send(':huddle 352 '+st['nick']+' '+rest+' huddle '+st['nick']+' huddle '+st['nick']+' H :0 '+st['nick']);await send(':huddle 315 '+st['nick']+' '+rest+' :End of WHO list')
   elif cmd=='LIST':
    await send(':huddle 321 '+st['nick']+' Channel :Users Name')
    for ch in conn.execute('SELECT c.name,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.is_dm=0 AND c.is_private=0 AND c.is_archived=0').fetchall(): await send(':huddle 322 '+st['nick']+' #'+ch['slug']+'/'+ch['name']+' 0 :'+ch['name'])
    await send(':huddle 323 '+st['nick']+' :End of LIST')
   elif cmd=='MODE':
    target=rest.split()[0] if rest else ''
    if target.startswith('#'): await send(':huddle 324 '+st['nick']+' '+target+' +nt')
    else: await send(':huddle 221 '+st['nick']+' +')
   else: await send(':huddle 421 '+st['nick']+' '+cmd+' :Unknown command')
 finally:
  if st['nick'] in nicks and nicks[st['nick']] is st: del nicks[st['nick']]
  if st in clients: clients.remove(st)
  writer.close();await writer.wait_closed()
async def main():
 asyncio.create_task(broadcast_web())
 srv=await asyncio.start_server(handle,'0.0.0.0',6667)
 async with srv:
  await srv.serve_forever()
asyncio.run(main())
