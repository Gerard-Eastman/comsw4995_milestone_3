import sqlite3, os, json, base64, hashlib, secrets, re
from datetime import datetime, timezone
DB_PATH='/app/data/huddle.db'
ON_COMMIT=[]
_EMITTED=False
def db():
    os.makedirs('/app/data',exist_ok=True)
    c=sqlite3.connect(DB_PATH, isolation_level=None, check_same_thread=False)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA journal_mode=WAL'); c.execute('PRAGMA busy_timeout=10000')
    return c
def tx(c):
    class C:
        def __enter__(s):
            global _EMITTED
            _EMITTED=False; c.execute('BEGIN IMMEDIATE'); return c
        def __exit__(s,t,v,b):
            global _EMITTED
            if t: c.execute('ROLLBACK')
            else:
                c.execute('COMMIT')
                if _EMITTED:
                    for f in ON_COMMIT:
                        try: f()
                        except Exception: pass
    return C()
class Failure(Exception):
    def __init__(self,status,msg): self.status=status; self.msg=msg
def fail(status,msg): raise Failure(status,msg)
def now(): return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:23]+'Z'
def parse_body(req):
    async def p():
        if not req.content_length: return {}
        try: x=await req.json()
        except Exception: fail(400,'invalid json')
        if not isinstance(x,dict): fail(400,'object required')
        return x
    return p()
def is_int(x): return isinstance(x,int) and not isinstance(x,bool)
def as_id(x): return int(x) if (is_int(x) or isinstance(x,str) and x.isdigit()) else None
def user_obj(r):
    return {'id':int(r['id']),'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def user_by_id(c,i): return c.execute('SELECT * FROM users WHERE id=?',(i,)).fetchone()
def ws_obj(r): return {'id':int(r['id']),'slug':r['slug'],'name':r['name'],'owner_id':int(r['owner_id']),'join_mode':r['join_mode']}
def channel_obj(r): return {'id':int(r['id']),'workspace_id':int(r['workspace_id']),'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived'])}
def role_of(c,w,u):
    r=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w,u)).fetchone()
    return r['role'] if r else None
def head(c,ch):
    r=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(ch,)).fetchone(); return int(r['n'])
def emit(c,ch,kind,fields):
    global _EMITTED
    _EMITTED=True
    eid=head(c,ch)+1; payload={'type':kind,'event_id':eid,'channel_id':int(ch),**fields}
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(ch,eid,kind,json.dumps(payload)))
    return payload
def message_obj(c,r):
    a=user_by_id(c,r['author_id'])
    rs=[]; by={}
    for x in c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(r['id'],)):
        if x['emoji'] not in by:
            by[x['emoji']]={'emoji':x['emoji'],'count':0,'user_ids':[]}; rs.append(by[x['emoji']])
        by[x['emoji']]['count']+=1; by[x['emoji']]['user_ids'].append(int(x['user_id']))
    fs=[]
    for x in c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE message_id=? ORDER BY pos',(r['id'],)): fs.append({'id':int(x['id']),'uploader_id':int(x['uploader_id']),'filename':x['filename'],'content_type':x['content_type'],'size':int(x['size']),'created_at':x['created_at']})
    return {'id':int(r['id']),'channel_id':int(r['channel_id']),'author_id':int(r['author_id']),'author':user_obj(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('SELECT COUNT(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':fs,'reactions':rs,'mentions':[int(x['user_id']) for x in c.execute('SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid',(r['id'],))]}
def enc_cursor(x): return base64.urlsafe_b64encode(json.dumps(x).encode()).decode().rstrip('=')
def dec_cursor(x):
    try: return json.loads(base64.urlsafe_b64decode(x+'='*((4-len(x)%4)%4)))
    except: fail(400,'invalid cursor')
def hashpw(p,s): return hashlib.pbkdf2_hmac('sha256',p.encode(),s.encode(),120000).hex()
def token(): return secrets.token_urlsafe(24)

def resolve_mentions(c, channel_id, author_id, body):
    import re
    out=[]
    w=c.execute('SELECT workspace_id FROM channels WHERE id=?',(channel_id,)).fetchone()
    if not w: return out
    toks=re.findall(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])',body)
    for tok in toks:
        ids=[]
        g=c.execute('SELECT id FROM groups WHERE workspace_id=? AND handle=?',(w['workspace_id'],tok)).fetchone()
        if g:
            ids=[int(x['user_id']) for x in c.execute('SELECT gm.user_id FROM group_members gm JOIN channel_members cm ON cm.user_id=gm.user_id AND cm.channel_id=? WHERE gm.group_id=? ORDER BY gm.rowid',(channel_id,g['id']))]
        else:
            name=tok.split('-',1)[0]
            if name=='channel':
                ids=[int(x['user_id']) for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid',(channel_id,))]
            elif name=='here':
                ids=[int(x['user_id']) for x in c.execute('SELECT cm.user_id FROM channel_members cm JOIN presence p ON p.user_id=cm.user_id WHERE cm.channel_id=? GROUP BY cm.user_id ORDER BY cm.rowid',(channel_id,))]
            else:
                u=c.execute('SELECT id FROM users WHERE username=?',(name,)).fetchone()
                if u and c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['workspace_id'],u['id'])).fetchone(): ids=[int(u['id'])]
        for uid in ids:
            if uid!=author_id and uid not in out: out.append(uid)
    return out
def read_state(c,user_id,channel_id):
    r=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(user_id,channel_id)).fetchone()
    last=int(r['last_read_event_id']) if r else 0
    q=c.execute('''SELECT COUNT(*) n FROM messages m WHERE m.channel_id=? AND m.deleted=0 AND COALESCE(m.event_id,0)>?''',(channel_id,last)).fetchone()
    q2=c.execute('''SELECT COUNT(*) n FROM messages m JOIN mentions x ON x.message_id=m.id WHERE m.channel_id=? AND m.deleted=0 AND COALESCE(m.event_id,0)>? AND x.user_id=?''',(channel_id,last,user_id)).fetchone()
    return {'channel_id':int(channel_id),'last_read_event_id':last,'unread_count':int(q['n']),'mention_count':int(q2['n'])}

def emit_global(c,frame):
    global _EMITTED
    _EMITTED=True
    r=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=0').fetchone()
    eid=int(r['n'])+1
    frame=dict(frame)
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(0,eid,frame['type'],json.dumps(frame)))
    return frame
