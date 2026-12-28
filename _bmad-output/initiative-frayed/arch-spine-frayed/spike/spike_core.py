"""Throwaway: sequence detection with two clocks (full = locks+handoffs, weak = handoffs only)."""
import _thread, threading, sys, itertools
from collections import namedtuple
raw=_thread.allocate_lock
_tls=threading.local(); _tids=itertools.count(1); _spans=itertools.count(1)
Ev=namedtuple("Ev","tid c full weak held site kind")
class TS:
    __slots__=("tid","c","full","weak","held","reads","ident")
    def __init__(s): s.tid=next(_tids); s.c=1; s.full={}; s.weak={}; s.held={}; s.reads={}
def ts():
    t=getattr(_tls,"t",None)
    if t is None: t=_tls.t=TS()
    return t
def join(a,b):
    if not b or a is b: return a
    r=dict(a)
    for k,v in b.items():
        if r.get(k,0)<v: r[k]=v
    return r
def out(t):  # snapshot incl. self, then tick
    f={**t.full,t.tid:t.c}; w={**t.weak,t.tid:t.c}; t.c+=1; return f,w
def ev(t,site,kind): return Ev(t.tid,t.c,t.full,t.weak,dict(t.held),site,kind)
class Sync:
    __slots__=("full","weak","m")
    def __init__(s): s.full={}; s.weak={}; s.m=raw()
    def send(s):
        f,w=out(ts())
        with s.m: s.full=join(s.full,f); s.weak=join(s.weak,w)
    def recv(s):
        t=ts()
        with s.m: f,w=s.full,s.weak
        t.full=join(t.full,f); t.weak=join(t.weak,w)
CHECKS={}   # write/use site -> set of check sites
SH=64; shards=[({},raw()) for _ in range(SH)]
reports=set()
def reset(): 
    reports.clear(); [d.clear() for d,_ in shards]
def loc(o,k): return (id(o),k)
def on_read(o,k,site):
    t=ts(); t.reads[(loc(o,k),site)]=(next(_spans),ev(t,site,"R"))
def verdict(r,w,e,e_later):
    """r..w region, e remote write"""
    def unordered(which):
        if e_later: return getattr(e,which).get(w.tid,0)<w.c
        return getattr(r,which).get(e.tid,0)<e.c
    if unordered("full"): return "unsynchronised"
    common=[l for l in r.held if l in w.held]
    if common and all(r.held[l]!=w.held[l] for l in common) and any(l in e.held for l in common) and unordered("weak"): return "split-lock"
def on_write(o,k,site,kind="SET",init=False):
    t=ts(); L=loc(o,k); w=ev(t,site,kind)
    cs=[t.reads[(L,c)] for c in CHECKS.get(site,()) if (L,c) in t.reads]
    r=max(cs,key=lambda x:x[0])[1] if cs else None
    if init: return
    d,m=shards[hash(L)%SH]
    with m:
        W,R=d.setdefault(L,({},{}))
        if r:
            for e in W.values():
                if e.tid!=t.tid and (v:=verdict(r,w,e,False)): reports.add((v,r.site,w.site,e.site))
        for rr,rw in R.values():
            if rw.tid!=t.tid and (v:=verdict(rr,rw,w,True)): reports.add((v,rr.site,rw.site,w.site))
        W[(t.tid,site)]=w
        if r: R[(t.tid,site)]=(r,w)
# --- patches: user-visible locks tracked, stdlib-internal ones raw; hand-offs semantic
RealLock=threading.Lock
INTERNAL={"threading","queue","concurrent.futures.thread","concurrent.futures._base","logging"}
class TLock:
    def __init__(s): s._l=raw(); s._s=Sync()
    def acquire(s,blocking=True,timeout=-1):
        ok=s._l.acquire(blocking,timeout)
        if ok:
            t=ts(); s._full(t); t.held[id(s)]=next(_spans)
        return ok
    def _full(s,t):
        with s._s.m: f=s._s.full
        t.full=join(t.full,f)
    def release(s):
        t=ts(); t.held.pop(id(s),None); f={**t.full,t.tid:t.c}; t.c+=1
        with s._s.m: s._s.full=join(s._s.full,f)
        s._l.release()
    def locked(s): return s._l.locked()
    __enter__=acquire
    def __exit__(s,*a): s.release()
class LockMeta(type):
    def __call__(cls):
        return raw() if sys._getframe(1).f_globals.get("__name__") in INTERNAL else TLock()
    def __instancecheck__(cls,o): return isinstance(o,(TLock,RealLock))
class Lock(metaclass=LockMeta): pass
def install():
    import queue, concurrent.futures as cf
    threading.Lock=Lock
    T=threading.Thread; st,run,jn=T.start,T.run,T.join
    def start(s):
        s._fr=Sync(); s._fe=Sync(); s._fr.send()
        orig=s.run
        def r():
            s._fr.recv()
            try: orig()
            finally: s._fe.send()
        s.run=r; st(s)
    def j(s,timeout=None):
        jn(s,timeout)
        if not s.is_alive() and hasattr(s,"_fe"): s._fe.recv()
    T.start,T.join=start,j
    def ho(cls,snd,rcv):
        def sy(o): return o.__dict__.setdefault("_frs",Sync())
        a,b=getattr(cls,snd),getattr(cls,rcv)
        def S(o,*x,**k): sy(o).send(); return a(o,*x,**k)
        def G(o,*x,**k): v=b(o,*x,**k); sy(o).recv(); return v
        setattr(cls,snd,S); setattr(cls,rcv,G)
    ho(queue.Queue,"put","get"); ho(threading.Event,"set","wait"); ho(cf.Future,"set_result","result")
    sub=cf.ThreadPoolExecutor.submit
    def submit(s,fn,*a,**k):
        y=Sync(); y.send()
        def w(*a,**k): y.recv(); return fn(*a,**k)
        return sub(s,w,*a,**k)
    cf.ThreadPoolExecutor.submit=submit
