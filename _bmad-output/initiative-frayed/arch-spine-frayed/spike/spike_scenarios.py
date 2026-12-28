import spike_core as core,threading,queue,time
from spike_core import on_read as R,on_write as W,CHECKS
core.install()
from concurrent.futures import ThreadPoolExecutor
CHECKS.update({"cw":{"cr"},"mw":{"m1","m2"},"sw":{"sr"},"iw":{"ir"}})
class O: pass
def par(f,n=2,seq=False):
    ts=[threading.Thread(target=f) for _ in range(n)]
    for t in ts:
        t.start()
        if seq: time.sleep(.02)   # force non-overlap WITHOUT an ordering
    for t in ts:t.join()
def count(lock=None):
    o=O(); o.c=0
    def f():
        def b(): R(o,"c","cr"); v=o.c; W(o,"c","cw"); o.c=v+1
        if lock:
            with lock: b()
        else: b()
    return f
def dcl():
    o=O(); o.x=None; L=threading.Lock()
    def f():
        R(o,"x","m1")
        if o.x is None:
            with L:
                R(o,"x","m2")
                if o.x is None: W(o,"x","mw"); o.x=1
    return f
def split():
    d={}; L=threading.Lock()
    def f():
        with L: R(d,"k","sr"); m="k" not in d
        if m:
            with L: W(d,"k","sw"); d["k"]=1
    return f
def split_forced():
    # both miss, so both write; still sequential in time
    d={}; L=threading.Lock()
    def f():
        with L: R(d,"k","sr")
        with L: W(d,"k","sw"); d["k"]=1
    return f
def handoff():
    q=queue.Queue(); o=O(); o.i=0
    def inc(): R(o,"i","ir"); v=o.i; W(o,"i","iw"); o.i=v+1
    def a(): inc(); q.put(o)
    def b(): q.get(); inc()
    x,y=threading.Thread(target=a),threading.Thread(target=b); y.start();x.start();x.join();y.join()
def pool_handoff():
    # object passed between threads through a user-locked list (orders by lock only)
    L=threading.Lock(); pool=[]; o=O(); o.i=0
    def inc(): R(o,"i","ir"); v=o.i; W(o,"i","iw"); o.i=v+1
    def a():
        inc()
        with L: pool.append(o)
    def b():
        while True:
            with L:
                if pool: p=pool.pop();break
        inc()
    x,y=threading.Thread(target=a),threading.Thread(target=b); y.start();x.start();x.join();y.join()
def two_puts():
    # unrelated q.put calls must NOT order the counters
    q=queue.Queue(); o=O(); o.c=0
    def f(): R(o,"c","cr"); v=o.c; W(o,"c","cw"); o.c=v+1; q.put(1)
    par(f,seq=True)
def ex():
    f=count()
    with ThreadPoolExecutor(2) as p: [x.result() for x in [p.submit(f) for _ in range(4)]]
def ex_seq():
    f=count()
    with ThreadPoolExecutor(2) as p:
        for _ in range(4): p.submit(f).result()
cases=[("unlocked count",lambda:par(count()),1),("unlocked count, never overlapping",lambda:par(count(),seq=True),1),
("locked count",lambda:par(count(threading.Lock())),0),("double-checked locking",lambda:par(dcl(),4),0),
("split lock",lambda:par(split_forced(),seq=True),1),("queue hand-off",handoff,0),("hand-off via locked list",pool_handoff,0),
("two q.put don't order",two_puts,1),("executor concurrent",ex,1),("executor sequential via result()",ex_seq,0)]
bad=0
for n,f,want in cases:
    hits=0
    for _ in range(30): core.reset(); f(); hits+=bool(core.reports); k=set(r[0] for r in core.reports)
    ok=hits==(30 if want else 0); bad+=not ok
    print("ok " if ok else "BAD",f"{n}: reported {hits}/30 want {'30' if want else '0'}",k or "")
# cost
for n in (1,4):
    core.reset(); N=100000; o=[O() for _ in range(n)]
    def f(i):
        x=o[i]
        for _ in range(N): R(x,"c","cr"); W(x,"c","cw")
    T=[threading.Thread(target=f,args=(i,)) for i in range(n)]; t=time.perf_counter()
    [x.start() for x in T];[x.join() for x in T]
    print(n,"threads: us per tracked += :",round((time.perf_counter()-t)/N*1e6,2))
