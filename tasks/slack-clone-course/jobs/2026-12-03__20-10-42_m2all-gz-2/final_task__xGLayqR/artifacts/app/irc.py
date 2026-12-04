import asyncio,os,re,sys
from core import db,tx,now,emit,user_by_id,user_obj,role_of
CONNS=set(); PARENT=os.getppid(); NODE=os.environ.get('NODE_ID','0'); WAKE=asyncio.Event(); SENT={}
def parse(line):
    line=line.rstrip('\r\n')
    if line.startswith(':'): line=line.split(' ',1)[1] if ' ' in line else ''
    if not line:return None,[]
    a=line.split(' ',1); cmd=a[0].upper(); rest=a[1] if len(a)>1 else ''
    out=[]
    while rest:
        if rest.startswith(':'): out.append(rest[1:]); break
        if ' ' in rest: x,rest=rest.split(' ',1); rest=rest.lstrip()
        else:x,rest=rest,''
        if x:out.append(x)
    return cmd,out
async def send(s,line): s.writer.write((line+'\r\n').encode()); await s.writer.drain()
def pref(s): return ':huddle %s'%s.nick if s.nick else ':huddle *'
def chan(c,name):
    if not name.startswith('#') or '/' not in name[1:]: return None
    slug,nm=name[1:].split('/',1)
    return c.execute('SELECT x.*,w.slug,w.name wname FROM channels x JOIN workspaces w ON w.id=x.workspace_id WHERE w.slug=? AND x.name=? AND x.is_dm=0',(slug,nm)).fetchone()
async def register(s):
    if s.registered or not s.nick or not s.uname:return
    if not s.auth:
        await send(s,f':huddle 464 {s.nick} :Password incorrect')
        return
    s.registered=True; n=s.nick; u=s.uname
    for line in [f'001 {n} :Welcome to the Huddle IRC gateway {n}!{u}@huddle',f'002 {n} :Your host is huddle',f'003 {n} :This server was created today',f'004 {n} huddle huddle-1.0 o nt',f'005 {n} CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server',f'422 {n} :MOTD File is missing']: await send(s,':huddle '+line)
async def names(s,c,x,name):
    ns=[]
    for q in CONNS:
        if q.registered and x['id'] in q.joined: ns.append(q.nick)
    await send(s,f':huddle 353 {s.nick} = {name} :{" ".join(ns)}')
    await send(s,f':huddle 366 {s.nick} {name} :End of /NAMES list')
def irc_access(c,x,uid):
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(x['workspace_id'],)).fetchone()
    if x['is_dm']:
        return bool(c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(x['id'],uid)).fetchone())
    r=role_of(c,w['id'],uid) if w else None
    return bool(c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(x['id'],uid)).fetchone()) or (not x['is_private'] and r in ('owner','admin','member'))
def irc_post(cid,uid,body,s):
    c=db(); x=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not x or x['is_archived'] or not irc_access(c,x,uid): c.close(); return None
    with tx(c):
        t=now(); eid=c.execute('SELECT COALESCE(MAX(event_id),0)+1 n FROM events WHERE channel_id=?',(cid,)).fetchone()['n']
        mid=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,event_id,created_at) VALUES(?,?,?,?,?,?)',(cid,uid,body,None,eid,t)).lastrowid
        import core
        for z in core.resolve_mentions(c,cid,uid,body): c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(mid,z))
        m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        frame=emit(c,cid,'message.created',{'message':core.message_obj(c,m)})
        c.execute('UPDATE messages SET event_id=? WHERE id=?',(frame['event_id'],mid))
    c.close(); return mid
async def irc_tail():
    c=db(); pos=c.execute('SELECT COALESCE(MAX(seq),0) n FROM events').fetchone()['n']; c.close()
    while True:
        try: await asyncio.wait_for(WAKE.wait(),.1)
        except asyncio.TimeoutError: pass
        WAKE.clear(); c=db()
        rows=c.execute("SELECT seq,channel_id,payload FROM events WHERE seq>? ORDER BY seq",(pos,)).fetchall(); c.close()
        for r in rows:
            pos=r['seq']
            try:
                f=__import__('json').loads(r['payload'])
                if f.get('type')=='message.created': await deliver(f)
            except Exception: pass
async def deliver(f):
    m=f.get('message',{}); mid=m.get('id'); info=SENT.pop(mid,None)
    if info: sender,prefix=info
    else:
        sender=None; prefix=m.get('author',{}).get('username','user')+'!'+m.get('author',{}).get('username','user')+'@huddle'
    c=db(); x=c.execute('SELECT x.*,w.slug FROM channels x JOIN workspaces w ON w.id=x.workspace_id WHERE x.id=?',(f['channel_id'],)).fetchone(); c.close()
    if not x:return
    name='#'+x['slug']+'/'+x['name']
    for q in list(CONNS):
        if q is not sender and q.registered and f['channel_id'] in q.joined:
            for line in m.get('body','').split('\n'):
                line=line.replace('\\r','')
                if line: await send(q,':'+prefix+' PRIVMSG '+name+' :'+line)

async def dispatch(s,cmd,a):
    target=s.nick or '*'
    known={'PASS','NICK','USER','PING','PONG','QUIT','JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'}
    if cmd not in known: await send(s,f':huddle 421 {target} {cmd} :Unknown command'); return
    if cmd=='QUIT': s.close=True; return
    if cmd=='PING': await send(s,':huddle PONG huddle :'+(a[0] if a else '')); return
    if cmd=='PONG': return
    if cmd=='PASS':
        if s.registered: await send(s,f':huddle 462 {target} :You may not reregister'); return
        if not a: await send(s,':huddle 461 * PASS :Not enough parameters'); return
        c=db(); r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(a[0],)).fetchone(); c.close()
        if not r: await send(s,':huddle 464 * :Password incorrect')
        else:s.auth=r
        await register(s); return
    if cmd=='NICK':
        if not a: await send(s,f':huddle 431 {target} :No nickname given'); return
        n=a[0]
        if not re.fullmatch(r'[A-Za-z0-9_\-\[\]\^`{}|]{1,30}',n): await send(s,f':huddle 432 {target} {n} :Erroneous nickname'); return
        if any(q is not s and q.nick and q.nick.lower()==n.lower() for q in CONNS): await send(s,f':huddle 433 {target} {n} :Nickname is already in use'); return
        old=s.nick; s.nick=n
        if old and s.registered: await send(s,f':{old}!{s.uname}@huddle NICK :{n}')
        await register(s); return
    if cmd=='USER':
        if s.registered: await send(s,f':huddle 462 {target} :You may not reregister'); return
        if not a: await send(s,f':huddle 461 {target} USER :Not enough parameters'); return
        s.uname=a[0]; await register(s); return
    if not s.registered:
        await send(s,f':huddle 451 {target} :You have not registered'); return
    c=db()
    if cmd=='JOIN':
        if not a: c.close(); await send(s,f':huddle 461 {target} JOIN :Not enough parameters'); return
        for name in a[0].split(','):
            x=chan(c,name)
            if not x: await send(s,f':huddle 403 {target} {name} :No such channel'); continue
            cm=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(x['id'],s.auth['id'])).fetchone()
            if x['is_archived'] or x['is_private'] and not cm: await send(s,f':huddle 403 {target} {name} :No such channel'); continue
            r=role_of(c,x['workspace_id'],s.auth['id'])
            if not cm and (r=='guest' or (not r and c.execute('SELECT join_mode FROM workspaces WHERE id=?',(x['workspace_id'],)).fetchone()['join_mode']!='open')): await send(s,f':huddle 403 {target} {name} :No such channel'); continue
            if not cm:
                with tx(c):
                    if not r:c.execute('INSERT INTO members VALUES(?,?,?,?)',(x['workspace_id'],s.auth['id'],'member',now()))
                    cur=c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?,?)',(x['id'],s.auth['id'],now()))
                    if cur.rowcount: emit(c,x['id'],'member.joined',{'user_id':s.auth['id'],'user':user_obj(s.auth)})
            s.joined[x['id']]=name; await send(s,f':{s.nick}!{s.uname}@huddle JOIN {name}'); await names(s,c,x,name)
        c.close(); return
    if cmd=='PRIVMSG':
        if len(a)<2: await send(s,f':huddle 461 {target} PRIVMSG :Not enough parameters'); c.close(); return
        name,text=a[0],a[1]
        if not name.startswith('#'): await send(s,f':huddle 401 {target} {name} :No such nick/channel'); c.close(); return
        if not text.strip(): await send(s,f':huddle 412 {target} :No text to send'); c.close(); return
        x=chan(c,name)
        if not x or x['id'] not in s.joined or x['is_archived'] or not irc_access(c,x,s.auth['id']):
            await send(s,f':huddle 404 {target} {name} :Cannot send to channel'); c.close(); return
        c.close(); mid=irc_post(x['id'],s.auth['id'],text,s)
        if mid:
            SENT[mid]=(s,s.nick+'!'+s.uname+'@huddle'); WAKE.set()
        return
    if cmd=='NAMES':
        if not a: await send(s,f':huddle 366 {target} * :End of /NAMES list'); c.close(); return
        x=chan(c,a[0])
        if x and x['id'] in s.joined: await names(s,c,x,a[0])
        else: await send(s,f':huddle 366 {target} {a[0]} :End of /NAMES list')
        c.close(); return
    if cmd=='WHO': await send(s,f':huddle 315 {target} {a[0] if a else ""} :End of /WHO list'); c.close(); return
    if cmd=='MODE':
        if not a: await send(s,f':huddle 461 {target} MODE :Not enough parameters'); c.close(); return
        x=chan(c,a[0])
        if x and x['id'] in s.joined: await send(s,f':huddle 324 {target} {a[0]} +nt')
        elif a[0].lower()==s.nick.lower(): await send(s,f':huddle 221 {target} +i')
        else: await send(s,f':huddle 403 {target} {a[0]} :No such channel')
        c.close(); return
    if cmd=='TOPIC':
        if not a: await send(s,f':huddle 461 {target} TOPIC :Not enough parameters'); c.close(); return
        x=chan(c,a[0])
        if not x or x['id'] not in s.joined: await send(s,f':huddle 403 {target} {a[0]} :No such channel')
        elif x['topic']: await send(s,f':huddle 332 {target} {a[0]} :{x["topic"]}')
        else: await send(s,f':huddle 331 {target} {a[0]} :No topic is set')
        c.close(); return
    if cmd=='LIST':
        await send(s,f':huddle 321 {target} Channel :Users Name')
        for x in c.execute('SELECT x.*,w.slug FROM channels x JOIN workspaces w ON w.id=x.workspace_id JOIN channel_members cm ON cm.channel_id=x.id WHERE cm.user_id=? ORDER BY x.id',(s.auth['id'],)):
            n=c.execute('SELECT COUNT(*) n FROM channel_members WHERE channel_id=?',(x['id'],)).fetchone()['n']; await send(s,f':huddle 322 {target} #{x["slug"]}/{x["name"]} {n} :{x["topic"]}')
        await send(s,f':huddle 323 {target} :End of /LIST'); c.close(); return
    c.close()
async def client(reader,writer):
    class S:pass
    s=S(); s.reader=reader;s.writer=writer;s.nick=None;s.uname=None;s.user=None;s.auth=None;s.registered=False;s.joined={};s.close=False;CONNS.add(s)
    try:
        while not s.close:
            line=await reader.readline()
            if not line:break
            z=parse(line.decode(errors='replace'))
            if z:
                try: await dispatch(s,*z)
                except Exception: pass
    finally: CONNS.discard(s); writer.close(); await writer.wait_closed()
async def main():
    global PARENT
    asyncio.create_task(irc_tail())
    server=await asyncio.start_server(client,'0.0.0.0',6667,reuse_address=True)
    async with server: await server.serve_forever()
if __name__=='__main__': asyncio.run(main())
