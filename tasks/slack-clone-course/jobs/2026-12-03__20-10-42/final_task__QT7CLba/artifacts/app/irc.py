import asyncio,os,re,sys
from core import db,tx,now,emit,user_obj,role_of
CONNS=set(); sent={}; PARENT=os.getppid(); nick_re=re.compile(r'^[A-Za-z0-9_\-\[\]\\\^{}|`]{1,30}$')
def parse_line(line):
    line=line.rstrip('\r\n')
    if line.startswith(':') and ' ' in line: line=line.split(' ',1)[1]
    if not line:return '',[]
    parts=[]; rest=line
    while rest:
        if rest.startswith(':'): parts.append(rest[1:]); break
        if ' ' in rest:
            a,rest=rest.split(' ',1); rest=rest.lstrip(); parts.append(a)
        else: parts.append(rest); break
    return (parts[0].upper() if parts else ''),parts[1:]
async def send(c,text): c.w.write((text+'\r\n').encode('utf-8')); await c.w.drain()
def reply(c,code,rest): return send(c,':huddle '+code+' '+(c.nick or '*')+' '+rest)
def chan(name):
    if not name.startswith('#') or '/' not in name[1:]: return None
    slug,n=name[1:].split('/',1)
    return db().execute('SELECT c.*,w.slug,w.name wsname FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?',(slug,n)).fetchone()
async def register(c):
    if c.nick and c.username and not c.user and not c.registered:
        await reply(c,'464',':Password incorrect')
        return
    if c.user and c.nick and c.username and not c.registered:
        c.registered=True
        for x in [('001',':Welcome to the Huddle IRC gateway '+c.nick+'!'+c.username+'@huddle'),('002',':Your host is huddle'),('003',':This server was created today'),('004','huddle huddle-1.0 o nt'),('005','CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server'),('422',':MOTD File is missing')]: await reply(c,x[0],x[1])
async def names(c,n):
    if n not in c.joined: return
    ids=db().execute('SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid',(c.joined[n],)).fetchall()
    ns=[x.nick for x in CONNS if n in x.joined and x.nick]
    await reply(c,'353','= '+n+' :'+ ' '.join(ns))
    await reply(c,'366',n+' :End of /NAMES list')

def irc_post(chid,uid,body):
    from core import can_access,resolve_mentions,message_obj
    ch=db().execute('SELECT * FROM channels WHERE id=?',(chid,)).fetchone()
    if not ch or ch['is_archived'] or not can_access(uid,chid): return None
    with tx() as c:
        t=now(); c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)',(chid,uid,body,None,t))
        mid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
        resolve_mentions(c,mid,body,uid,chid)
        r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        eid,frame=emit(c,chid,'message.created',{'message':message_obj(r)})
        c.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,mid))
    return mid
async def deliver(row):
    frame=__import__('json').loads(row['payload']); m=frame.get('message',{})
    sent_info=sent.pop(m.get('id'),None)
    sender=sent_info[0] if sent_info else None
    author=db().execute('SELECT username FROM users WHERE id=?',(m.get('author_id'),)).fetchone()
    prefix=sent_info[1] if sent_info else ((author['username'] if author else 'user')+'!'+(author['username'] if author else 'user')+'@huddle')
    ch=db().execute('SELECT c.name,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(row['channel_id'],)).fetchone()
    if not ch:return
    name='#'+ch['slug']+'/'+ch['name']
    for c in list(CONNS):
        if sender is not None and c is sender: continue
        if row['channel_id'] in c.joined.values():
            for line in m.get('body','').split('\n'):
                line=line.replace('\r','')
                if line: 
                    try: await send(c,':'+prefix+' PRIVMSG '+name+' :'+line)
                    except: pass
async def irc_tail():
    pos=db().execute('SELECT COALESCE(MAX(seq),0) n FROM events').fetchone()['n']
    while True:
        rows=db().execute("SELECT seq,channel_id,payload FROM events WHERE seq>? AND kind='message.created' ORDER BY seq",(pos,)).fetchall()
        for r in rows:
            pos=r['seq']; await deliver(r)
        await asyncio.sleep(.1)

async def dispatch(c,cmd,p):
    if cmd=='PASS':
        if c.registered: return await reply(c,'462',':You may not reregister')
        if not p:return await send(c,':huddle 461 * PASS :Not enough parameters')
        r=db().execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(p[0],)).fetchone()
        if r:c.user=r
        else: await send(c,':huddle 464 * :Password incorrect')
        return await register(c)
    if cmd=='NICK':
        if not p:return await reply(c,'431',':No nickname given')
        n=p[0]
        if not nick_re.fullmatch(n):return await reply(c,'432',n+' :Erroneous nickname')
        if any(x is not c and x.nick and x.nick.lower()==n.lower() for x in CONNS):return await reply(c,'433',n+' :Nickname is already in use')
        old=c.nick;c.nick=n
        if c.registered: await send(c,':'+old+'!'+c.username+'@huddle NICK :'+n)
        await register(c);return
    if cmd=='USER':
        if c.registered:return await reply(c,'462',':You may not reregister')
        if not p:return await reply(c,'461','USER :Not enough parameters')
        c.username=p[0]; await register(c);return
    if cmd=='PING':
        return await send(c,':huddle PONG huddle :'+(p[-1] if p else ''))
    if cmd=='PONG':return
    if cmd=='QUIT': raise EOFError
    if cmd not in ('JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'):
        return await reply(c,'421',cmd+' :Unknown command')
    if not c.registered:return await reply(c,'451',':You have not registered')
    if cmd in ('JOIN','TOPIC','MODE') and not p:return await reply(c,'461',cmd+' :Not enough parameters')
    if cmd=='JOIN':
        for n in p[0].split(','):
            ch=chan(n)
            if not ch:
                await reply(c,'403',n+' :No such channel')
                continue
            joined=db().execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],c.user['id'])).fetchone()
            if not joined:
                if ch['is_private'] or ch['is_dm'] or ch['is_archived'] or role_of(c.user['id'],ch['workspace_id'])=='guest': return await reply(c,'403',n+' :No such channel')
                role=role_of(c.user['id'],ch['workspace_id'])
                if role is None:
                    w=db().execute('SELECT join_mode FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
                    if not w or w['join_mode']!='open':return await reply(c,'403',n+' :No such channel')
                with tx() as x:
                    if role is None:x.execute('INSERT INTO members VALUES(?,?,?,?)',(ch['workspace_id'],c.user['id'],'member',now()))
                    x.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?,?)',(ch['id'],c.user['id'],now()))
                    emit(x,ch['id'],'member.joined',{'user_id':c.user['id'],'user':user_obj(c.user)})
            c.joined[n]=ch['id']; await send(c,':'+c.nick+'!'+c.username+'@huddle JOIN '+n); await names(c,n)
        return
    if cmd=='PRIVMSG':
        if len(p)<2:return await reply(c,'461','PRIVMSG :Not enough parameters')
        target,body=p[0],p[1]
        if not body.strip():return await reply(c,'412',':No text to send')
        if not target.startswith('#'):return await reply(c,'401',target+' :No such nick/channel')
        if target not in c.joined:return await reply(c,'404',target+' :Cannot send to channel')
        mid=irc_post(c.joined[target],c.user['id'],body)
        if mid is None:return await reply(c,'404',target+' :Cannot send to channel')
        sent[mid]=(c,c.nick+'!'+c.username+'@huddle')
        return
    if cmd=='NAMES':
        if not p:return await reply(c,'366','* :End of /NAMES list')
        if p[0] in c.joined:return await names(c,p[0])
        return await reply(c,'366',p[0]+' :End of /NAMES list')
    if cmd=='WHO':return await reply(c,'315',(p[0] if p else '*')+' :End of /WHO list')
    if cmd=='MODE':
        n=p[0]
        if n.startswith('#') and n in c.joined:return await reply(c,'324',n+' +nt')
        if not n.startswith('#'):return await reply(c,'221','+i')
        return await reply(c,'403',n+' :No such channel')
    if cmd=='TOPIC':
        n=p[0]
        if n not in c.joined:return await reply(c,'403',n+' :No such channel')
        r=db().execute('SELECT topic FROM channels WHERE id=?',(c.joined[n],)).fetchone()
        return await reply(c,'332',n+' :'+r['topic']) if r and r['topic'] else await reply(c,'331',n+' :No topic is set')
    if cmd=='LIST':
        await reply(c,'321','Channel :Users Name')
        for r in db().execute('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id JOIN channel_members cm ON cm.channel_id=c.id WHERE cm.user_id=? ORDER BY c.id',(c.user['id'],)):
            count=db().execute('SELECT COUNT(*) n FROM channel_members WHERE channel_id=?',(r['id'],)).fetchone()['n']
            await reply(c,'322','#'+r['slug']+'/'+r['name']+' '+str(count)+' :'+r['topic'])
        return await reply(c,'323',':End of /LIST')
async def client(r,w):
    c=type('C',(),{})(); c.r=r;c.w=w;c.user=None;c.nick=None;c.username=None;c.registered=False;c.joined={};CONNS.add(c)
    try:
        while True:
            line=await r.readline()
            if not line:break
            cmd,p=parse_line(line.decode(errors='replace')); await dispatch(c,cmd,p)
    except (EOFError,ConnectionError,asyncio.IncompleteReadError):pass
    finally: CONNS.discard(c);w.close();await w.wait_closed()
async def main():
    global PARENT
    s=await asyncio.start_server(client,'0.0.0.0',6667,reuse_address=True)
    asyncio.create_task(irc_tail())
    async with s: await s.serve_forever()
if __name__=='__main__':asyncio.run(main())
