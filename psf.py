"""PSF local research workspace and independent verifier."""
from __future__ import annotations
import argparse
from pathlib import Path
import sys
import tempfile
import time
sys.dont_write_bytecode=True
if sys.stdout is not None and not sys.stdout.isatty():
    sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")

from studio.common import digest, load_record, scratch_dir
from studio.engine import verify_experiment
from studio.kernel import Kernel
from studio.server import PORT,serve
from studio.store import Store,TITLES


def verify_project(store,pid,folder=None):
    from studio.engine import closure,frozen_hash
    root=Path(folder).resolve() if folder else store.directory(pid)
    f=load_record(root/"01_问题"/"冻结命题.yaml")
    # The edited research folders use reader-facing names for these two records.
    edited_layout = folder is not None and (root / "09_命题检查").is_dir()
    if edited_layout:
        audit_path = root / "09_命题检查" / "检查记录.yaml"
        calculations = root / "06_计算结果"
        if not calculations.is_dir():
            raise FileNotFoundError(calculations)
    else:
        audit_path = root / "09_独立审计" / "审计.yaml"
        calculations = root / "06_计算证书"
    audit = load_record(audit_path)
    entry=load_record(root/"04_Lean证明"/"验证.yaml")
    source=root/"04_Lean证明"/"Proof.lean"
    kernel=Kernel(**(store.step(pid,"runtime",{}) if not folder else {}))
    if digest(source.read_bytes())!=audit["source_sha256"]: raise ValueError("最终源码指纹不符。")
    question=(root/"01_问题"/"原始问题.txt").read_text(encoding="utf-8")
    if audit["goal_hash"]!=frozen_hash(question,f,kernel.pins): raise ValueError("冻结命题指纹不符。")
    for relative,expected_hash in f.get("input_snapshot",{}).get("files",{}).items():
        p=(root/relative).resolve()
        if not p.is_relative_to(root.resolve()) or digest(p.read_bytes())!=expected_hash: raise ValueError("原始资料指纹不符。")
    expected=f["statement"] if audit["direction"]=="prove" else "¬ ("+f["statement"]+")"
    if entry["statement"]!=expected or audit["semantic"]["verdict"]!="aligned": raise ValueError("审计的目标不匹配。")
    if f.get("workflow")=="pilot-sailor" or "sessions" in audit:
        from studio.review import session_evidence
        sessions=audit.get("sessions") or {}
        if not sessions.get("reviewer") or not sessions.get("report_receipt"):
            raise ValueError("缺少独立审查会话。")
        observed=session_evidence(root,sessions["reviewer"]["receipt"],sessions["report_receipt"],expected,
                                  entry["proof"],audit["semantic"],audit["report_hash"],audit.get("chosen_proof_receipt"))
        if observed!=sessions: raise ValueError("独立审查记录与原始会话不匹配。")
    archive=root/"04_Lean证明"/"已用引理.yaml"
    if folder and not archive.is_file(): raise ValueError("导出目录缺少实际使用的依赖记录。")
    pool=load_record(archive) if archive.is_file() else store.step(pid,"snapshot",[])+store.step(pid,"admitted",[])
    deps=closure(entry["dependencies"],pool)
    with tempfile.TemporaryDirectory(prefix="psf-verify-", dir=scratch_dir()) as td:
        checked,log=kernel.check(Path(td),entry["name"],expected,entry["proof"],deps,entry.get("format_version",1))
    if not checked or checked["sha256"]!=audit["source_sha256"]: raise ValueError("重建失败。"+log[-1200:])
    for cert in calculations.glob("*.yaml"):
        data=load_record(cert)
        code=root/"05_计算程序"/{"integer_search":"finite_search.py","field_ddt":"field_ddt.py"}.get(data["method"],"truth_tables.py")
        if digest(code.read_bytes())!=data["source_sha256"] or not verify_experiment(data):
            raise ValueError("计算程序或证书不符。")
    print("独立复核通过",entry["name"],"·",kernel.version,flush=True)


def main():
    p=argparse.ArgumentParser(description="PSF 本机科研工作台")
    sub=p.add_subparsers(dest="command",required=True)
    web=sub.add_parser("serve")
    web.add_argument("--port",type=int,default=PORT)
    add=sub.add_parser("submit")
    add.add_argument("question",nargs="?");add.add_argument("--file",type=Path,action="append",default=[])
    add.add_argument("--task",type=Path);add.add_argument("--wait",action="store_true")
    add.add_argument("--foreground",action="store_true",help="在当前进程运行，适用于无后台服务的电脑")
    sub.add_parser("list")
    sub.add_parser("library-check")
    verify=sub.add_parser("verify");verify.add_argument("id",nargs="?");verify.add_argument("--folder",type=Path)
    args=p.parse_args()
    if args.command=="serve":
        return serve(args.port)
    store=Store()
    if args.command=="library-check":
        from studio.library import verify_library
        print("可信库独立复核通过",verify_library(store),"条定理")
        return
    if args.command=="verify":
        if not args.id and not args.folder: p.error("请提供课题编号或 --folder。")
        return verify_project(store,args.id,args.folder)
    if args.command=="list":
        for x in store.projects(): print(x["id"],TITLES[x["status"]],x["title"])
        return
    task=load_record(args.task) if args.task else None
    q=args.question or (task and task["context"])
    if not q: p.error("请提供数学问题或 --task。")
    attachments=[(f.name,f.read_bytes()) for f in args.file]
    if not args.foreground:
        import subprocess, urllib.request, json
        from studio.common import PSF
        def server_data():
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/settings",timeout=3) as response:
                return Path(json.load(response)["data"]).resolve()
        try: active=server_data()
        except OSError:
            subprocess.run(["powershell.exe","-NoProfile","-ExecutionPolicy","Bypass","-File",
                            str(PSF/"start.ps1"),"-NoBrowser"],check=True,stdout=subprocess.DEVNULL)
            active=server_data()
        if active!=store.root: p.error("当前后端的数据目录不同；指定 --foreground 可在本目录运行。")
        pid=store.create(q,attachments,task)
    else:
        pid=store.create(q,attachments,task,foreground=True)
    print(pid,flush=True)
    if args.foreground:
        from studio.server import run_one
        import threading
        threading.Thread(target=run_one,args=(store,pid),daemon=False).start()
    if args.wait or args.foreground:
        cursor=0
        while True:
            for e in store.events(pid,cursor):
                print(e["actor"],e["text"],flush=True);cursor=e["n"]
            status=store.project(pid)["status"]
            if status not in ("queued","running"): return 0 if status in ("proved","refuted") else 1
            time.sleep(1)


if __name__=="__main__":
    sys.exit(main())
