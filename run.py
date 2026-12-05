"""Run a YAML research task in the foreground and provide shared Lean and Codex helpers."""
from __future__ import annotations
import argparse
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from record_io import load_record
from studio.common import MODEL as DEFAULT_MODEL

ALLOWED_AXIOMS = {"propext", "Classical.choice", "Quot.sound"}
FORBIDDEN = re.compile(r"\b(sorry|admit|axiom|native_decide|unsafe|implemented_by|extern|run_cmd|run_tac|set_option|elab|macro)\b|#(?:eval|reduce|exit)")
COMMAND = re.compile(r"^\s*(?:import|namespace|end|theorem|lemma|def|opaque|instance|example|constant|variable|open|attribute)\b", re.M)
@lru_cache(maxsize=1)
def desktop_codex():
    if os.name != "nt":
        return None
    try:
        info = subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-Command",
            "(Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1).InstallLocation"],
            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,errors="replace",timeout=12,
            creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError,subprocess.TimeoutExpired):
        return None
    if info.returncode or not info.stdout.strip():
        return None
    binary=Path(info.stdout.strip())/"app"/"resources"/"codex.exe"
    return str(binary) if binary.is_file() else None


def locate_codex(explicit=None):
    explicit=explicit or os.environ.get("PSF_CODEX")
    if explicit:
        return [str(Path(explicit).resolve())]
    desktop=desktop_codex()
    if desktop:
        return [desktop]
    found = shutil.which("codex")
    if not found:
        raise RuntimeError("Install Codex CLI and sign in, or set PSF_CODEX.")
    if Path(found).suffix.lower() in (".cmd", ".ps1"):
        script = Path(found).parent / "node_modules/@openai/codex/bin/codex.js"
        if script.exists():
            return [shutil.which("node") or "node", str(script)]
    return [found]

def check_fragment(text, is_proof=False):
    if not isinstance(text,str) or any(ord(c)<32 and c not in '\n\r\t' for c in text):
        raise ValueError("Model fragment must be text without control characters")
    if FORBIDDEN.search(text) or COMMAND.search(text):
        raise ValueError("Rejected forbidden command or proof bypass in model fragment")
    if is_proof and not text.lstrip().startswith("by"):
        raise ValueError("Sailor must return a tactic proof starting with 'by'")

class LeanGate:
    def __init__(self,lake,folder,imports):
        self.lake, self.folder, self.imports = str(Path(lake).absolute()), folder, imports
        if not all(re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*',m)
                   for m in imports):
            raise ValueError('Imports must be module names, not source fragments')

    def parser_source(self,declarations):
        """Only data strings contain untrusted text; no candidate is elaborated.

        Lean's runParserCategory checks end of input.  This closes the command
        injection boundary, including commands missing from a lexical denylist.
        A theorem parsed in isolation cannot install notation for later goals.
        """
        quoted=',\n    '.join('('+json.dumps(item['name'],ensure_ascii=False)+', '+
            json.dumps(item['declaration'],ensure_ascii=False)+')' for item in declarations)
        imports=list(dict.fromkeys(['Lean',*self.imports]))
        return ('\n'.join('import '+m for m in imports)+'\n\nrun_cmd do\n'
            '  let env ← Lean.getEnv\n'
            '  let declarations : List (String × String) := [\n    '+quoted+'\n  ]\n'
            '  for (name, source) in declarations do\n'
            '    match Lean.Parser.runParserCategory env `command source with\n'
            '    | .error error => throwError "PSF declaration parser rejected {name}: {error}"\n'
            '    | .ok stx =>\n'
            '      unless stx.getKind == `Lean.Parser.Command.declaration &&\n'
            '          stx[1].getKind == `Lean.Parser.Command.theorem &&\n'
            '          stx[1][1][0].getId == name.toName do\n'
            '        throwError "PSF expected exactly the named theorem {name}"\n'
            '  Lean.logInfo "PSF_SINGLE_THEOREM_PARSER_OK"\n')


def run(args):
    """Run the same durable research engine used by the local workbench."""
    from studio.common import DATA
    from studio.server import run_one
    from studio.store import Store, TITLES
    import threading

    task = load_record(Path(args.task))
    store = Store(args.output or DATA)
    runtime = {}
    if args.lake:
        lake = Path(args.lake).resolve(strict=True)
        runtime["lean"] = str(lake.with_name("lean.exe" if os.name == "nt" else "lean"))
    if args.lean_project:
        runtime["project"] = str(Path(args.lean_project).resolve(strict=True))
    pid = store.create(task["context"], task=task, foreground=True, runtime=runtime)
    worker = threading.Thread(target=run_one, args=(store,pid))
    worker.start()
    cursor = 0
    while True:
        for event in store.events(pid,cursor):
            print(event["actor"], event["text"], flush=True)
            cursor = event["n"]
        if not worker.is_alive():
            break
        worker.join(timeout=.7)
    project = store.project(pid)
    print(TITLES[project["status"]], store.directory(pid), flush=True)
    return 0 if project["status"] in ("proved","refuted") else 1


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="PSF YAML 课题入口")
    p.add_argument("--task",required=True)
    p.add_argument("--lake")
    p.add_argument("--lean-project")
    p.add_argument("--output",type=Path)
    p.add_argument("--model",default=DEFAULT_MODEL,choices=[DEFAULT_MODEL])
    sys.exit(run(p.parse_args()))
