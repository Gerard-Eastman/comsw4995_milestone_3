import asyncio, json, sqlite3, secrets, re
DB='/app/data/huddle.sqlite3'
clients={}
def db():
    c=sqlite3.connect(DB,timeout=30);c.row_factory=sqlite3.Row;return c
def send(w,line):
    try:w.write((line+'\r\n').encode())
    except:pass
async def broadcast_events():
    seen=set()
    while True:
        try:
            c=db()
            rows=c.execute('select e.channel_id,e.event_id,e.payload,w.slug,ch.name from events e join channels ch on ch.id=e.channel_id join workspaces w on w.id=ch.workspace_id order by e.rowid').fetchall()
            c.close()
            for r in rows:
                key=(r['channel_id'],r['event_id'])
                if key in seen:continue
                seen.add(key)
                try:p=json.loads(r['payload'])
                except:continue
                if r['kind'] if 'kind' in r.keys() else False: pass
                body=p.get('message',{}).get('body')
                author=p.get('message',{}).get('author',{})
                if body is None:continue
                target='#'+r['slug']+'/'+r['name']
                for w,chans,nick in list(clients.values()):
                    if target in chans:
                        send(w,':'+author.get('username','web')+'!user@localhost PRIVMSG '+target+' :'+body)
                        await w.drain()
        except Exception: pass
        await asyncio.sleep(.15)
async def client(reader,writer):
    nick='guest'; token=None; registered=False; chans=set(); key=id(writer); clients[key]=(writer,chans,nick)
    try:
        while not reader.at_eof():
            raw=await reader.readline()
            if not raw:break
            line=raw.decode(errors='ignore').strip()
            if not line:continue
            z=line.split(' ',2);cmd=z[0].upper()
            if cmd=='PASS' and len(z)>1: token=z[1]
            elif cmd=='NICK' and len(z)>1:
                proposed=z[1]
                if any(v[2]==proposed and v[0] is not writer for v in clients.values()):
                    send(writer,':huddle 433 * '+proposed+' :Nickname is already in use');await writer.drain();continue
                nick=proposed;clients[key]=(writer,chans,nick)
            elif cmd=='USER' and token:
                c=db();ok=c.execute('select 1 from tokens where token=?',(token,)).fetchone();c.close()
                if not ok:send(writer,':huddle 464 '+nick+' :Password incorrect');await writer.drain();continue
                registered=True
                for n,text in [('001','Welcome'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1.0 o o'),('005','CHANTYPES=# :are supported')]:
                    send(writer,':huddle '+n+' '+nick+' :'+text)
                send(writer,':huddle 422 '+nick+' :MOTD File is missing')
            elif cmd=='PING':
                send(writer,'PONG '+(z[1] if len(z)>1 else ':huddle'))
            elif cmd=='JOIN' and len(z)>1 and registered:
                target=z[1];c=db();row=c.execute("select c.id from channels c join workspaces w on w.id=c.workspace_id where '#'||w.slug||'/'||c.name=?",(target,)).fetchone();c.close()
                if not row:send(writer,':huddle 403 '+nick+' '+target+' :No such channel')
                else:
                    chans.add(target);clients[key]=(writer,chans,nick);send(writer,':'+nick+'!user@localhost JOIN '+target);send(writer,':huddle 332 '+nick+' '+target+' :');send(writer,':huddle 353 '+nick+' = '+target+' :'+nick);send(writer,':huddle 366 '+nick+' '+target+' :End of /NAMES list.')
            elif cmd in ('NAMES','WHO','LIST') and len(z)>1:
                target=z[1];send(writer,':huddle 353 '+nick+' = '+target+' :'+nick);send(writer,':huddle 366 '+nick+' '+target+' :End of /NAMES list.')
            elif cmd=='PRIVMSG' and len(z)>2 and registered:
                target=z[1];body=z[2][1:] if z[2].startswith(':') else z[2];c=db();row=c.execute("select c.id,u.id from channels c join workspaces w on w.id=c.workspace_id join users u on u.id=t.user_id join tokens t on t.user_id=u.id where '#'||w.slug||'/'||c.name=? and t.token=?",(target,token)).fetchone()
                if row:
                    ts=__import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
                    c.execute('insert into messages(channel_id,author_id,body,created_at) values(?,?,?,?)',(row[0],row[1],body,ts))
                    mid=c.execute('select last_insert_rowid()').fetchone()[0];eid=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(row[0],)).fetchone()[0]
                    msg={'id':mid,'channel_id':row[0],'author_id':row[1],'body':body,'parent_id':None,'reply_count':0,'created_at':ts,'edited_at':None,'files':[],'reactions':[],'mentions':[]}
                    c.execute('insert into events values(?,?,?,?)',(row[0],eid,'message.created',json.dumps({'message':msg})));c.commit();c.close()
                else:
                    if row is None:send(writer,':huddle 403 '+nick+' '+target+' :Cannot send to channel')
            elif cmd=='TOPIC' and len(z)>1:send(writer,':huddle 331 '+nick+' '+z[1]+' :No topic is set')
            elif cmd=='QUIT':break
            elif cmd not in ('PASS','NICK','USER','PONG'):send(writer,':huddle 421 '+nick+' '+cmd+' :Unknown command')
            await writer.drain()
    except (ConnectionResetError, asyncio.IncompleteReadError):pass
    finally:
        clients.pop(key,None);writer.close()
        try:await writer.wait_closed()
        except:pass
async def main():
    asyncio.create_task(broadcast_events())
    server=await asyncio.start_server(client,'0.0.0.0',6667)
    async with server:await server.serve_forever()
asyncio.run(main())
