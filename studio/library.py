"""Retrieve Lean declarations locally and materialize the verified cross-project library."""
from __future__ import annotations
from pathlib import Path
import re
import json
import shutil
import subprocess
import threading

from .common import write,yaml_file,digest,now
from .kernel import NS,configured_prelude,Kernel,ALLOWED_AXIOMS

_LOCK=threading.Lock()


def lookup(kernel, statement, name_hint=""):
    rg=shutil.which("rg")
    if not rg: return []
    words=re.findall(r"[A-Za-z][A-Za-z_]{2,}",statement+" "+name_hint)
    boring={"theorem","forall","fun","let","the","not","prop","type","true","false","mathlib","and","with"}
    parts=[p.lower() for w in words for p in re.split(r"_|(?<=[a-z])(?=[A-Z])",w)]
    terms=list(dict.fromkeys(p for p in parts if p not in boring and len(p)>=3))
    specific=[p for p in terms if p not in ("nat","bool","int","fin","finset","list","real")]
    chosen=(specific or terms)[:7]
    if not chosen: return []
    pattern=r"^\s*(?:protected |private |public )?(?:theorem|lemma)\s+[\w.']*(?:"+"|".join(map(re.escape,chosen))+r")[\w.']*"
    results=[]
    roots=[kernel.lean.parent.parent/"src/lean/Init/Data",kernel.cache/".lake/packages/mathlib/Mathlib"]
    for root in roots:
        if not root.is_dir(): continue
        proc=subprocess.run([rg,"--no-heading","--color","never","-n","-i","-m","2","-g","*.lean",pattern,"."],
                            cwd=root,capture_output=True,encoding="utf-8",errors="replace",timeout=35)
        if proc.returncode not in (0,1): continue
        for line in proc.stdout.splitlines():
            match=re.match(r"(.+?):(\d+):(.+)",line)
            if match:
                file,number,decl=match.groups()
                results.append({"source":root.name+"/"+file.lstrip(".\\/").replace("\\","/"),
                                "line":int(number),"declaration":decl.strip()[:380]})
    return sorted(results,key=lambda r:(-sum(t in r['declaration'].lower() for t in chosen),len(r["declaration"])))[:20]


def export_library(store):
    from .engine import closure
    namespace, prelude = configured_prelude()
    with _LOCK, store.conn() as db:
        db.execute("BEGIN IMMEDIATE")
        items=[json.loads(r[0]) for r in db.execute("SELECT body FROM knowledge ORDER BY rowid")]
        ordered=closure([x["name"] for x in items],items)
        dest = store.root / namespace / (namespace + ".lean") if namespace else store.root / "Lean库" / "PSF.lean"
        header = "import Mathlib\n\n" + (prelude + "\n\n" if prelude else "")
        write(dest,header+"namespace "+NS+"\n\n"+
              "\n\n".join(x["declaration"] for x in ordered)+"\n\nend "+NS+"\n")
        return dest


def verify_library(store):
    kernel=Kernel()
    path=export_library(store)
    source=path.read_text(encoding="utf-8")
    prelude, learned = source.split("namespace " + NS + "\n", 1)
    namespace, _ = configured_prelude()
    declarations = r"^(?:theorem|lemma) ([A-Za-z][A-Za-z0-9_']*)(?=\s|:)"
    names = [namespace + "." + name for name in re.findall(declarations, prelude, re.M)] if namespace else []
    names += [NS + "." + name for name in re.findall(declarations, learned, re.M)]
    src=path.with_name("库复核.lean")
    write(src,source+"\n"+"\n".join("#print axioms "+n for n in names)+"\n")
    code,log=kernel.execute(src)
    reports=re.findall(r"'([^']+)' (?:depends on axioms:\s*\[([^\]]*)\]|does not depend on any axioms)",log)
    axioms={name:sorted(a.strip() for a in values.split(",") if a.strip()) for name,values in reports}
    if code or set(names)!=set(axioms) or any(set(a)-ALLOWED_AXIOMS for a in axioms.values()):
        raise ValueError("可信库独立重建失败。"+log[-1400:])
    yaml_file(path.with_name("库复核.yaml"),{"rechecked":now(),"lean":kernel.version,"mathlib":kernel.pins["mathlib"],
              "source_sha256":digest(source.encode()),"declarations":axioms})
    return len(names)
