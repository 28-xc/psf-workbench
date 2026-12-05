"""Power maps over GF(2^m) with a fixed polynomial basis and exact DDT verification."""
from __future__ import annotations
from collections import Counter


def remainder(n,d):
    while n and n.bit_length()>=d.bit_length():
        n ^= d << (n.bit_length()-d.bit_length())
    return n


def evaluate(m,exponent,modulus,independent=False):
    if not 1<=m<=8 or not 1<=exponent<=65535 or modulus.bit_length()!=m+1 or not modulus&1:
        raise ValueError("要求 1≤m≤8，幂指数在 1～65535，模多项式次数为 m 且常数项为 1。")
    for degree in range(1,m//2+1):
        if any(remainder(modulus,d)==0 for d in range((1<<degree)|1,1<<(degree+1),2)):
            raise ValueError("给定的二元多项式可约。")
    size=1<<m
    def multiply(a,b):
        if independent:
            poly=0
            for bit in range(m):
                if (b>>bit)&1: poly ^= a<<bit
            return remainder(poly,modulus)
        c=0
        while b:
            if b&1: c^=a
            b>>=1
            a<<=1
            if a&size: a ^= modulus
        return c
    def power(x):
        n=exponent if not independent or x==0 else 1+(exponent-1)%(size-1)
        y=1
        while n:
            if n&1: y=multiply(y,x)
            x=multiply(x,x)
            n>>=1
        return y
    table=[power(x) for x in range(size)]
    rows=[]
    for a in range(1,size):
        if independent:
            frequencies=Counter(table[x]^table[x^a] for x in reversed(range(size)))
            row=[frequencies[b] for b in range(size)]
        else:
            row=[0]*size
            for x in range(size): row[table[x^a]^table[x]]+=1
        rows.append(row)
    maximum=max(max(row) for row in rows)
    a=next(i+1 for i,row in enumerate(rows) if maximum in row)
    b=rows[a-1].index(maximum)
    return {"method":"field_ddt","degree":m,"power":exponent,"modulus":modulus,"table":table,
            "ddt_nonzero":rows,"differential_uniformity":maximum,"is_permutation":len(set(table))==size,
            "witness":{"a":a,"b":b,"inputs":[x for x in range(size) if table[x^a]^table[x]==b]}}


def verify(cert):
    result=evaluate(cert["degree"],cert["power"],cert["modulus"],True)
    return all(cert.get(k)==v for k,v in result.items())


if __name__=="__main__":
    import sys,yaml
    from pathlib import Path
    cert=yaml.safe_load(Path(sys.argv[1]).read_text(encoding="utf-8"))
    ok=verify(cert)
    print("PASS" if ok else "REJECT")
    sys.exit(0 if ok else 1)
