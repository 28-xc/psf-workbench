from __future__ import annotations

import base64
import json
import mimetypes
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlparse, parse_qs, unquote
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import zipfile

from .common import HERE, MODEL, Hold, load_record, now, write, yaml_file
from .crew import Duty
from .engine import Research, project_slots, experimental_summary
from .literature import attach
from .scheduling import is_priority_project
from .store import Store, DONE, TITLES

VERSION="PSF-1"
PORT=8772


def project_lock(store,pid):
    import msvcrt
    lock=(store.directory(pid)/"08_研究记录"/"worker.lock").open("a+b")
    lock.seek(0)
    try: msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
    except OSError:
        lock.close()
        return None
    return lock


def close_orphaned_calls(store,pid):
    """The caller owns the project lock and no model workers for this project remain."""
    folder=store.directory(pid)
    changed=False
    for path in (folder/"08_研究记录"/"模型调用").glob("*/调用.yaml"):
        receipt=load_record(path)
        if receipt.get("status")!="running": continue
        message="上次调用已结束，缺少完整回执。已保留模型日志和 Lean 试算。"
        receipt.update(status="interrupted",interruption_observed_at=now(),error=message)
        yaml_file(path,receipt)
        store.event(pid,receipt["role"],message,{"instance":receipt["instance"],
                    "receipt":path.relative_to(folder).as_posix(),"call_state":"interrupted"})
        changed=True
    return changed


def run_one(store,pid):
    lock=project_lock(store,pid)
    if lock is None: return
    try:
        Research(store,pid).run()
    except Hold as exc:
        if exc.retry_at: store.save(pid,"retry_at",exc.retry_at)
        store.state(pid,"blocked",str(exc))
    except Exception as exc:
        import traceback
        write(store.directory(pid)/"08_研究记录"/"异常.log",traceback.format_exc())
        store.state(pid,"error",f"{type(exc).__name__}：{exc}")
    finally:
        folder=store.directory(pid)
        try: close_orphaned_calls(store,pid)
        finally: lock.close()
        yaml_file(folder/"08_研究记录"/"时间线.yaml",store.events(pid))
        row=store.project(pid)
        if row["status"] not in ("proved","refuted"):
            entries=store.step(pid,"admitted",[])
            write(folder/"03_数学证明"/"阶段记录.md","# "+TITLES[row["status"]]+"\n\n"+row["reason"]+
                  "\n\n"+"\n\n".join(x["statement"]+"\n\n"+x["argument"] for x in entries))


class Scheduler:
    def __init__(self,store):
        self.store=store
        self.limit=project_slots()
        self.active={}
        self.quit=threading.Event()

    def loop(self):
        for row in self.store.projects():
            if row["status"] in ("proved","refuted"):
                lock=project_lock(self.store,row["id"])
                if lock:
                    try:
                        if close_orphaned_calls(self.store,row["id"]):
                            folder=self.store.directory(row["id"])
                            yaml_file(folder/"08_研究记录"/"时间线.yaml",self.store.events(row["id"]))
                    finally: lock.close()
            if row["status"]=="running":
                lock=project_lock(self.store,row["id"])
                if lock:
                    try:
                        close_orphaned_calls(self.store,row["id"])
                        self.store.state(row["id"],"queued","上次进程中断，从已完成的调用和验证断点恢复。",("running",))
                    finally: lock.close()
        from .library import export_library
        if self.store.catalog(): export_library(self.store)
        while not self.quit.is_set():
            self.active={k:t for k,t in self.active.items() if t.is_alive()}
            queued=[]
            for row in reversed(self.store.projects()):
                if row["status"]=="blocked":
                    retry=self.store.step(row["id"],"retry_at")
                    if retry and retry<=time.time():
                        self.store.save(row["id"],"retry_at",None)
                        if self.store.state(row["id"],"queued","平台公布的恢复时间已到，继续等待的任务。",("blocked",)):
                            row["status"]="queued"
                if row["status"]=="queued" and row["id"] not in self.active:
                    queued.append(row)
            if len(queued)>1 and len(self.active)<self.limit:
                queued.sort(key=lambda row:not is_priority_project(self.store.root/"课题"/row["id"]))
            for row in queued:
                if len(self.active)>=self.limit: break
                pid=row["id"]
                if self.store.state(pid,"running","开始研究",("queued",)):
                    t=threading.Thread(target=run_one,args=(self.store,pid),daemon=True)
                    self.active[pid]=t
                    t.start()
            self.quit.wait(.65)


def safe_file(root,relative):
    p=(root/relative).resolve()
    if not p.is_relative_to(root.resolve()) or not p.is_file(): raise FileNotFoundError(relative)
    return p


def handler(store):
    class Handler(BaseHTTPRequestHandler):
        server_version="PSF"
        def log_message(self,*args): pass
        def emit(self,code,data,kind="application/json; charset=utf-8",headers=None):
            if not isinstance(data,bytes): data=json.dumps(data,ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type",kind)
            self.send_header("Content-Length",str(len(data)))
            self.send_header("Cache-Control","no-store" if kind.startswith("application/json") else "no-cache")
            self.send_header("X-Content-Type-Options","nosniff")
            self.send_header("Content-Security-Policy","default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self' data:; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            for k,v in (headers or {}).items(): self.send_header(k,v)
            self.end_headers()
            self.wfile.write(data)
        def do_GET(self): self.route(False)
        def do_POST(self): self.route(True)
        def route(self,post):
            try: self.respond(post)
            except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError): pass
            except (FileNotFoundError,KeyError): self.emit(404,{"error":"未找到记录。"})
            except (ValueError,TypeError,UnicodeError) as exc: self.emit(400,{"error":str(exc)})
            except Exception as exc: self.emit(500,{"error":str(exc)})
        def respond(self,post):
            host=self.headers.get("Host","")
            port=self.server.server_port
            if host not in {f"127.0.0.1:{port}",f"localhost:{port}"}: return self.emit(403,{"error":"仅接受本机访问。"})
            if post and self.headers.get("Origin") not in (None,"http://"+host): return self.emit(403,{"error":"来源不匹配。"})
            url=urlparse(self.path)
            path=unquote(url.path)
            query=parse_qs(url.query)
            body={}
            if post:
                if self.headers.get_content_type()!="application/json": return self.emit(415,{"error":"需要 application/json。"})
                count=int(self.headers.get("Content-Length",0))
                if not 0<count<=48*1024**2: return self.emit(413,{"error":"请求大小超出范围。"})
                body=json.loads(self.rfile.read(count))
            if path=="/api/health" and not post: return self.emit(200,{"service":VERSION,"model":MODEL})
            if path=="/api/settings" and not post: return self.emit(200,{"model":MODEL,"core":Duty.KEY_PROOF.effort,
                    "auxiliary":Duty.READING.effort,"syntax":Duty.SYNTAX.effort,"duties":[d.describe() for d in Duty],
                    "auth":"本机 Codex · ChatGPT 订阅","lean":"4.19.0","data":str(store.root)})
            if path=="/api/projects":
                if not post: return self.emit(200,store.projects())
                files=[(x["name"],base64.b64decode(x["base64"],validate=True)) for x in body.get("files",[])]
                return self.emit(201,{"id":store.create(body["question"],files,service_tier=body.get("service_tier"))})
            if path=="/api/knowledge" and not post: return self.emit(200,store.catalog())
            if path=="/api/knowledge/records" and not post:
                found=[]
                for study in store.projects():
                    pid=study["id"]
                    lit=store.step(pid,"literature") or {}
                    if lit.get("findings"):
                        found.append({"kind":"文献","project":pid,"title":study["title"],"text":lit["findings"],
                                      "citations":lit.get("citations",[]),"status":"文献记录"})
                    ex=store.step(pid,"experiment") or {}
                    if ex:
                        found.append({"kind":"实验","project":pid,"title":study["title"],"text":ex["status"],
                                      "details":experimental_summary(ex),"status":"有限计算"})
                    accepted={e["statement"] for e in store.step(pid,"admitted",[])}
                    for event in store.events(pid):
                        for lemma in event["payload"].get("lemmas",[]):
                            if lemma["statement"] not in accepted:
                                found.append({"kind":"候选","project":pid,"title":lemma["name"],"text":lemma["statement"],
                                            "status":"待证明"})
                return self.emit(200,found)
            m=re.fullmatch(r"/api/projects/([0-9-]+[a-f0-9]*)/(detail|events|control|note|upload|file|files|export)",path)
            if m:
                pid,action=m.groups()
                root=store.directory(pid)
                row=store.project(pid)
                if action=="detail" and not post:
                    return self.emit(200,{"project":row,"service_tier":store.step(pid,"service_tier","default"),
                            "formal":store.step(pid,"frozen") or store.step(pid,"formal_draft"),
                            "admitted":store.step(pid,"admitted",[]),"library":store.step(pid,"snapshot",[]),"final":store.step(pid,"final"),
                            "experiment":store.step(pid,"experiment"),"literature":store.step(pid,"literature"),
                            "events":store.events(pid,int(query.get("after",[0])[0]))})
                if action=="events" and not post:
                    after=int(query.get("after",[0])[0])
                    # Cursor long-poll. Reconnect using the last persisted event number.
                    for turn in range(18):
                        ev=store.events(pid,after)
                        if ev or row["status"] in DONE: break
                        time.sleep(.55)
                        row=store.project(pid)
                    return self.emit(200,ev)
                if action=="control" and post:
                    status=body["action"]
                    moves={"pause":("paused",("queued","running")),"resume":("queued",("paused","blocked","unresolved","error")),
                           "stop":("stopped",("queued","running","paused","blocked","unresolved","clarify","error"))}
                    if status not in moves: raise ValueError("未知操作。")
                    value,allowed=moves[status]
                    if not store.state(pid,value,"用户"+{"pause":"暂停","resume":"恢复","stop":"结束"}[status],allowed):
                        return self.emit(409,{"error":"当前状态不能执行这个操作。"})
                    return self.emit(200,store.project(pid))
                if action=="note" and post:
                    store.input(pid,body["text"]);return self.emit(200,{"ok":True})
                if action=="upload" and post:
                    if row["status"] in DONE: raise ValueError("研究已结束。")
                    name=attach(root,body["name"],base64.b64decode(body["base64"],validate=True))
                    store.save(pid,"literature",None)
                    store.input(pid,"补充资料："+name)
                    return self.emit(200,{"name":name})
                if action=="files" and not post:
                    return self.emit(200,[p.relative_to(root).as_posix() for p in sorted(root.rglob("*")) if p.is_file() and p.suffix not in (".tmp",".lock")])
                if action=="file" and not post:
                    p=safe_file(root,query.get("path",[""])[0])
                    if query.get("download") or p.suffix.lower()==".pdf":
                        from urllib.parse import quote
                        return self.emit(200,p.read_bytes(),"application/octet-stream",{"Content-Disposition":"attachment; filename*=UTF-8''"+quote(p.name)})
                    return self.emit(200,p.read_bytes(),"text/plain; charset=utf-8")
                if action=="export" and not post:
                    import tempfile
                    from .common import scratch_dir
                    with tempfile.TemporaryFile(dir=scratch_dir()) as buf:
                        with zipfile.ZipFile(buf,"w",zipfile.ZIP_DEFLATED) as archive:
                            for p in root.rglob("*"):
                                if p.is_file() and p.suffix not in (".tmp",".lock"): archive.write(p,p.relative_to(root))
                        size=buf.tell()
                        buf.seek(0)
                        self.send_response(200);self.send_header("Content-Type","application/zip")
                        self.send_header("Content-Disposition",f'attachment; filename="PSF-{pid}.zip"')
                        self.send_header("Content-Length",str(size));self.end_headers()
                        import shutil
                        shutil.copyfileobj(buf,self.wfile)
                    return
            if post or path.startswith("/api/"): return self.emit(404,{"error":"未知接口。"})
            public=HERE.parent/"frontend"/"public"
            p=safe_file(public,path.removeprefix("/") or "index.html")
            return self.emit(200,p.read_bytes(),mimetypes.guess_type(p.name)[0] or "application/octet-stream")
    return Handler


def serve(port=PORT):
    import msvcrt
    s=Store()
    lock=(s.root/"服务锁").open("a+b")
    lock.seek(0)
    try: msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
    except OSError: raise SystemExit("该数据目录已有 PSF 后端。")
    with ThreadingHTTPServer(("127.0.0.1",port),handler(s)) as server:
        scheduler=Scheduler(s)
        threading.Thread(target=scheduler.loop,daemon=True).start()
        try: server.serve_forever()
        finally: scheduler.quit.set();lock.close()
