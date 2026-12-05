"""Exact bounded integer experiments, with an independent exhaustive certificate checker."""
from __future__ import annotations
import ast
import itertools
import math
import operator
import re
from pathlib import Path

BINARY={ast.Add:operator.add,ast.Sub:operator.sub,ast.Mult:operator.mul,ast.Mod:operator.mod,
        ast.FloorDiv:operator.floordiv,ast.BitXor:operator.xor,ast.BitAnd:operator.and_,ast.BitOr:operator.or_}
COMPARE={ast.Eq:operator.eq,ast.NotEq:operator.ne,ast.Lt:operator.lt,ast.LtE:operator.le,ast.Gt:operator.gt,ast.GtE:operator.ge}
UNARY={ast.Not:operator.not_,ast.USub:operator.neg,ast.UAdd:operator.pos}


def expressions(plan):
    names=[v["name"] for v in plan["variables"]]
    if len(set(names))!=len(names) or not all(re.fullmatch(r"[a-z][a-z0-9_]*",n) for n in names):
        raise ValueError("整数枚举的变量名无效。")
    bounds=[(v["low"],v["high"]) for v in plan["variables"]]
    if not 1<=len(bounds)<=7 or any(type(x) is not int or abs(x)>10**6 for b in bounds for x in b):
        raise ValueError("整数枚举边界无效。")
    if any(a>b for a,b in bounds) or math.prod(b-a+1 for a,b in bounds)>1500000:
        raise ValueError("该有限区域超过单次实验可用资源。")
    trees=[]
    for key in ("hypothesis","conclusion"):
        tree=ast.parse(plan[key],mode="eval")
        if len(list(ast.walk(tree)))>120: raise ValueError("表达式过长。")
        for n in ast.walk(tree):
            if isinstance(n,ast.Constant):
                if type(n.value) not in (bool,int) or abs(n.value)>10**9: raise ValueError("仅支持有界整数常量。")
            elif isinstance(n,ast.Name):
                if n.id not in names: raise ValueError("表达式引用未声明的变量。")
            elif type(n) not in {ast.Expression,ast.Load,ast.BinOp,ast.UnaryOp,ast.BoolOp,ast.Compare,
                                 ast.And,ast.Or,*BINARY,*UNARY,*COMPARE}:
                raise ValueError("不支持的数学表达式："+type(n).__name__)
        trees.append(tree)
    return names,bounds,trees


def evaluate(node,values):
    if isinstance(node,ast.Constant): return node.value
    if isinstance(node,ast.Name): return values[node.id]
    if isinstance(node,ast.UnaryOp): return UNARY[type(node.op)](evaluate(node.operand,values))
    if isinstance(node,ast.BinOp): return BINARY[type(node.op)](evaluate(node.left,values),evaluate(node.right,values))
    if isinstance(node,ast.BoolOp):
        ops=(bool(evaluate(v,values)) for v in node.values)
        return all(ops) if isinstance(node.op,ast.And) else any(ops)
    if isinstance(node,ast.Compare):
        left=evaluate(node.left,values)
        for op,right in zip(node.ops,node.comparators):
            value=evaluate(right,values)
            if not COMPARE[type(op)](left,value): return False
            left=value
        return True
    raise ValueError("无效表达式。")


def run(plan,reference=False):
    names,bounds,trees=expressions(plan)
    if reference:
        predicates=[compile(t,"<validated arithmetic>","eval") for t in trees]
        def calc(i,env): return eval(predicates[i],{"__builtins__":{}},env)
    else:
        def calc(i,env): return evaluate(trees[i].body,env)
    tested=valid=fail=0
    witness=None
    for row in itertools.product(*(range(a,b+1) for a,b in bounds)):
        env=dict(zip(names,row))
        tested+=1
        if not calc(0,env): continue
        valid+=1
        if not calc(1,env):
            fail+=1
            if witness is None: witness=env
    return {"method":"integer_search","plan":plan,"tested":tested,"applicable":valid,"failing":fail,"witness":witness}


def verify(cert):
    other=run(cert["plan"],True)
    if any(cert.get(k)!=v for k,v in other.items()): return False
    smt=cert.get("smt",{})
    if smt.get("status")=="unsat": return other["failing"]==0
    if smt.get("status")=="sat":
        names,bounds,trees=expressions(cert["plan"])
        point=smt.get("witness",{})
        return (set(point)==set(names) and all(type(point[n]) is int and a<=point[n]<=b for n,(a,b) in zip(names,bounds))
                and bool(evaluate(trees[0].body,point)) and not evaluate(trees[1].body,point))
    return True


if __name__=="__main__":
    import sys,yaml
    cert=yaml.safe_load(Path(sys.argv[1]).read_text(encoding="utf-8"))
    ok=verify(cert)
    print("PASS" if ok else "REJECT")
    sys.exit(0 if ok else 1)
