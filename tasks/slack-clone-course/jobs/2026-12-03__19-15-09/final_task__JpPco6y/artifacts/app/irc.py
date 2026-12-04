import asyncio,sqlite3,json
DB='/app/data/app.db'; nicks={}; clients=set()
def db():
 c=sqlite3.connect(DB,timeout=10,isolation_level=None); c.row_factory=sqlite3.Row; return c
def user_for(t):
 c=db(); r=c.execute('select u.id,u.username from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone(); c.close(); return r
def chan(name):
 if not name.startswith('#') or '/' not in name[1:]: return None
 slug,cn=name[1:].split('/',1)
 c=db(); r=c.execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=? and c.is_dm=0',(slug,cn)).fetchone(); c.close(); return r
async def out(w,line):
 w.write((line+'\r\n').encode()); await w.drain()
async def client(reader,writer):
 nick=None; uid=None; passed=False; gotuser=False; reg=False; joined={}; last={}
 async def num(n,text): await out(writer,f':huddle {n} {nick or "*"} {text}')
 async def poll():
  while not writer.is_closing():
   try:
    for cid,name in list(joined.items()):
     x=db(); rs=x.execute('select event_id,data from events where channel_id=? and event_id>? order by event_id',(cid,last.get(cid,0))).fetchall()
     for z in rs:
      last[cid]=z['event_id']; d=json.loads(z['data']); m=d.get('message',{})
      if d.get('type')=='message.created' and m.get('author_id')!=uid:
       au=x.execute('select username from users where id=?',(m.get('author_id'),)).fetchone()
       if au: await out(writer,f':{au["username"]}!{au["username"]}@huddle PRIVMSG {name} :{m.get("body","")}')
     x.close()
    await asyncio.sleep(.15)
   except Exception as e:
    with open('/tmp/irc-poll-error.log','a') as f: f.write(repr(e)+' joined='+repr(list(joined.items()))+'\\n')
    await asyncio.sleep(.2)
    continue
 async def names(c,name):
  x=db(); rs=x.execute('select u.username from users u join channel_members m on m.user_id=u.id where m.channel_id=?',(c['id'],)).fetchall(); x.close()
  await out(writer,f':huddle 353 {nick} = {name} :{" ".join(r["username"] for r in rs)}'); await out(writer,f':huddle 366 {nick} {name} :End of /NAMES list')
 async def commit(c,text):
  x=db(); x.execute('begin immediate'); x.execute('insert into messages(channel_id,author_id,body,created_at) values(?,?,?,datetime("now"))',(c['id'],uid,text)); m=x.execute('select * from messages where id=last_insert_rowid()').fetchone(); n=x.execute('select coalesce(max(event_id),0)+1 n from events where channel_id=?',(c['id'],)).fetchone()['n']; d={'type':'message.created','event_id':n,'channel_id':c['id'],'message':dict(m)}; x.execute('insert into events(channel_id,event_id,kind,data) values(?,?,?,?)',(c['id'],n,'message.created',json.dumps(d))); x.execute('commit'); x.close(); last[c['id']]=n
 task=None
 try:
  while True:
   raw=await reader.readline()
   if not raw: break
   p=raw.decode(errors='ignore').strip('\r\n').split(' ',2); cmd=p[0].upper() if p else ''
   if cmd=='PASS':
    u=user_for(p[1] if len(p)>1 else '')
    if not u: await out(writer,':huddle 464 * :Password incorrect'); await asyncio.sleep(.25); return
    uid=u[0]; passed=True
   elif cmd=='NICK':
    if not passed: await out(writer,':huddle 464 * :Password incorrect'); await asyncio.sleep(.25); return
    nn=p[1] if len(p)>1 else ''
    if nn.lower() in nicks and nicks[nn.lower()] is not writer: await num('433',f'{nn} :Nickname is already in use'); continue
    if nick: nicks.pop(nick.lower(),None)
    nick=nn; nicks[nick.lower()]=writer
   elif cmd=='USER':
    if not passed: await out(writer,':huddle 464 * :Password incorrect'); await asyncio.sleep(.25); return
    gotuser=True
   elif cmd=='PING': await out(writer,':huddle PONG huddle :'+(p[1] if len(p)>1 else ''))
   elif cmd=='PONG': pass
   elif cmd=='QUIT': return
   elif not reg: await num('451',':You have not registered')
   elif cmd=='JOIN':
    name=p[1] if len(p)>1 else ''; c=chan(name); x=db() if c else None; ok=x.execute('select 1 from channel_members where channel_id=? and user_id=?',(c['id'],uid)).fetchone() if c else None
    if x: x.close()
    if not c or not ok: await num('403',f'{name} :No such channel'); continue
    joined[c['id']]=name; last[c['id']]=0; await out(writer,f':{nick}!{nick}@huddle JOIN {name}'); await out(writer,f':huddle 331 {nick} {name} :No topic is set'); await names(c,name)
   elif cmd=='NAMES':
    name=p[1] if len(p)>1 else ''; c=chan(name)
    if c: await names(c,name)
    else: await num('403',f'{name} :No such channel')
   elif cmd=='TOPIC':
    name=p[1] if len(p)>1 else ''; await num('331',f'{name} :No topic is set')
   elif cmd=='WHO': name=p[1] if len(p)>1 else ''; await out(writer,f':huddle 352 {nick} {name} {nick} huddle huddle {nick} H :0 {nick}'); await num('315',f'{name} :End of /WHO list')
   elif cmd=='LIST':
    await out(writer,f':huddle 321 {nick} Channel :Users Name'); x=db(); rs=x.execute('select w.slug,c.name from channels c join workspaces w on w.id=c.workspace_id where c.is_dm=0').fetchall(); x.close()
    for z in rs: await out(writer,f':huddle 322 {nick} #{z["slug"]}/{z["name"]} 0 :')
    await num('323',':End of /LIST')
   elif cmd=='MODE':
    target=p[1] if len(p)>1 else nick
    if target.lower()==(nick or '').lower(): await num('221','+i')
    else: await num('324',f'{target} +nt')
   elif cmd=='PRIVMSG':
    if len(p)<3: continue
    name=p[1]; c=chan(name)
    if not c: await num('403',f'{name} :No such channel')
    elif c['id'] not in joined: await num('442',f'{name} :You are not on that channel')
    else: await commit(c,p[2][1:] if p[2].startswith(':') else p[2])
   else: await num('421',f'{cmd} :Unknown command')
   if not reg and passed and nick and gotuser:
    reg=True
    for n,t in [('001',':Welcome to Huddle'),('002',':Your host is huddle'),('003',':This server was created now'),('004','huddle huddle'),('005','NETWORK=huddle :are supported by this server'),('422',':MOTD File is missing')]: await out(writer,f':huddle {n} {nick} {t}')
    task=asyncio.create_task(poll())
 finally:
  if task: task.cancel()
  if nick: nicks.pop(nick.lower(),None)
  writer.close()
  try: await writer.wait_closed()
  except: pass

async def main():
 s=await asyncio.start_server(lambda r,w:asyncio.create_task(client(r,w)),'0.0.0.0',6667)
 async with s: await s.serve_forever()
asyncio.run(main())
