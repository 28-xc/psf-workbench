"""Optional bounded-integer SMT witness. Exhaustive certificates remain independently checked."""
from __future__ import annotations
import ast
import os
from pathlib import Path
import sys

from . import finite_search


def witness(plan):
    path=Path(os.environ.get("LOCALAPPDATA","."))/"PSF/python313"
    if path.is_dir() and str(path) not in sys.path: sys.path.append(str(path))
    try: import z3
    except ImportError: return {"status":"unavailable"}
    names,bounds,trees=finite_search.expressions(plan)
    env={k:z3.Int(k) for k in names}
    def term(n):
        if isinstance(n,ast.Name): return env[n.id]
        if isinstance(n,ast.Constant): return n.value
        if isinstance(n,ast.BoolOp):
            children=[term(v) for v in n.values]
            return z3.And(*children) if isinstance(n.op,ast.And) else z3.Or(*children)
        if isinstance(n,ast.UnaryOp):
            v=term(n.operand)
            return z3.Not(v) if isinstance(n.op,ast.Not) else finite_search.UNARY[type(n.op)](v)
        if isinstance(n,ast.BinOp):
            if type(n.op) not in (ast.Add,ast.Sub,ast.Mult): raise ValueError("该算术使用精确枚举。")
            return finite_search.BINARY[type(n.op)](term(n.left),term(n.right))
        if isinstance(n,ast.Compare):
            left=term(n.left)
            items=[]
            for op,right in zip(n.ops,n.comparators):
                value=term(right)
                items.append(finite_search.COMPARE[type(op)](left,value))
                left=value
            return z3.And(*items)
        raise ValueError("不适用于整数 SMT。")
    solver=z3.Solver()
    solver.set(timeout=8000)
    for name,(a,b) in zip(names,bounds): solver.add(env[name]>=a,env[name]<=b)
    try: solver.add(term(trees[0].body),z3.Not(term(trees[1].body)))
    except ValueError as e: return {"status":"unsupported","reason":str(e)}
    status=solver.check()
    result={"engine":"Z3 "+z3.get_version_string(),"status":str(status)}
    if status==z3.sat:
        found={name:solver.model().eval(v,model_completion=True).as_long() for name,v in env.items()}
        ok=(all(a<=found[name]<=b for name,(a,b) in zip(names,bounds))
            and bool(finite_search.evaluate(trees[0].body,found)) and not finite_search.evaluate(trees[1].body,found))
        if not ok: raise ValueError("SMT 见证未通过独立整数复算。")
        result.update(witness=found,checked=True)
    return result
