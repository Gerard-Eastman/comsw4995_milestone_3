import os, sys, signal, subprocess, time, sqlite3
BASE='/app'; os.makedirs('/app/data',exist_ok=True)
c=sqlite3.connect('/app/data/huddle.db'); c.executescript(open('/app/schema.sql').read());
try:
 c.execute('ALTER TABLE files ADD COLUMN message_id INTEGER'); c.execute('ALTER TABLE files ADD COLUMN pos INTEGER')
except sqlite3.OperationalError: pass
c.close()
children={}
def launch(kind,cmd,env=None,log=None):
    out=open(log,'ab') if log else subprocess.DEVNULL
    children[kind]=subprocess.Popen(cmd,env=env or os.environ.copy(),stdout=out,stderr=out)
def start_all():
    if subprocess.call(['sh','-c','command -v redis-server >/dev/null 2>&1'])==0:
        launch('redis',['redis-server','--bind','127.0.0.1','--port','6379','--save','""','--appendonly','no'],log='/tmp/huddle-redis.log')
    if os.path.exists('/app/irc.py'):
        launch('irc',[sys.executable,'/app/irc.py'],os.environ.copy(),'/tmp/huddle-irc.log')
    for n in range(3):
        e=os.environ.copy(); e.update(NODE_ID=str(n),PORT=str(8000+n))
        launch('node'+str(n),[sys.executable,'/app/server.py'],e,'/tmp/huddle-node%d.log'%n)
def stop(*_):
    for p in children.values():
        if p.poll() is None: p.terminate()
    raise SystemExit
signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
open('/app/data/supervisor.pid','w').write(str(os.getpid()))
start_all()
while True:
    for k,p in list(children.items()):
        if p.poll() is not None:
            if k=='redis':
                launch(k,['redis-server','--bind','127.0.0.1','--port','6379','--save','""','--appendonly','no'],log='/tmp/huddle-redis.log')
            elif k=='irc':
                launch(k,[sys.executable,'/app/irc.py'],os.environ.copy(),'/tmp/huddle-irc.log')
            elif k.startswith('node'):
                n=int(k[-1]); e=os.environ.copy(); e.update(NODE_ID=str(n),PORT=str(8000+n))
                launch(k,[sys.executable,'/app/server.py'],e,'/tmp/huddle-node%d.log'%n)
    time.sleep(.5)
