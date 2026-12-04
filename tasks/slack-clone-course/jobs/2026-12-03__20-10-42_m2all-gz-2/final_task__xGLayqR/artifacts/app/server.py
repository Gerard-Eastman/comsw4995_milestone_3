import os, traceback, json, asyncio
import notify
from aiohttp import web
from core import db, Failure, as_id
from api_auth import routes as auth_routes
from api_workspaces import routes as workspace_routes
from api_channels import routes as channel_routes
from api_messages import routes as message_routes
from api_features import routes as feature_routes
from api_static import routes as static_routes
NODE=int(os.environ.get('NODE_ID','0'))
routes=web.RouteTableDef()
@routes.get('/api/health')
async def health(req): return web.json_response({'status':'ok','node_id':NODE})
async def mw(app,handler):
    async def m(req):
        try:
            if req.path.startswith('/api/') and req.path!='/api/health' and req.path not in ('/api/auth/register','/api/auth/login'):
                raw=req.headers.get('Authorization','')
                supplied = raw[7:] if raw.lower().startswith('bearer ') else (req.query.get('token','') if req.path=='/api/ws' else '')
                if not supplied: return web.json_response({'error':'unauthorized'},status=401)
                c=db(); r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(supplied,)).fetchone(); c.close()
                if not r: return web.json_response({'error':'unauthorized'},status=401)
                req['user']=r
            return await handler(req)
        except Failure as e: return web.json_response({'error':e.msg},status=e.status)
        except web.HTTPException as e: return web.json_response({'error':e.reason},status=e.status)
        except Exception as e:
            traceback.print_exc(); return web.json_response({'error':'internal: '+repr(e)},status=500)
    return m
WAKE=asyncio.Event()
SOCKETS=[]
ALL=[]
async def tail_loop():
    c=db()
    pos=c.execute('SELECT COALESCE(MAX(seq),0) n FROM events').fetchone()['n']
    c.close()
    while True:
        try:
            c=db()
            rows=c.execute('SELECT seq,channel_id,event_id,payload FROM events WHERE seq>? ORDER BY seq',(pos,)).fetchall()
            c.close()
            for row in rows:
                pos=row['seq']; frame=json.loads(row['payload'])
                if int(row['channel_id'])==0:
                    for state in list(ALL): await state['q'].put(frame)
                    continue
                for state in list(SOCKETS):
                    if frame['channel_id'] in state['subs'] and frame['event_id']>state['subs'][frame['channel_id']]:
                        state['subs'][frame['channel_id']]=frame['event_id']
                        await state['q'].put(frame)
        except Exception:
            pass
        try: await asyncio.wait_for(WAKE.wait(),.1)
        except asyncio.TimeoutError: pass
        WAKE.clear()

def ws_error(text,channel=None):
    x={'type':'error','error':text}
    if channel is not None: x['channel_id']=channel
    return x

async def ws_handler(req):
    c=db(); uid=req['user']['id']; c.execute('CREATE TABLE IF NOT EXISTS presence (conn_id TEXT PRIMARY KEY, user_id INTEGER, node_id INTEGER)'); import uuid
    conn_id=str(NODE)+':'+str(uuid.uuid4()); c.execute('DELETE FROM presence WHERE node_id=?',(NODE,)); c.execute('INSERT INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)',(conn_id,uid,NODE)); c.close()
    ws=web.WebSocketResponse()
    await ws.prepare(req)
    q=asyncio.Queue(); state={'q':q,'subs':{}}
    SOCKETS.append(state)
    ALL.append(state)
    async def writer():
        while True:
            x=await q.get()
            await ws.send_json(x)
    wt=asyncio.create_task(writer())
    try:
        async for msg in ws:
            if msg.type!=web.WSMsgType.TEXT: continue
            try: d=json.loads(msg.data)
            except Exception:
                await q.put(ws_error('invalid json')); continue
            if not isinstance(d,dict) or d.get('type') not in ('subscribe','resume'):
                await q.put(ws_error('unknown type')); continue
            ci=as_id(d.get('channel_id'))
            if ci is None:
                await q.put(ws_error('invalid channel_id')); continue
            c=db(); x=c.execute('SELECT * FROM channels WHERE id=?',(ci,)).fetchone()
            if not x:
                c.close(); await q.put(ws_error('unknown channel',ci)); continue
            role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(x['workspace_id'],uid)).fetchone()
            cm=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ci,uid)).fetchone()
            if x['is_private'] and not cm:
                c.close(); await q.put(ws_error('forbidden',ci)); continue
            if d['type']=='subscribe':
                h=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(ci,)).fetchone()['n']; c.close()
                if ci not in state['subs']: state['subs'][ci]=int(h)
                await q.put({'type':'subscribed','channel_id':ci,'head_event_id':int(h)})
            else:
                k=d.get('since_event_id')
                if not isinstance(k,int) or isinstance(k,bool):
                    c.close(); await q.put(ws_error('invalid since_event_id',ci)); continue
                rows=c.execute('SELECT event_id,payload FROM events WHERE channel_id=? ORDER BY event_id',(ci,)).fetchall()
                h=int(rows[-1]['event_id']) if rows else 0; earliest=max(1,h-999)
                state['subs'][ci]=h
                if k+1<earliest: await q.put({'type':'resume.gap','channel_id':ci,'earliest_event_id':earliest})
                for r in rows:
                    if int(r['event_id'])>max(k,earliest-1): await q.put(json.loads(r['payload']))
                c.close()
                await q.put({'type':'resumed','channel_id':ci,'head_event_id':h})
    finally:
        if state in SOCKETS: SOCKETS.remove(state)
        if state in ALL: ALL.remove(state)
        wt.cancel()
        c=db(); c.execute('DELETE FROM presence WHERE conn_id=?',(conn_id,)); c.close()
    return ws

async def index(req):
    p='/app/static/index.html'
    if os.path.exists(p): return web.Response(text=open(p).read(),content_type='text/html')
    return web.Response(text='<h1>Huddle</h1>',content_type='text/html')
app=web.Application(middlewares=[mw],client_max_size=67108864)
app.add_routes(routes); app.add_routes(auth_routes); app.add_routes(workspace_routes); app.add_routes(channel_routes); app.add_routes(message_routes); app.add_routes(feature_routes); app.add_routes(static_routes)
app.router.add_get('/api/ws',ws_handler)
app.router.add_get('/',index)
async def on_startup(app):
    app['tail']=asyncio.create_task(tail_loop())
    notify.start(WAKE.set)
    import core
    core.ON_COMMIT.append(WAKE.set); core.ON_COMMIT.append(notify.publish)
async def on_cleanup(app): app['tail'].cancel()
app.on_startup.append(on_startup); app.on_cleanup.append(on_cleanup)
if __name__=='__main__': web.run_app(app,host='127.0.0.1',port=int(os.environ.get('PORT','8000')))

