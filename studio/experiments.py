"""Exact finite Boolean truth-table experiments. Can also be run on its own."""
from __future__ import annotations
import argparse
import json
from pathlib import Path


def walsh(mask,n):
    a=[1-2*((mask>>x)&1) for x in range(1<<n)]
    step=1
    while step<len(a):
        for i in range(0,len(a),2*step):
            for j in range(i,i+step):
                a[j],a[j+step]=a[j]+a[j+step],a[j]-a[j+step]
        step*=2
    return a


def test(mask,n,kind):
    size=1<<n
    if kind=="balance": return mask.bit_count()*2==size
    if kind=="derivative_balance":
        return all(sum(((mask>>x)^(mask>>(x^a)))&1 for x in range(size))*2==size for a in range(1,size))
    spectrum=walsh(mask,n)
    if kind=="bent": return all(x*x==size for x in spectrum)
    if kind=="walsh": return sum(x*x for x in spectrum)==size*size
    raise ValueError(kind)


def search(n,kind):
    if not 1<=n<=4: raise ValueError("精确真值表枚举支持 1 至 4 个输入变量。")
    size=1<<n
    yes=no=0
    first=None
    for mask in range(1<<size):
        if test(mask,n,kind): yes+=1
        else:
            no+=1
            if first is None: first=mask
    return {"method":kind,"variables":n,"tables":yes+no,"satisfying":yes,"failing":no,
            "witness":None if first is None else {"mask":first,"values":[(first>>i)&1 for i in range(size)]}}


def verify(cert):
    # Independently enumerate in product order, using a direct character sum instead of FWHT.
    import itertools
    n=cert["variables"]
    if type(n) is not int or not 1<=n<=4: return False
    size=1<<n
    method=cert["method"]
    def holds(v):
        if method=="balance": return v.count(1)==v.count(0)
        if method=="derivative_balance": return all(sum(v[i]!=v[i^a] for i in range(size))==size//2 for a in range(1,size))
        sp=[sum((-1)**(v[x]+(x&w).bit_count()) for x in range(size)) for w in range(size)]
        if method=="walsh": return sum(x*x for x in sp)==size**2
        if method=="bent": return all(x*x==size for x in sp)
        raise ValueError(method)
    passed=sum(holds(v) for v in itertools.product((0,1),repeat=size))
    w=cert["witness"]
    return (cert["tables"]==2**size and cert["satisfying"]==passed and cert["failing"]==2**size-passed
            and ((w is None and cert["failing"]==0) or
                 (isinstance(w,dict) and len(w["values"])==size and set(w["values"])<={0,1}
                  and sum(x<<i for i,x in enumerate(w["values"]))==w["mask"] and not holds(w["values"]))))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("kind",choices=["balance","bent","derivative_balance","walsh"])
    p.add_argument("variables",type=int)
    args=p.parse_args()
    cert=search(args.variables,args.kind)
    print(json.dumps(cert,ensure_ascii=False))
    raise SystemExit(0 if verify(cert) else 1)
