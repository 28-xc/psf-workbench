"""Local stdio MCP tools for a Sailor working on one fixed theorem."""
import itertools
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio.common import DATA, load_record, write
from studio.kernel import Kernel, NAME, NS
from studio.library import lookup


def tool(name, description, fields):
    return {"name": name, "description": description,
            "annotations": {"readOnlyHint": name in ("mathlib_search","find_source","read_source"),
                            "destructiveHint": False, "openWorldHint": False},
            "inputSchema": {"type": "object", "properties": fields,
                            "required": list(fields), "additionalProperties": False}}


STRING = {"type": "string"}
TOOLS = [
    tool("check_proof", "Run the PSF Lean kernel on a tactic proof of your assigned exact goal. "
         "Returns actual goals or diagnostics. Retry after edits.", {"proof": STRING}),
    tool("check_lemma", "Try an intermediate closed proposition and its tactic proof in the same "
         "verified context. A successful scratch lemma must still be included in your final proof.",
         {"statement": STRING, "proof": STRING}),
    tool("mathlib_search", "Search the installed pinned mathlib for Lean declaration names by keywords.",
         {"query": STRING}),
    tool("find_source", "Literal search in the pinned Mathlib .lean sources. Returns relative file names and line numbers; useful for finding real examples of a tactic or lemma.",
         {"text": STRING}),
    tool("read_source", "Read a short excerpt around a line in a Mathlib source file returned by find_source.",
         {"file": STRING, "line": {"type": "integer"}}),
    tool("check_names", "Print the actual Lean types of qualified constants from the installed mathlib.",
         {"names": {"type": "array", "items": STRING}}),
]


class Workshop:
    def __init__(self, spec_path):
        self.spec = load_record(spec_path)
        if self.spec.get("prelude_path"):
            os.environ["PSF_LEAN_PRELUDE"] = self.spec["prelude_path"]
        entries = self.spec["context"]
        projects = DATA/"课题"
        if (entries and spec_path.resolve().is_relative_to(projects)
                and any("dependencies" not in entry for entry in entries)):
            # Legacy receipts contain the theorem text only. Recover its recorded Lean dependencies.
            pid = spec_path.resolve().relative_to(projects).parts[0]
            uri = (DATA/"研究.sqlite3").as_uri()+"?mode=ro"
            try:
                with closing(sqlite3.connect(uri, uri=True, timeout=3)) as db:
                    rows = db.execute("SELECT value FROM steps WHERE pid=? AND key IN ('snapshot','admitted')",(pid,))
                    known = {(e["name"],e["declaration"]):e["dependencies"] for value, in rows for e in json.loads(value)
                             if "dependencies" in e}
                for entry in entries:
                    ident = (entry["name"],entry["declaration"])
                    if ident in known:
                        entry.setdefault("dependencies",known[ident])
            except (sqlite3.Error, ValueError, KeyError):
                pass  # Without a matching record the kernel preserves the original declaration scope.
        self.root = spec_path.parent / "交互验算"
        self.root.mkdir(exist_ok=True)
        self.seq = itertools.count(1)
        self.kernel = Kernel(**self.spec["runtime"])

    def call(self, name, args):
        if name not in {item["name"] for item in TOOLS}:
            raise ValueError("未知的 Lean 工具。")
        if name == "mathlib_search":
            query = args["query"][:400]
            return {"matches": lookup(self.kernel, query, "")}
        mathlib = (self.kernel.cache/".lake/packages/mathlib/Mathlib").resolve()
        if name == "find_source":
            term = args["text"].strip()
            if not 3 <= len(term) <= 180 or "\n" in term or "\r" in term:
                raise ValueError("请提供 3 至 180 个字符的单行检索式。")
            rg = shutil.which("rg")
            if not rg: return {"matches": [], "diagnostic": "本机没有 rg，请使用 mathlib_search。"}
            cmd = [rg,"--no-heading","--color","never","-n","-F","-g","*.lean","--",term,"."]
            with subprocess.Popen(cmd,cwd=mathlib,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                                  text=True,encoding="utf-8",errors="replace") as child:
                try:
                    matches = [line.strip()[:450] for line in itertools.islice(child.stdout,35)]
                finally:
                    if child.poll() is None: child.terminate()
            return {"matches": matches}
        if name == "read_source":
            path = (mathlib/args["file"]).resolve()
            if not path.is_relative_to(mathlib) or path.suffix!=".lean" or not path.is_file():
                raise ValueError("请提供 find_source 返回的 mathlib 源文件。")
            position = max(1,int(args["line"]))
            with path.open(encoding="utf-8") as stream:
                excerpt = list(itertools.islice(stream,max(0,position-13),position+36))
            return {"first_line":max(1,position-12),"source":"".join(excerpt)[:8500]}
        folder = self.root / f"{next(self.seq):04d}-{name}"
        folder.mkdir(exist_ok=True)
        if name == "check_names":
            names = args["names"]
            if not isinstance(names,list) or not 1 <= len(names) <= 20 or any(
                    not isinstance(n,str) or not re.fullmatch(r"[\w.']{1,160}",n) for n in names):
                raise ValueError("请提供 1 到 20 个 Lean 常量名。")
            path = folder / "Types.lean"
            write(path, "import Mathlib\n" + "\n".join("#check " + n for n in names) + "\n")
            code, log = self.kernel.execute(path)
            return {"exit_code": code, "diagnostics": log[-9000:]}
        goal = self.spec["statement"] if name == "check_proof" else args["statement"]
        decl = self.spec["name"] if name == "check_proof" else "psf_scratch_lemma"
        if not NAME.fullmatch(decl):
            raise ValueError("无效的 Lean 声明名。")
        entry, log = self.kernel.check(folder, decl, goal, args["proof"], self.spec["context"])
        if entry:
            return {"accepted": True, "theorem": NS + "." + decl, "axioms": entry["axioms"]}
        return {"accepted": False, "diagnostics": log[-11000:]}


def serve(spec_path):
    workshop = Workshop(spec_path)
    for raw in sys.stdin.buffer:
        try:
            req = json.loads(raw)
        except ValueError:
            continue
        if "id" not in req:
            continue
        method, params = req.get("method"), req.get("params", {})
        response = {"jsonrpc": "2.0", "id": req["id"]}
        if method == "initialize":
            response["result"] = {"protocolVersion": params.get("protocolVersion", "2024-11-05"),
                                  "capabilities": {"tools": {}},
                                  "serverInfo": {"name": "psf-lean", "version": "1.0"}}
        elif method == "ping":
            response["result"] = {}
        elif method == "tools/list":
            response["result"] = {"tools": TOOLS}
        elif method == "tools/call":
            try:
                value = workshop.call(params["name"], params.get("arguments", {}))
                response["result"] = {"content": [{"type": "text", "text": json.dumps(value,ensure_ascii=False)}]}
            except Exception as exc:
                response["result"] = {"isError": True, "content": [{"type": "text","text": str(exc)}]}
        else:
            response["error"] = {"code": -32601, "message": "Method not found"}
        sys.stdout.buffer.write((json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8"))
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    serve(Path(sys.argv[1]).resolve())
