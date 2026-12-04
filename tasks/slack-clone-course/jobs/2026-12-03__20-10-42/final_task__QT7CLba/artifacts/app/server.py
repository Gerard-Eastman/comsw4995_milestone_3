import os,sys,json,asyncio,traceback,importlib,secrets
from aiohttp import web,WSMsgType
from core import db,AppError,user_obj,head,is_int,as_id
NODE_ID=int(os.environ.get('NODE_ID','0')); PORT=int(os.environ.get('PORT','8000'))
PUBLIC={'/api/health','/api/auth/register','/api/auth/login'}
sockets=[]
@web.middleware
async def mw(req,handler):
    try:
        if req.path.startswith('/api/') and req.path not in PUBLIC:
            h=req.headers.get('Authorization',''); token=h[7:] if h.lower().startswith('bearer ') else None
            if not token and req.path=='/api/ws': token=req.query.get('token')
            if not token: raise AppError(401,'unauthorized')
            r=db().execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(token,)).fetchone()
            if not r: raise AppError(401,'unauthorized')
            req['user']=r
        return await handler(req)
    except AppError as e: return web.json_response({'error':e.msg},status=e.status)
    except web.HTTPException as e: return web.json_response({'error':e.reason},status=e.status)
    except Exception as e:
        traceback.print_exc()
        return web.json_response({'error':'internal: '+repr(e)},status=500)
async def health(req): return web.json_response({'status':'ok','node_id':NODE_ID})
async def index(req):
    p='/app/static/index.html'
    return web.Response(text=open(p).read() if os.path.exists(p) else '<html><body>Huddle</body></html>',content_type='text/html')
def err(text,cid=None):
    x={'type':'error','error':text}
    if cid is not None: x['channel_id']=cid
    return x
def allowed(uid,c):
    return not c['is_private'] or db().execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(c['id'],uid)).fetchone()
async def ws_handler(req):
    ws=web.WebSocketResponse(); await ws.prepare(req)
    conn_id=str(NODE_ID)+':'+secrets.token_hex(8)
    with db():
        db().execute('INSERT INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)',(conn_id,req['user']['id'],NODE_ID))
    q=asyncio.Queue(); subs={}; sockets.append((ws,q,subs))
    async def writer():
        while not ws.closed:
            x=await q.get()
            try: await ws.send_json(x)
            except: break
    wt=asyncio.create_task(writer())
    try:
        async for m in ws:
            if m.type!=WSMsgType.TEXT: continue
            cid=None
            try:
                x=json.loads(m.data)
                if not isinstance(x,dict): raise ValueError()
                typ=x.get('type'); raw=x.get('channel_id')
                cid=as_id(raw) if raw is not None else None
                if raw is not None and cid is None: raise ValueError()
                if typ not in ('subscribe','resume') or cid is None: await q.put(err('invalid frame',cid)); continue
                c=db().execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
                if not c: await q.put(err('unknown channel',cid)); continue
                if not allowed(req['user']['id'],c): await q.put(err('forbidden',cid)); continue
                if typ=='subscribe':
                    h=head(cid)
                    if cid not in subs: subs[cid]=h
                    await q.put({'type':'subscribed','channel_id':cid,'head_event_id':h})
                else:
                    k=x.get('since_event_id')
                    if not is_int(k): await q.put(err('invalid since_event_id',cid)); continue
                    h=head(cid); earliest=max(1,h-999)
                    subs[cid]=h
                    rows=db().execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? AND event_id<=? ORDER BY event_id',(cid,max(k,earliest-1),h)).fetchall()
                    if k+1<earliest: await q.put({'type':'resume.gap','channel_id':cid,'earliest_event_id':earliest})
                    for r in rows: await q.put(json.loads(r['payload']))
                    await q.put({'type':'resumed','channel_id':cid,'head_event_id':h})
            except Exception:
                await q.put(err('invalid frame',cid))
                continue
    finally:
        sockets[:] = [x for x in sockets if x[0] is not ws]
        db().execute('DELETE FROM presence WHERE conn_id=?',(conn_id,))
        wt.cancel()
    return ws
async def tail_loop():
    pos=db().execute('SELECT COALESCE(MAX(seq),0) n FROM events').fetchone()['n']
    while True:
        rows=db().execute('SELECT seq,channel_id,event_id,payload FROM events WHERE seq>? ORDER BY seq',(pos,)).fetchall()
        for r in rows:
            pos=r['seq']; frame=json.loads(r['payload'])
            for ws,q,subs in list(sockets):
                if ws.closed:
                    continue
                if int(r['channel_id'])==0:
                    await q.put(frame)
                elif r['channel_id'] in subs and int(r['event_id'])>int(subs[r['channel_id']]):
                    subs[r['channel_id']]=int(r['event_id']); await q.put(frame)
        await asyncio.sleep(.05)
async def startup(app):
    app['tail']=asyncio.create_task(tail_loop())
async def cleanup(app):
    app['tail'].cancel()
app=web.Application(middlewares=[mw],client_max_size=67108864); app.on_startup.append(startup); app.on_cleanup.append(cleanup)
app.router.add_get('/api/health',health); app.router.add_get('/',index); app.router.add_get('/api/ws',ws_handler)
for name in ('api_auth','api_workspaces','api_channels','api_messages','api_features','api_static'):
    try: app.add_routes(importlib.import_module(name).routes)
    except ModuleNotFoundError: pass
if __name__=='__main__': web.run_app(app,host='127.0.0.1',port=PORT)
