import re, hashlib, secrets
from aiohttp import web
from core import db, tx, now, parse_body, fail, user_obj, user_by_id
routes=web.RouteTableDef()
@routes.post('/api/auth/register')
async def register(req):
    b=await parse_body(req)
    u=b.get('username'); p=b.get('password')
    if not isinstance(u,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',u) or not isinstance(p,str) or len(p)<8: fail(400,'invalid registration')
    display=b.get('display_name',u)
    if not isinstance(display,str): fail(400,'invalid display_name')
    salt=secrets.token_hex(16); h=hashlib.sha256((salt+p).encode()).hexdigest(); t=secrets.token_urlsafe(32)
    with tx() as c:
        try:
            c.execute('INSERT INTO users(username,display_name,password_salt,password_hash,created_at) VALUES(?,?,?,?,?)',(u,display,salt,h,now()))
        except Exception as e:
            if 'UNIQUE' in str(e): fail(409,'username already exists')
            raise
        uid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
        c.execute('INSERT INTO tokens(token,user_id,created_at) VALUES(?,?,?)',(t,uid,now()))
        r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
    return web.json_response({'user':user_obj(r),'token':t},status=201)
@routes.post('/api/auth/login')
async def login(req):
    b=await parse_body(req); u=b.get('username'); p=b.get('password')
    if not isinstance(u,str) or not isinstance(p,str): fail(400,'invalid login')
    r=db().execute('SELECT * FROM users WHERE username=?',(u,)).fetchone()
    if not r or hashlib.sha256((r['password_salt']+p).encode()).hexdigest()!=r['password_hash']: fail(401,'invalid credentials')
    t=secrets.token_urlsafe(32)
    with tx() as c: c.execute('INSERT INTO tokens(token,user_id,created_at) VALUES(?,?,?)',(t,r['id'],now()))
    return web.json_response({'user':user_obj(r),'token':t})
@routes.get('/api/auth/me')
async def me(req): return web.json_response({'user':user_obj(req['user'])})

@routes.get('/api/users/{id:[0-9]+}')
async def get_user(req):
    r=user_by_id(int(req.match_info['id']))
    if not r: fail(404,'user not found')
    return web.json_response({'user':user_obj(r)})
