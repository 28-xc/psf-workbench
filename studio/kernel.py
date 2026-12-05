from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from textwrap import indent

from .common import DATA, HERE, PSF, Hold, digest, scratch_dir, write, yaml_file
from .scheduling import verification_slot
from run import ALLOWED_AXIOMS, LeanGate, check_fragment

NS = "CryptographyReproduction.PSF"
BAD = re.compile(r"\b(?:sorryAx|implementedBy|unsafeCast|ofReduceBool|extern|evalTerm|liftIO|as_aux_lemma|initialize|partial|decreasing_by|set_option|run_[A-Za-z_]+)\b|(?:^|[^\w])(?:IO|Lean|System|Lake)\.|[#`«»]|/[-*]|-/|--")
NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*\Z")


def configured_prelude():
    path = os.environ.get("PSF_LEAN_PRELUDE")
    if not path:
        return "", ""
    source = Path(path).read_text(encoding="utf-8-sig").removeprefix("import Mathlib").strip()
    namespace = re.search(r"^namespace ([A-Za-z][A-Za-z0-9_]*)[ \t]*$", source, re.M)
    if namespace is None:
        raise ValueError("PSF_LEAN_PRELUDE must declare a top-level Lean namespace.")
    return namespace[1], source


def library_prelude(text):
    namespace, source = configured_prelude()
    return source + "\n\n" if namespace and namespace + "." in text else ""


def fragment(text, proof=False):
    check_fragment(text,proof)
    if BAD.search(text) or '"' in text or len(text)>45000:
        raise ValueError("候选片段超出允许的数学声明和证明语法。")


def proposition_block(prop):
    # Lean's layout rule depends on columns. Put every model-supplied term at its own baseline.
    return "(\n"+indent(prop,"  ")+"\n)"


def referenced_context(context, text):
    """Keep named declarations and their checked dependencies in their original order."""
    needed = set(re.findall(r"\w+", text))
    selected = []
    for i in range(len(context) - 1, -1, -1):
        entry = context[i]
        if entry["name"] not in needed:
            continue
        selected.append(entry)
        if "dependencies" in entry:
            needed.update(entry["dependencies"])
            needed.update(re.findall(r"\w+", entry["declaration"]))
        else:
            # Older workshop receipts omit the dependency list. Preserve this lemma's scope.
            needed.update(prior["name"] for prior in context[:i])
    selected.reverse()
    return selected


def explicit_context_requested(directory):
    if os.environ.get("PSF_LEAN_EXPLICIT_CONTEXT") == "1":
        return True
    # Codex can start a workshop with a filtered environment. Its files still identify the study.
    projects = DATA/"课题"
    folder = directory.resolve()
    if not folder.is_relative_to(projects) or folder == projects:
        return False
    project = projects/folder.relative_to(projects).parts[0]
    return (project/"08_研究记录"/"运行诊断"/"Lean显式依赖.txt").is_file()


class Kernel:
    def __init__(self,lean=None,project=None):
        source = PSF / "lean"
        def revisions(location):
            manifest = json.loads((location / "lake-manifest.json").read_bytes())
            return {package["name"]: package["rev"] for package in manifest["packages"]}
        self.pins = revisions(source)
        expected=(source/"lean-toolchain").read_text(encoding="utf-8").strip()
        name=expected.replace("/","--").replace(":","---")
        self.lean=Path(lean or os.environ.get("PSF_LEAN",Path.home()/".elan/toolchains"/name/"bin/lean.exe")).resolve()
        override=project or os.environ.get("PSF_LEAN_PROJECT")
        candidates = [override or source]
        for candidate in filter(None,candidates):
            p=Path(candidate)
            marker=p/"dependency-project.txt"
            cache=Path(marker.read_text(encoding="utf-8-sig").strip()) if marker.is_file() else p
            if (cache/".lake/packages/mathlib/.lake/build/lib/lean/Mathlib.olean").is_file():
                if revisions(p)==self.pins and revisions(cache)==self.pins: break
        else: raise Hold("找不到匹配的 mathlib 编译缓存。请在 lean 目录执行 lake exe cache get，或设置 PSF_LEAN_PROJECT。")
        self.cache=cache.resolve()
        self.env=os.environ.copy()
        self.env["LEAN_PATH"]=os.pathsep.join(str(self.cache/".lake/packages"/x/".lake/build/lib/lean") for x in self.pins)
        self.env.pop("LEAN_SRC_PATH",None)
        self.env["LEAN_SYSROOT"]=str(self.lean.parent.parent)
        self.version=subprocess.check_output([str(self.lean),"--version"],text=True,timeout=15).strip()
        if not re.search(r"version 4\.19\.0(?:,|\))",self.version): raise Hold("需要 Lean 4.19.0。")
        self.parser=LeanGate(self.lean,Path("."),["Mathlib"])

    def execute(self,path):
        source = str(path.resolve())
        try:
            with verification_slot(source):
                with tempfile.TemporaryDirectory(prefix="psf-kernel-", dir=scratch_dir()) as empty:
                    r=subprocess.run([sys.executable,"-I","-B",str(HERE/"lean_worker.py"),str(self.lean),source],
                                     cwd=empty,env={**self.env,"PSF_LEAN_ADMISSION_PATH":source},
                                     stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=180,
                                     encoding="utf-8",errors="replace")
        except (OSError, subprocess.TimeoutExpired) as e: raise Hold("Lean 验证未完成："+str(e)) from e
        write(path.with_suffix(".log"),r.stdout)
        if r.returncode and path.name != "Proof.lean" and "internal panic: out of memory" in r.stdout.lower():
            raise Hold("Lean 进程内存不足，验证未完成。"+str(path.with_suffix(".log")))
        if "Traceback (most recent call last)" in r.stdout or "unknown module prefix" in r.stdout or "failed to open file" in r.stdout:
            raise Hold(r.stdout[-2300:])
        return r.returncode,r.stdout

    def preflight(self, folder):
        path=folder/"08_研究记录"/"Lean环境.lean"
        write(path,self.parser.parser_source([]))
        code,out=self.execute(path)
        if code or "PSF_SINGLE_THEOREM_PARSER_OK" not in out: raise Hold("Lean 预检失败。"+out[-900:])
        yaml_file(path.with_suffix(".yaml"),{"lean":self.version,"lean_binary":str(self.lean),"cache":str(self.cache),
                  "revisions":self.pins,"imports":["Mathlib"],"isolation":"Windows low integrity + Job Object"})

    def typecheck(self,folder,prop):
        fragment(prop)
        body=proposition_block(prop)
        decl="theorem frozen_probe : "+body+" := by trivial"
        src=folder/"01_问题"/"目标语法.lean"
        write(src,self.parser.parser_source([{"name":"frozen_probe","declaration":decl}]))
        code,out=self.execute(src)
        if code or "PSF_SINGLE_THEOREM_PARSER_OK" not in out: return False,out
        src=folder/"01_问题"/"目标类型.lean"
        write(src,"import Mathlib\nset_option autoImplicit false\n"+library_prelude(prop)+"example : Prop := "+body+"\n")
        code,out=self.execute(src)
        return code==0,out

    def check(self, directory, name, prop, proof, context, format_version=4):
        if not NAME.fullmatch(name): raise ValueError("无效的声明名。")
        fragment(prop)
        fragment(proof,True)
        directory.mkdir(parents=True,exist_ok=True)
        body=proposition_block(prop) if format_version>=4 else "("+prop+")"
        declaration=f"theorem {name} : {body} :=\n{proof}"
        parser=directory/"语法.lean"
        write(parser,self.parser.parser_source([{"name":name,"declaration":declaration}]))
        code,out=self.execute(parser)
        if code or out.count("PSF_SINGLE_THEOREM_PARSER_OK")!=1: return None,out
        path=directory/"Proof.lean"
        fq=NS+"."+name
        audit=("\n#print axioms "+name+"\nexample : "+body+" := @"+name+
               "\nrun_cmd do\n  let info ← Lean.getConstInfo ``"+name+
               "\n  let deps := info.getUsedConstantsAsSet.toList.map toString\n"+
               "  Lean.logInfo (\"PSF_DEPS=\" ++ String.intercalate \"|\" deps)\n")
        header="import Mathlib\n\n"+("set_option autoImplicit false\n\n" if format_version>=2 else "")
        if format_version>=3:
            header+="set_option maxHeartbeats 2000000\nset_option maxRecDepth 8192\n\n"
        def compile_with(entries):
            decls="\n\n".join([x["declaration"] for x in entries]+[declaration])
            source=header+library_prelude(decls)+"namespace "+NS+"\n\n"+decls+audit+"\nend "+NS+"\n"
            write(path,source)
            return self.execute(path)

        compact = referenced_context(context, prop+"\n"+proof)
        entries = compact if explicit_context_requested(directory) else context
        code,out = compile_with(entries)
        if code and "internal panic: out of memory" in out.lower() and len(compact) < len(entries):
            write(directory/"完整上下文.lean",path.read_text(encoding="utf-8"))
            write(directory/"完整上下文.log",out)
            entries = compact
            code,out = compile_with(entries)
        if code and "internal panic: out of memory" in out.lower():
            raise Hold("Lean 进程内存不足，候选证明尚未验证。"+str(path.with_suffix(".log")))
        reports=re.findall("'"+re.escape(fq)+r"' (?:depends on axioms:\s*\[([^\]]*)\]|does not depend on any axioms)",out,re.S)
        axioms=sorted({s.strip() for listing in reports for s in listing.split(",") if s.strip()})
        lines=[line.split("PSF_DEPS=",1)[1] for line in out.splitlines() if line.startswith("PSF_DEPS=")]
        if code or len(reports)!=1 or len(lines)!=1 or not set(axioms)<=ALLOWED_AXIOMS or "sorry" in out:
            diagnostic = out or "缺少独立公理或依赖回执。"
            if len(entries) < len(context):
                diagnostic += "\n本次检查仅载入显式引用的已验证引理及其依赖。使用其他已验证引理时请在证明中写出其名称。"
            return None,diagnostic
        used=sorted(set(filter(None,lines[0].split("|"))))
        local={NS+"."+t["name"]:t["name"] for t in entries}
        entry=dict(name=name,statement=prop,proof=proof,declaration=declaration,axioms=axioms,
                   dependencies=[local[n] for n in used if n in local],constants=used,
                   sha256=digest(path.read_bytes()),lean=self.version,mathlib=self.pins["mathlib"],format_version=format_version)
        yaml_file(directory/"验证.yaml",entry)
        return entry,out
