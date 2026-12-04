import asyncio,os
HOST='127.0.0.1'; PORT=6379; CHANNEL='huddle'; RETRY=.5; NODE=os.environ.get('NODE_ID','0')
PENDING=None; PUB=None; SUB=None; TASKS=[]
def resp(parts):
    return ('*%d\r\n'%len(parts))+''.join('$%d\r\n%s\r\n'%(len(str(x).encode()),str(x)) for x in parts)
def publish():
    if PENDING is not None: PENDING.set()
async def publisher():
    global PUB
    while True:
        await PENDING.wait(); PENDING.clear()
        try:
            r,w=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5)
            w.write(resp(['PUBLISH',CHANNEL,NODE]).encode()); await w.drain()
            await asyncio.wait_for(r.readline(),1)
            w.close()
            try: await w.wait_closed()
            except Exception: pass
            PUB=True
        except Exception:
            PUB=None
            await asyncio.sleep(RETRY)
async def subscriber(wake):
    while True:
        conn=None
        try:
            conn=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5)
            conn[1].write(resp(['SUBSCRIBE',CHANNEL]).encode()); await conn[1].drain()
            while True:
                data=await conn[0].read(4096)
                if not data: raise ConnectionError()
                wake()
        except Exception:
            if conn:
                try: conn[1].close()
                except Exception: pass
            await asyncio.sleep(RETRY)
def start(wake):
    global PENDING,TASKS
    PENDING=asyncio.Event()
    TASKS=[asyncio.get_running_loop().create_task(publisher()),asyncio.get_running_loop().create_task(subscriber(wake))]
    return TASKS
