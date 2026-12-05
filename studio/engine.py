from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
from graphlib import TopologicalSorter
import json
import os
from pathlib import Path
import re
import shutil
import threading

from .common import HERE, CallTimeout, Hold, digest, load_record, now, write, yaml_file
from .crew import Duty, repair_duty
from .experiments import search
from . import finite_search, field_ddt, smt
from .experiments import verify as verify_tables
from .intake import cited,formalize
from .export import proof_package
from .kernel import Kernel, fragment
from .literature import find_papers, references
from .library import lookup, export_library
from .model import ask,ModelBackend,previous_lean_work
from .prompts import AUDIT, BASE, FIELD, FINITE, ENCODING, LIT, PILOT, PLAN, REPORT, SAIL
from .review import session_evidence
from .scheduling import PrioritySlots, is_priority_project


def verify_experiment(cert):
    if cert["method"]=="field_ddt": return field_ddt.verify(cert)
    return finite_search.verify(cert) if cert["method"]=="integer_search" else verify_tables(cert)


def experimental_summary(cert):
    return {k:v for k,v in cert.items() if k not in ("table","ddt_nonzero")}


def frozen_hash(question,f,pins):
    fields=[question,f["statement"],pins]
    if "input_snapshot" in f:
        fields.extend([f["meaning"],f["assumptions"],f["input_snapshot"]])
    if "workflow" in f:
        fields.append(f["workflow"])
    return digest(fields)


def parallelism():
    cpu_slots=max(1,(os.cpu_count() or 2)//3)
    if os.name=="nt":
        import ctypes
        class Mem(ctypes.Structure):
            _fields_=[("length",ctypes.c_ulong),("load",ctypes.c_ulong)]+[(n,ctypes.c_ulonglong) for n in
                      ("total","available","total_page","free_page","total_virtual","free_virtual","extended")]
        memory=Mem()
        memory.length=ctypes.sizeof(memory)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
            ram_slots=max(1,(memory.available-2*1024**3)//(3*1024**3))
            return min(cpu_slots,ram_slots)
    return min(3,cpu_slots)


def project_slots():
    configured = os.environ.get("PSF_PROJECT_SLOTS")
    return max(1, int(configured)) if configured else min(2, parallelism())


# A recovery worker runs alongside the live scheduler on the same computer.
recovery_worker = os.environ.get("PSF_RECOVERY_WORKER") == "1"
recovery_model_slots = 2 if os.environ.get("PSF_PRIORITY_RECOVERY") == "1" else 1
MODEL_SLOTS=PrioritySlots(recovery_model_slots if recovery_worker else max(parallelism(), project_slots()))
LEAN_SLOTS=PrioritySlots(1 if recovery_worker else 2)


def lemma_batches(lemmas):
    # Previously checkpointed plans expressed dependencies only by list order.
    if any("depends_on" not in lemma for lemma in lemmas):
        for lemma in lemmas:
            yield [lemma]
        return
    named={lemma["name"]:lemma for lemma in lemmas}
    if len(named)!=len(lemmas):
        raise ValueError("路线中的引理名称重复。")
    graph=TopologicalSorter()
    for name, lemma in named.items():
        missing=set(lemma["depends_on"])-named.keys()
        if missing:
            raise ValueError("路线中的引理引用了未知前提。"+", ".join(sorted(missing)))
        graph.add(name,*lemma["depends_on"])
    graph.prepare()
    while graph.is_active():
        ready=graph.get_ready()
        yield [named[name] for name in ready]
        graph.done(*ready)


def closed_telescope(value):
    value=value.strip()
    depth=0
    for i,ch in enumerate(value):
        if ch in "({[⦃": depth+=1
        if ch in ")}]⦄": depth-=1
        if ch==":" and depth==0:
            binders=value[:i].strip()
            return ("∀ "+binders+", " if binders else "")+value[i+1:].strip()
    raise ValueError("原任务缺少结论前的冒号。")


def run_lemma_graph(lemmas, prove, workers):
    # Validate the entire graph before starting any proof.
    list(lemma_batches(lemmas))
    pending = {item["name"]: item for item in lemmas}
    explicit = all("depends_on" in item for item in lemmas)
    order = list(pending)
    needed = {name: set(item["depends_on"] if explicit else order[max(0,i-1):i])
              for i,(name,item) in enumerate(pending.items())}
    finished = {}
    running = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while pending or running:
            for name,item in list(pending.items()):
                if not needed[name] <= finished.keys():
                    continue
                rejected = [dep for dep in sorted(needed[name]) if finished[dep]]
                if rejected:
                    finished[name] = "前提尚未验证：" + "、".join(rejected)
                elif len(running) < workers:
                    running[pool.submit(prove,item)] = name
                else:
                    continue
                del pending[name]
            if running:
                completed,_ = wait(running,return_when=FIRST_COMPLETED)
                for future in completed:
                    name = running.pop(future)
                    try: finished[name] = future.result()
                    except CallTimeout as exc: finished[name] = str(exc)
    return [name+"："+reason for name,reason in finished.items() if reason]


def direction(route):
    return route.get("direction") or ("refute" if route["method"].upper().startswith("REFUTE") else "prove")


def closure(names, entries):
    records={x["name"]:x for x in entries}
    result={}
    visiting=set()
    def add(name):
        if name in result: return
        if name in visiting or name not in records: raise ValueError("证明依赖缺失或成环："+name)
        visiting.add(name)
        for dep in records[name]["dependencies"]: add(dep)
        visiting.remove(name)
        result[name]=records[name]
    for name in names: add(name)
    return list(result.values())


def present(entries):
    return "\n".join(x["name"]+" : "+x["statement"] for x in entries)


def tokens(text):
    words=set(re.findall(r"[a-z]{2,}|[\u4e00-\u9fff]{2,}",text.lower()))
    return words|{w[i:i+2] for w in words if not w.isascii() for i in range(len(w)-1)}


class Research:
    def __init__(self,store,pid,backend:ModelBackend=ask):
        self.s,self.id=store,pid
        self.root=store.directory(pid)
        self.q=store.project(pid)["question"]
        self.kernel=Kernel(**store.step(pid,"runtime",{}))
        self.service_tier="default"
        self.backend=backend
        self.prefix="p"+pid.split("-")[-1]+"_"
        self.lock=threading.RLock()

    def checkpoint(self):
        if self.s.project(self.id)["status"]!="running": raise Hold("调度已暂停，当前步骤已保存。")
        if shutil.disk_usage(self.root).free<200*1024**2: raise Hold("磁盘可用空间不足，请释放空间后恢复。")

    def event(self,role,text,data=None):
        self.s.event(self.id,role,text,data)

    def call(self,key,duty,instruction,data,schema,*,instance,workshop=None):
        with MODEL_SLOTS.take(is_priority_project(self.root)):
            self.checkpoint()
            prefix=BASE+"You are the "+duty.role+". "+instruction+"\n"
            prompt=prefix+json.dumps(data,ensure_ascii=False,sort_keys=True)
            if self.backend is ask:
                original_prompt=None
                if "your_earlier_Lean_work" in data:
                    original={k:v for k,v in data.items() if k!="your_earlier_Lean_work"}
                    original_prompt=prefix+json.dumps(original,ensure_ascii=False,sort_keys=True)
                return ask(self.root,key,duty,instance,prompt,schema,self.event,
                           workshop=workshop,service_tier=self.service_tier,original_prompt=original_prompt)
            return self.backend(self.root,key,duty,instance,prompt,schema,self.event)

    def freeze(self):
        record=self.s.step(self.id,"frozen")
        if record: return record
        self.checkpoint()
        record=formalize(self.s,self.id,self.call)
        if record["status"]=="clarify":
            self.s.state(self.id,"clarify",record["question"])
            raise Hold(record["question"])
        supplied=self.root/"01_问题"/"给定任务.yaml"
        if supplied.exists():
            task=load_record(supplied)
            if task.get("imports",["Mathlib"])!=["Mathlib"]:
                raise Hold("该任务声明了其他导入。冻结目标前需要核对相应依赖。")
            record["statement"]=closed_telescope(task["statement"])
        errors=set()
        while True:
            self.checkpoint()
            with LEAN_SLOTS.take(is_priority_project(self.root)):
                try: ok,out=self.kernel.typecheck(self.root,record["statement"])
                except ValueError as exc: ok,out=False,str(exc)
            if ok: break
            signature=digest(out)
            self.event("Lean","形式化陈述未通过类型检查",{"error":out,"statement":record["statement"]})
            if signature in errors or supplied.exists(): raise Hold("目标类型尚未通过 Lean 检查。"+out[-700:])
            errors.add(signature)
            record["statement"]=self.call("formal-repair-"+signature[:9],repair_duty(out),
                "Repair only the Lean encoding of the original problem using the type error. Closed Prop, same scope.",
                {"question":self.q,"draft":record,"error":out},ENCODING,instance="目标形式化").answer["statement"]
        original_files=[p for p in (self.root/"02_文献").iterdir() if p.is_file() and not p.name.endswith(".摘录.txt")]
        if supplied.is_file(): original_files.append(supplied)
        record["input_snapshot"]={"notes":self.s.notes(self.id),"files":{
            p.relative_to(self.root).as_posix():digest(p.read_bytes()) for p in original_files}}
        record["workflow"]="pilot-sailor"
        record["hash"]=frozen_hash(self.q,record,self.kernel.pins)
        yaml_file(self.root/"01_问题"/"冻结命题.yaml",record)
        self.s.save(self.id,"frozen",record)
        self.event("Lean",record["meaning"],{"statement":record["statement"],"assumptions":record["assumptions"],
                   "hash":record["hash"]})
        return record

    def reading(self,f):
        existing=self.s.step(self.id,"literature")
        if existing is not None: return existing
        refs=cited(self.s,self.id,self.q,self.s.notes(self.id))
        refs+=references(self.root,self.q)
        if f["literature_needed"] and f["literature_query"].strip():
            refs+=find_papers(f["literature_query"])
        yaml_file(self.root/"02_文献"/"来源.yaml",refs)
        if refs or f["literature_needed"]:
            result=self.call("literature",Duty.READING,
                 "Research the exact original question. Use live web search to check current primary literature independently, "
                 "including recent preprints, synonyms and citation trails. Open the most relevant full text and check the "
                 "hypotheses, proof and theorem numbers. Treat metadata as a lead. Give primary source URLs in citations "
                 "and include the mathematical reasoning actually supported by the pages in the findings. "
                 "Explicitly distinguish missing full text from a verified result.",
                 {"question":self.q,"query":f["literature_query"],"records":refs},LIT,instance="文献研究").answer
            discovered=cited(self.s,self.id,"\n".join(result["citations"]),[])
            if discovered:
                refs.extend(discovered)
                yaml_file(self.root/"02_文献"/"来源.yaml",refs)
            self.event("Pilot",result["findings"],{"citations":result["citations"],"instance":"文献研究"})
        else: result={"findings":"","citations":[]}
        self.s.save(self.id,"literature",result)
        return result

    def experiment(self,f):
        stored=self.s.step(self.id,"experiment")
        if stored is not None: return stored
        kind,n=f["experiment"],f["variables"]
        if kind=="field_ddt":
            plan=self.call("finite-field",Duty.EXPERIMENT,
                "Choose the binary-field power map explicitly specified in the question, degree m up to 8, "
                "positive exponent, and the monic irreducible polynomial as an integer bitmask. If the question "
                "does not prescribe a basis, state your choice as an experimental convention.",
                {"question":self.q,"statement":f["statement"]},FIELD,instance="计算研究").answer
            try: cert=field_ddt.evaluate(plan["degree"],plan["power"],plan["modulus"])
            except ValueError as exc:
                self.event("计算工具","有限域参数不适用",{"error":str(exc),"plan":plan})
                self.s.save(self.id,"experiment",{})
                return {}
            if not verify_experiment(cert): raise RuntimeError("差分表独立复算失败。")
            source=self.root/"05_计算程序"/"field_ddt.py"
            shutil.copyfile(HERE/"field_ddt.py",source)
            result={**cert,"source_sha256":digest(source.read_bytes()),"basis":plan["basis"],"status":"有限范围已独立复算"}
            yaml_file(self.root/"06_计算证书"/"差分表.yaml",result)
            self.event("计算工具","给定幂映射的差分均匀度为 "+str(cert["differential_uniformity"]),
                       {"file":"06_计算证书/差分表.yaml","witness":cert["witness"]})
        elif kind=="integer_search":
            plan=self.call("finite-plan",Duty.EXPERIMENT,
                "Design a relevant bounded exact integer experiment. Variables must be lowercase identifiers with "
                "inclusive integer low/high bounds. hypothesis and conclusion are safe Python mathematical expressions "
                "using just the variables, integers, True, False, and/or/not, + - * % // ^ & | and comparisons. "
                "No function calls, no exponent operator, no division by zero, at most 1500000 assignments. "
                "State the exact finite interpretation and boundaries. This is separate from the frozen theorem.",
                {"question":self.q,"statement":f["statement"]},FINITE,instance="计算研究").answer
            try:
                cert=finite_search.run(plan)
                if not verify_experiment(cert): raise RuntimeError("有限整数证书复核失败。")
            except (ValueError,SyntaxError,ArithmeticError) as exc:
                self.event("计算工具","本次有限整数实验无法执行",{"error":str(exc),"plan":plan})
                self.s.save(self.id,"experiment",{})
                return {}
            source=self.root/"05_计算程序"/"finite_search.py"
            shutil.copyfile(HERE/"finite_search.py",source)
            result={**cert,"source_sha256":digest(source.read_bytes()),"status":"有限范围已独立复算"}
            result["smt"]=smt.witness(plan)
            yaml_file(self.root/"06_计算证书"/"有限整数.yaml",result)
            self.event("计算工具",plan["meaning"],{"experiment":result})
        elif kind=="none" or not 1<=n<=4:
            result={}
            if kind!="none": self.event("计算工具","真值表全枚举超出当前工具范围",{"variables":n,"method":kind})
        else:
            self.event("计算工具","枚举布尔真值表",{"variables":n,"method":kind})
            cert=search(n,kind)
            if not verify_experiment(cert): raise RuntimeError("两套精确算法的结果不同。")
            source=self.root/"05_计算程序"/"truth_tables.py"
            shutil.copyfile(HERE/"experiments.py",source)
            result={**cert,"source_sha256":digest(source.read_bytes()),"status":"有限范围已独立复算"}
            yaml_file(self.root/"06_计算证书"/"真值表.yaml",result)
            self.event("计算工具",f"{n} 个变量的 {cert['tables']} 张真值表中，{cert['satisfying']} 张满足所检性质。",
                       {"experiment":result})
        self.s.save(self.id,"experiment",result)
        return result

    def knowledge(self,f):
        saved=self.s.step(self.id,"snapshot")
        if saved is not None: return saved
        catalog=self.s.catalog()
        local=lookup(self.kernel,f["statement"],f["category"])
        self.s.save(self.id,"mathlib",local)
        yaml_file(self.root/"02_文献"/"Lean源码检索.yaml",local)
        if local: self.event("知识库","检索本机固定版本的 Lean 和 mathlib 声明",{"file":"02_文献/Lean源码检索.yaml","matches":len(local)})
        keys=tokens(self.q+" "+f["statement"]+" "+f["category"])
        ranked=sorted(((len(keys & tokens(x["statement"]+" "+x["category"])),x["name"]) for x in catalog),reverse=True)
        selected=closure([name for score,name in ranked[:10] if score],catalog)
        self.s.save(self.id,"snapshot",selected)
        if selected: self.event("知识库","载入已验证引理",{"declarations":present(selected)})
        return selected

    def context(self,base):
        return closure(list(dict.fromkeys(x["name"] for x in [*base,*self.s.step(self.id,"admitted",[])])),
                       [*base,*self.s.step(self.id,"admitted",[])])

    def try_proof(self,key,instance,name,prop,hint,context,category,critical=False):
        feedback=""
        errors=set()
        proofs=set()
        duty=Duty.KEY_PROOF if critical else Duty.PROOF
        recovered=previous_lean_work(self.root,key,prop)
        while True:
            self.checkpoint()
            data={"mathematical_task":self.q,"fixed_proposition":prop,"verified_context":present(context),
                  "plan":hint,"previous_error":feedback,"user_notes":self.s.notes(self.id),
                  "available_library_search":self.s.step(self.id,"mathlib",[])}
            if recovered: data["your_earlier_Lean_work"]=recovered
            reply=self.call(key+("-repair-"+digest(feedback)[:9] if feedback else ""),duty,
                "Construct a Lean proof for the exact closed proposition. Output only a tactic proof beginning by, "
                "and a concise natural-language mathematical argument in Chinese. Imports: Mathlib. Use only the "
                "verified named lemmas shown if needed. No extra statements, sorry, native_decide, IO, custom "
                "commands, or comments. Your psf_lean tools compile proofs with the SAME goal, context, "
                "and pinned mathlib as final admission. Use check_names and mathlib_search to resolve identifiers, "
                "check_lemma to debug a smaller step, and check_proof to test the exact final tactic text. "
                "Work in short edit/compile cycles; start testing early, read the diagnostics, and return the "
                "exact successful proof. Intermediate scratch lemmas must be included as local have steps unless "
                "they are already in the verified context.",data,SAIL,instance=instance,
                workshop={"name":name,"statement":prop,"context":[{"name":x["name"],"declaration":x["declaration"]}
                          for x in context],"runtime":self.s.step(self.id,"runtime",{})})
            answer=reply.answer
            proof=answer["proof"].strip()
            if digest(proof) in proofs: return None,"重复相同的证明候选。"+feedback[-1800:]
            proofs.add(digest(proof))
            directory=self.root/"08_研究记录"/"证明尝试"/(key+"-"+digest([name,prop,proof,present(context)])[:14])
            directory.mkdir(parents=True,exist_ok=True)
            yaml_file(directory/"候选.yaml",{"statement":prop,"proof":proof,"argument":answer["argument"]})
            with LEAN_SLOTS.take(is_priority_project(self.root)):
                self.checkpoint()
                try: entry,out=self.kernel.check(directory,name,prop,proof,context)
                except ValueError as exc: entry,out=None,str(exc)
            if entry:
                entry.update(category=category,argument=answer["argument"],evidence=str(directory.relative_to(self.root)),
                             author_receipt=reply.receipt.relative_to(self.root).as_posix())
                self.event("Lean",answer["argument"],{"name":name,"statement":prop,"status":"kernel_accepted","instance":instance,
                           "dependencies":entry["dependencies"],"file":entry["evidence"]+"/Proof.lean"})
                return entry,""
            self.event("Lean","该候选证明未通过 Lean 检查",{"name":name,"statement":prop,"error":out[-3600:],"instance":instance,
                       "file":str((directory/"候选.yaml").relative_to(self.root))})
            normalized=re.sub(r".*?\.lean:\d+:\d+:\s*","",out).strip()
            # A new proof with identical kernel goals is no mathematical progress; let the Pilot change routes.
            if normalized in errors: return None,normalized[-2400:]
            errors.add(normalized)
            duty=repair_duty(out)
            feedback="Previous proof:\n"+proof+"\nLean feedback:\n"+normalized[-4200:]

    def route(self,route,which,base,f,exper,literature,decision_id):
        key="route-"+digest([route,which,self.s.project(self.id)["revision"]])[:12]
        saved=self.s.step(self.id,key)
        if saved: return saved
        context=self.context(base)
        target=f["statement"] if which=="prove" else "¬ ("+f["statement"]+")"
        instance="路线 · "+route["method"]
        duty=Duty.RESEARCH if which=="prove" else Duty.COUNTEREXAMPLE
        plan=self.s.step(self.id,key+"-plan") or self.call(key+"-plan",duty,"Develop this mathematical approach. Supply a substantive visible "
            "argument, optional genuinely useful intermediate lemmas as closed Lean propositions, and a strategy for "
            "the exact target. Use distinct short ASCII identifier stems. For each optional lemma list in depends_on "
            "only the names of other new lemmas it needs; independent lemmas can run simultaneously. "
            "Mark routine library applications and straightforward rewrites auxiliary. Reserve core for a pivotal "
            "lemma requiring substantial mathematical reasoning. A direct library route may have no new lemmas. "
            "For a refutation construct a specific witness and "
            "verify the hypotheses. Reuse only admitted earlier results, never introduce the goal as an assumption.",
            {"question":self.q,"target":target,"method":route,"known":present(context),"experiment":exper,
             "literature":literature,"user_notes":self.s.notes(self.id)},PILOT,instance=instance).answer
        self.s.save_plan(self.id,key+"-plan",plan,plan["analysis"],{"instance":instance,"decision_id":decision_id,
                         "route":route,"direction":which,"lemmas":plan["lemmas"],"strategy":plan["target_strategy"]})
        hint=plan["analysis"]+"\n"+plan["target_strategy"]
        failures=[]
        def prove_lemma(lemma):
            context=self.context(base)
            prop=lemma["statement"].strip()
            if prop==target or any(x["statement"]==prop for x in context): return ""
            try: fragment(prop)
            except ValueError as exc:
                return str(exc)
            stem=re.sub(r"[^A-Za-z0-9_]","_",lemma["name"])[:45] or "lemma"
            name=self.prefix+stem+"_"+digest(prop)[:8]
            entry,error=self.try_proof(key+"-"+digest(prop)[:10],instance+" · "+stem,name,prop,lemma["reason"]+"\n"+hint,
                                       context,f["category"],lemma.get("priority")=="core")
            if entry:
                necessary=closure(entry["dependencies"],context)
                with LEAN_SLOTS.take(is_priority_project(self.root)):
                    self.checkpoint()
                    second,log=self.kernel.check(self.root/"08_研究记录"/"引理独立复核"/key/name,name,prop,entry["proof"],necessary)
                if not second: raise Hold("辅助引理独立重建失败。"+log[-1400:])
                with self.lock:
                    if any(x["name"]==name and x["statement"]==prop for x in self.s.step(self.id,"admitted",[])):
                        return ""
                    self.s.publish(self.id,entry,record_local=True)
                    yaml_file(self.root/"07_证明依赖"/"已检查引理.yaml",self.s.step(self.id,"admitted",[]))
                    export_library(self.s)
            return error

        try:
            failures.extend(run_lemma_graph(plan["lemmas"],prove_lemma,parallelism()))
        except ValueError as exc:
            failures.append(str(exc))
        context=self.context(base)
        name=self.prefix+("target" if which=="prove" else "refutation")
        entry,error=self.try_proof(key+"-final",instance+" · 最终目标",name,target,hint,context,f["category"],True)
        result={"direction":which,"entry":entry,"failures":failures+([error] if error else []),"method":route["method"]}
        self.s.save(self.id,key,result)
        return result

    def audit(self,chosen,base,f,exper,lit):
        self.checkpoint()
        entry=chosen["entry"]
        want=f["statement"] if chosen["direction"]=="prove" else "¬ ("+f["statement"]+")"
        if entry["statement"]!=want or f["hash"]!=frozen_hash(self.q,f,self.kernel.pins):
            raise RuntimeError("最终目标与冻结陈述的指纹不同。")
        for relative,original in f.get("input_snapshot",{}).get("files",{}).items():
            if digest((self.root/relative).read_bytes())!=original: raise Hold("冻结资料与原始指纹不符。"+relative)
        deps=closure(entry["dependencies"],self.context(base))
        folder=self.root/"04_Lean证明"
        with LEAN_SLOTS.take(is_priority_project(self.root)):
            checked,out=self.kernel.check(folder,entry["name"],want,entry["proof"],deps,entry.get("format_version",1))
        if not checked: raise Hold("独立重建未通过。"+out[-800:])
        proof_package(self.root,self.kernel,deps)
        if exper and not verify_experiment(exper): raise Hold("独立复算未通过。")
        kept={x["name"]:x["statement"] for x in deps}
        graph={"target":entry["name"],"edges":{x["name"]:x["dependencies"] for x in [*deps,checked]},
               "constants":{x["name"]:x["constants"] for x in [*deps,checked]}}
        yaml_file(self.root/"07_证明依赖"/"最终依赖.yaml",graph)
        with_proofs=[{k:x.get(k) for k in ("statement","proof","argument")} for x in deps]
        writer=self.call("write-report",Duty.COMPLEX_REPORT if len(deps)>3 else Duty.REPORT,
            "Write a readable self-contained Chinese mathematical proof or refutation of precisely the original question. "
            "Use the actual proof/witness. Explain the argument as mathematics and state its exact scope. "
            "Do not claim new results or that finite evidence proves a universal statement. Use LaTeX when useful.",
            {"original":self.q,"result":chosen["direction"],"target":want,"compiled_proof":entry["proof"],
             "lemmas":with_proofs,"argument":entry["argument"],"references":lit,"experiment":experimental_summary(exper)},
             REPORT,instance="书面论证")
        report=writer.answer
        originals={}
        references_for_review=cited(self.s,self.id,self.q,f.get("input_snapshot",{}).get("notes",[]))+references(self.root,self.q)
        if references_for_review:
            originals["original_source_excerpts"]=references_for_review
        given=self.root/"01_问题"/"给定任务.yaml"
        if given.is_file():
            originals["original_Lean_telescope"]=load_record(given)["statement"]
        review=self.call("semantic-audit",Duty.REVIEW,
            "Independently review the original user's exact mathematics versus the compiled proposition. "
            "Check signs, original quantifiers, definitions, all hypotheses, and prove versus refute polarity. "
            "Assess the user-facing claim, not originality or credibility of a transcript. "
            "Read any supplied original excerpts and telescope yourself. Use scope_gap or ambiguous if essential "
            "source definitions cannot be checked. Use aligned ONLY if logically faithful. State limitations.",
            {**originals,"original":self.q,"notes":self.s.notes(self.id),"formal":f,"compiled":want,"direction":chosen["direction"],
             "proof":entry["proof"],"used":kept,"axioms":checked["axioms"],"experiment":experimental_summary(exper),
             "full_written_argument_to_review":report},AUDIT,instance="独立审查")
        semantic=review.answer
        sessions=session_evidence(self.root,review.receipt,writer.receipt,want,entry["proof"],semantic,digest(report),entry.get("author_receipt"))
        audit={"semantic":semantic,"sessions":sessions,"source_sha256":checked["sha256"],"axioms":checked["axioms"],
               "goal_hash":f["hash"],"direction":chosen["direction"],"verified_at":now(),"lean":self.kernel.version,
               "mathlib":self.kernel.pins["mathlib"],"compiled_target":entry["name"],"report_hash":digest(report),
               "chosen_proof_receipt":entry.get("author_receipt")}
        yaml_file(self.root/"09_独立审计"/"审计.yaml",audit)
        self.event("Pilot",semantic["reason"],{"instance":"独立审查","audit":audit,"file":"09_独立审计/审计.yaml"})
        if semantic["verdict"]!="aligned":
            self.s.state(self.id,"unresolved","语义复核发现问题。"+semantic["reason"])
            return
        write(self.root/"03_数学证明"/"证明.md","# 数学证明\n\n"+report["proof"]+"\n\n"+report["scope"]+
              ("\n\n"+report["remaining"] if report["remaining"] else "")+"\n")
        status="proved" if chosen["direction"]=="prove" else "refuted"
        write(self.root/"README.md","# "+self.q+"\n\n"+("已证明" if status=="proved" else "已证伪")+
              "。\n\n[数学证明](03_数学证明/证明.md) · [Lean 源码](04_Lean证明/Proof.lean) · [独立审计](09_独立审计/审计.yaml)\n")
        self.s.save(self.id,"final",{"report":report,"graph":graph,"audit":audit,"entry":entry})
        self.s.finish(self.id,status,[x for x in deps if x["name"].startswith(self.prefix)]+[entry],report["scope"])
        export_library(self.s)

    def run(self):
        self.kernel.preflight(self.root)
        self.checkpoint()
        f=self.freeze()
        base=self.knowledge(f)
        with ThreadPoolExecutor(max_workers=2) as pool:
            reading=pool.submit(self.reading,f)
            exper=self.experiment(f)
            lit=reading.result()
        history=self.s.step(self.id,"rounds",[])
        while True:
            self.checkpoint()
            note_rev=self.s.project(self.id)["revision"]
            if self.s.step(self.id,"literature") is None: lit=self.reading(f)
            ck="round-"+str(len(history)+1)
            decision_key=ck+"-planner-revision-"+str(note_rev)
            legacy_key=ck+"-chief-revision-"+str(note_rev)
            if self.s.step(self.id,legacy_key):
                decision_key=legacy_key
            decision=self.s.step(self.id,decision_key) or self.call(decision_key,Duty.PLAN,
                "Choose mathematically distinct methods. For simple questions choose ONE route. Choose multiple for difficult "
                "questions or useful independent checks. Set direction to refute only when proving the negation of the FROZEN "
                "proposition. If the exact computation suggests the conjecture is false prioritize finding "
                "and proving a counterexample. After failures propose a substantively new mathematical method or pause with "
                "a precise obstacle. Never ask to add the desired conclusion as an assumption.",
                {"question":self.q,"goal":f["statement"],"verified":present(self.context(base)),"experiment":experimental_summary(exper),
                 "history":history,"references":lit,"user_notes":self.s.notes(self.id)},PLAN,instance="主规划").answer
            routes=decision["routes"] if decision["action"]=="research" else []
            previous={(r["method"].strip().casefold(),direction(r)) for h in history if h["revision"]==note_rev for r in h["outcomes"]}
            unique={}
            for r in routes:
                key=(r["method"].strip().casefold(),direction(r))
                if key[0] and key not in previous: unique[key]=r
            self.s.save_plan(self.id,decision_key,decision,decision["analysis"],{"instance":"主规划","decision_id":decision_key,
                             "routes":list(unique.values()),"round":len(history)+1})
            if not unique:
                self.s.state(self.id,"unresolved",decision["obstacle"] or "现有方法未取得进展。已保存已检查引理及失败目标。")
                return
            start=len(self.s.step(self.id,"admitted",[]))
            outcomes=[]
            with ThreadPoolExecutor(max_workers=parallelism()) as pool:
                futures=[pool.submit(self.route,r,direction(r),base,f,experimental_summary(exper),lit,decision_key)
                         for r in unique.values()]
                deferred=[]
                for future in as_completed(futures):
                    try: result=future.result()
                    except CallTimeout as exc:
                        route=list(unique.values())[futures.index(future)]
                        result={"direction":direction(route),"method":route["method"],"entry":None,"failures":[str(exc)]}
                    except Hold as exc:
                        deferred.append(exc)
                        continue
                    outcomes.append(result)
            successful=[r for r in outcomes if r["entry"]]
            if successful:
                if len({r["direction"] for r in successful})>1: raise Hold("互相矛盾的验证结果，需要检查环境及目标。")
                self.audit(successful[0],base,f,exper,lit)
                return
            if deferred: raise deferred[0]
            record={"outcomes":[{"method":r["method"],"direction":r["direction"],"failures":r["failures"]} for r in outcomes],"revision":note_rev,
                    "new_admissions":len(self.s.step(self.id,"admitted",[]))-start}
            repeated=not record["new_admissions"] and any(
                not h["new_admissions"] and h["revision"]==note_rev and
                {v for r in h["outcomes"] for v in r["failures"]}=={v for r in outcomes for v in r["failures"]}
                for h in history)
            history.append(record)
            self.s.save(self.id,"rounds",history)
            if repeated:
                self.s.state(self.id,"unresolved","独立路线仍产生相同的未解决目标。可补充思路后恢复。")
                return
