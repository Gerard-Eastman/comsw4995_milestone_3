import json,base64,secrets,re
from aiohttp import web
from db import conn,now_iso
class HTTPError(Exception):
 def __init__(self,status,msg): self.status=status; self.msg=msg
@web.middleware
async def error_middleware(request,handler):
 try: return await handler(request)
 except HTTPError as e: return web.json_response({'error':e.msg},status=e.status)
 except Exception as e: return web.json_response({'error':str(e)},status=500)
async def read_json(r):
 try:return await r.json()
 except: raise HTTPError(400,'invalid json')
def user_to_json(x):
 return {k:x[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def require_user(r):
 h=r.headers.get('Authorization','')
 if not h.startswith('Bearer '): raise HTTPError(401,'unauthorized')
 x=conn.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(h[7:],)).fetchone()
 if not x: raise HTTPError(401,'unauthorized')
 return x
def parse_limit(r):
 try:n=int(r.query.get('limit','50'))
 except:raise HTTPError(400,'bad limit')
 if n<1 or n>200:raise HTTPError(400,'bad limit')
 return n
def encode_cursor(n):return base64.urlsafe_b64encode(json.dumps({'k':n}).encode()).decode()
def decode_cursor(s):
 try:return json.loads(base64.urlsafe_b64decode(s))['k']
 except:raise HTTPError(400,'bad cursor')
def emit_event(channel_id,kind,data):
 conn.execute('BEGIN IMMEDIATE')
 conn.execute('UPDATE channels SET last_event_id=last_event_id+1 WHERE id=?',(channel_id,))
 n=conn.execute('SELECT last_event_id FROM channels WHERE id=?',(channel_id,)).fetchone()[0]
 p={'type':kind,'event_id':n,'channel_id':channel_id,**data}
 conn.execute('INSERT INTO events(channel_id,event_id,payload) VALUES(?,?,?)',(channel_id,n,json.dumps(p)))
 conn.execute('COMMIT'); return n
def broadcast_global(payload): pass
