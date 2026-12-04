import os, sqlite3, json, base64, hashlib, secrets, re
from datetime import datetime, timezone
DB_PATH='/app/data/huddle.db'
_conn=None
def db():
    global _conn
    if _conn is None:
        os.makedirs('/app/data',exist_ok=True)
        _conn=sqlite3.connect(DB_PATH,check_same_thread=False,isolation_level=None)
        _conn.row_factory=sqlite3.Row
        _conn.execute('PRAGMA journal_mode=WAL')
        _conn.execute('PRAGMA busy_timeout=10000')
    return _conn
class AppError(Exception):
    def __init__(self,status,msg): self.status=status; self.msg=msg
def fail(status,msg): raise AppError(status,msg)
def tx():
    class C:
        def __enter__(self):
            db().execute('BEGIN IMMEDIATE'); return db()
        def __exit__(self,t,v,b):
            if t: db().execute('ROLLBACK')
            else: db().execute('COMMIT')
    return C()
def now(): return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:23]+'Z'
def parse_body(req):
    async def go():
        if not req.can_read_body: return {}
        raw=await req.read()
        if not raw: return {}
        try: x=json.loads(raw)
        except: fail(400,'invalid json')
        if not isinstance(x,dict): fail(400,'body must be object')
        return x
    return go()
def is_int(x): return isinstance(x,int) and not isinstance(x,bool)
def as_id(x): return int(x) if (is_int(x) or isinstance(x,str) and x.isdigit()) else None
def user_obj(r):
    return {'id':int(r['id']),'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def user_by_id(i): return db().execute('SELECT * FROM users WHERE id=?',(i,)).fetchone()
def ws_obj(r): return {'id':int(r['id']),'slug':r['slug'],'name':r['name'],'owner_id':int(r['owner_id']),'join_mode':r['join_mode']}
def channel_obj(r):
    return {'id':int(r['id']),'workspace_id':int(r['workspace_id']),'name':r['name'],'topic':r['topic'] or '','is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'is_archived':bool(r['is_archived'])}
def role_of(uid,wid):
    r=db().execute('SELECT role FROM members WHERE user_id=? AND workspace_id=?',(uid,wid)).fetchone()
    return r['role'] if r else None
def can_access(uid,cid):
    r=db().execute('SELECT c.workspace_id,c.is_private,m.user_id FROM channels c LEFT JOIN channel_members m ON m.channel_id=c.id AND m.user_id=? WHERE c.id=?',(uid,cid)).fetchone()
    return bool(r and (r['user_id'] is not None or not r['is_private'] and role_of(uid,r['workspace_id'])))
def head(cid):
    r=db().execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(cid,)).fetchone(); return int(r['n'])
def emit(c,cid,kind,fields):
    eid=head(cid)+1
    frame={'type':kind,'event_id':eid,'channel_id':int(cid)}; frame.update(fields)
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(cid,eid,kind,json.dumps(frame)))
    return eid,frame
def enc_cursor(name,last): return base64.urlsafe_b64encode(json.dumps({'n':name,'i':last},separators=(',',':')).encode()).decode().rstrip('=')
def dec_cursor(cur,name):
    if not cur:return None
    try:
        x=json.loads(base64.urlsafe_b64decode(cur+'='*(-len(cur)%4))); assert x['n']==name and is_int(x['i']); return x['i']
    except: fail(400,'invalid cursor')
def read_state(uid,cid):
    r=db().execute('SELECT * FROM read_state WHERE user_id=? AND channel_id=?',(uid,cid)).fetchone()
    last=int(r['last_read_event_id']) if r else 0
    rows=db().execute('SELECT m.event_id FROM messages m WHERE m.channel_id=? AND m.deleted=0 AND m.event_id>?',(cid,last)).fetchall()
    unread=len(rows)
    mention=db().execute('SELECT COUNT(*) n FROM mentions x JOIN messages m ON m.id=x.message_id WHERE x.user_id=? AND m.channel_id=? AND m.deleted=0 AND m.event_id>?',(uid,cid,last)).fetchone()['n']
    return {'channel_id':int(cid),'last_read_event_id':last,'unread_count':int(unread),'mention_count':int(mention)}
def message_obj(r):
    u=user_by_id(r['author_id'])
    reactions=[]
    for q in db().execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(r['id'],)):
        item=next((x for x in reactions if x['emoji']==q['emoji']),None)
        if item is None:
            item={'emoji':q['emoji'],'count':0,'user_ids':[]}; reactions.append(item)
        item['user_ids'].append(int(q['user_id'])); item['count']+=1
    return {'id':int(r['id']),'channel_id':int(r['channel_id']),'author_id':int(r['author_id']),'author':user_obj(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':db().execute('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n'],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files_of(r['id']),'reactions':reactions,'mentions':[int(x['user_id']) for x in db().execute('SELECT user_id FROM mentions WHERE message_id=? AND user_id<>? ORDER BY rowid',(r['id'],r['author_id']))]}
def resolve_mentions(c,mid,body,author,cid):
    ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    seen=[]
    for m in re.finditer(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])',body):
        token=m.group(1); ids=[]
        g=c.execute('SELECT id FROM groups WHERE workspace_id=? AND handle=?',(ch['workspace_id'],token)).fetchone()
        if g:
            ids=[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(g['id'],))]
        else:
            base=token.split('-',1)[0]
            if base=='channel':
                ids=[x['user_id'] for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid',(cid,))]
            elif base=='here':
                ids=[x['user_id'] for x in c.execute('SELECT cm.user_id FROM channel_members cm JOIN presence p ON p.user_id=cm.user_id WHERE cm.channel_id=? GROUP BY cm.user_id ORDER BY cm.rowid',(cid,))]
            else:
                r=c.execute('SELECT id FROM users WHERE username=? AND id IN (SELECT user_id FROM members WHERE workspace_id=?)',(base,ch['workspace_id'])).fetchone()
                if r: ids=[r['id']]
        for uid in ids:
            uid=int(uid)
            if uid != int(author) and uid not in seen:
                seen.append(uid)
                c.execute('INSERT OR IGNORE INTO mentions VALUES(?,?)',(mid,uid))
    c.execute('DELETE FROM mentions WHERE message_id=? AND user_id=?',(mid,int(author)))
def file_obj(r):
    return {'id':int(r['id']),'uploader_id':int(r['uploader_id']),'filename':r['filename'],'content_type':r['content_type'],'size':int(r['size']),'created_at':r['created_at']}
def files_of(mid):
    return [file_obj(r) for r in db().execute('SELECT * FROM files WHERE message_id=? ORDER BY pos',(mid,))]
def emit_global(c,frame):
    r=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=0').fetchone()
    eid=int(r['n'])+1
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(0,?,?,?)',(eid,frame['type'],json.dumps(frame)))
    return eid
def emit_global(c,frame):
    r=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=0').fetchone()
    eid=int(r['n'])+1
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(0,?,?,?)',(eid,frame['type'],json.dumps(frame)))
    return eid
