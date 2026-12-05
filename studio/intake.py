from .common import digest,load_record
from .literature import references,cited_papers
from .crew import Duty
from .prompts import ENCODING, ENCODE_PROMPT, SCOPE, SCOPE_PROMPT
from .kernel import configured_prelude


def cited(store,pid,question,notes):
    key="references-"+digest([question,notes])
    papers=store.step(pid,key)
    if papers is None:
        papers=cited_papers(store.directory(pid),question+"\n"+"\n".join(notes))
        store.save(pid,key,papers)
    return papers


def formalize(store,pid,request):
    folder=store.directory(pid)
    q=store.project(pid)["question"]
    notes=store.notes(pid)
    refs=cited(store,pid,q,notes)+references(folder,q)
    raw=folder/"01_问题"/"给定任务.yaml"
    supplied=load_record(raw)["statement"] if raw.exists() else None
    inputs={"question":q,"references":refs,"user_notes":notes,"given_Lean_telescope":supplied}
    input_id=digest(["pilot-sailor",inputs])
    if store.step(pid,"draft_input")==input_id:
        existing=store.step(pid,"formal_draft")
        if existing: return existing
    scope_key="scope-"+input_id
    scope=store.step(pid,scope_key)
    if scope is None:
        scope=request("scope",Duty.SCOPE,SCOPE_PROMPT,inputs,SCOPE,instance="主规划").answer
        store.save(pid,scope_key,scope)
    answer={**scope,"statement":""}
    if scope["status"]=="ready" and supplied is None:
        namespace, prelude = configured_prelude()
        context = {namespace: prelude} if namespace else {}
        encoding=request("formalize",Duty.FORMALIZE,ENCODE_PROMPT,
                         {**context, **inputs,"scope":scope},ENCODING,instance="目标形式化")
        answer["statement"]=encoding.answer["statement"]
    store.save(pid,"formal_draft",answer)
    store.save(pid,"draft_input",input_id)
    return answer
