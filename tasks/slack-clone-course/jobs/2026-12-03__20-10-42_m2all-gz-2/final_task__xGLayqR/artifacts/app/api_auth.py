import re, secrets, sqlite3
from aiohttp import web
from core import db, tx, now, parse_body, user_obj, user_by_id, hashpw, token, fail
routes=web.RouteTableDef()
@routes.post('/api/auth/register')
async def register(req):
    b=await parse_body(req); u=b.get('username'); p=b.get('password')
    if not isinstance(u,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',u) or not isinstance(p,str) or len(p)<8: fail(400,'invalid registration')
    c=db(); s=secrets.token_hex(16)
    try:
        with tx(c):
            cur=c.execute('INSERT INTO users(username,display_name,password_salt,password_hash,created_at) VALUES(?,?,?,?,?)',(u,b.get('display_name') if isinstance(b.get('display_name'),str) else u,s,hashpw(p,s),now()))
            uid=cur.lastrowid; t=token(); c.execute('INSERT INTO tokens(token,user_id) VALUES(?,?)',(t,uid))
    except sqlite3.IntegrityError:
        c.close(); fail(409,'username already exists')
    r=user_by_id(c,uid); c.close(); return web.json_response({'user':user_obj(r),'token':t},status=201)
@routes.post('/api/auth/login')
async def login(req):
    b=await parse_body(req); u=b.get('username'); p=b.get('password')
    if not isinstance(u,str) or not isinstance(p,str): fail(400,'invalid login')
    c=db(); r=c.execute('SELECT * FROM users WHERE username=?',(u,)).fetchone()
    if not r or hashpw(p,r['password_salt'])!=r['password_hash']: c.close(); fail(401,'invalid credentials')
    t=token(); c.execute('INSERT INTO tokens(token,user_id) VALUES(?,?)',(t,r['id'])); c.close()
    return web.json_response({'user':user_obj(r),'token':t})
@routes.get('/api/auth/me')
async def me(req): return web.json_response({'user':user_obj(req['user'])})

@routes.get('/api/users/{id:[0-9]+}')
async def get_user(req):
    c=db(); r=user_by_id(c,int(req.match_info['id']))
    if not r: c.close(); fail(404,'user not found')
    out=user_obj(r); c.close(); return web.json_response({'user':out})
