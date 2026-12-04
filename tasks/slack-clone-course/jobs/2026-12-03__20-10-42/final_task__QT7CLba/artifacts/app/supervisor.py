import os,sys,signal,subprocess,time
BASE='/app'; os.makedirs('/app/data',exist_ok=True)
open('/app/data/supervisor.pid','w').write(str(os.getpid()))
subprocess.run(['sqlite3','/app/data/huddle.db'],input=open('/app/schema.sql','rb').read(),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL) if __import__('shutil').which('sqlite3') else None
children={}
def launch(kind):
    if kind=='redis':
        if not __import__('shutil').which('redis-server'): return
        p=subprocess.Popen(['redis-server','--port','6379','--save','', '--appendonly','no'],stdout=open('/tmp/huddle-redis.log','ab'),stderr=subprocess.STDOUT)
    elif kind=='irc':
        p=subprocess.Popen([sys.executable,'/app/irc.py'],stdout=open('/tmp/huddle-irc.log','ab'),stderr=subprocess.STDOUT)
    else:
        n=int(kind); env=os.environ.copy(); env.update(NODE_ID=str(n),PORT=str(8000+n))
        p=subprocess.Popen([sys.executable,'/app/server.py'],env=env,stdout=open(f'/tmp/huddle-node{n}.log','ab'),stderr=subprocess.STDOUT)
    children[kind]=p
for k in ['redis','0','1','2','irc']: launch(k)
def stop(*_):
    for p in children.values():
        try: p.terminate()
        except: pass
    raise SystemExit
signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
while True:
    for k,p in list(children.items()):
        if p.poll() is not None: launch(k)
    time.sleep(.5)
