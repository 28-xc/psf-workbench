from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .common import CallTimeout, Hold, codex_home, digest, load_record, now, scratch_dir, standard_service_tier, write, yaml_file
from .crew import Duty
from .processes import call_process
from .scheduling import is_priority_project
from run import locate_codex


@dataclass(frozen=True)
class Reply:
    answer: dict
    receipt: Path


class ModelBackend(Protocol):
    def __call__(self, folder:Path, key:str, duty:Duty, instance:str, prompt:str, schema:dict, notify) -> Reply: ...


@contextmanager
def call_scratch():
    work = tempfile.TemporaryDirectory(prefix="psf-codex-", dir=scratch_dir(), ignore_cleanup_errors=True)
    path = Path(work.name)
    try:
        yield path
    finally:
        # A Windows file handle can outlive the CLI. Preserve its actual result
        # and retry cleanup of this one temporary directory after handles close.
        work.cleanup()
        for delay in (.05, .15, .40, 1):
            if not path.exists():
                break
            time.sleep(delay)
            work.cleanup()


def subscription(command):
    env = os.environ.copy()
    env["CODEX_HOME"] = str(codex_home())
    env["CODEX_SQLITE_HOME"] = str(codex_home())
    env["TMP"] = env["TEMP"] = str(scratch_dir())
    for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL", "OPENAI_API_BASE",
                "OPENAI_ORG_ID", "OPENAI_PROJECT_ID"):
        env.pop(key, None)
    answer = subprocess.run([*command, "login", "status"], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", env=env, timeout=25)
    if answer.returncode or "logged in using chatgpt" not in (answer.stdout + answer.stderr).lower():
        raise Hold("Codex 未确认 ChatGPT 订阅登录。请执行 codex login 后恢复研究。")
    return env


def transcript(attempt_dir):
    """Read the thread and final structured reply from the archived CLI events."""
    thread=None
    answer=None
    usage=None
    ended=False
    path=attempt_dir/"CLI.log"
    if not path.is_file(): return None
    with path.open(encoding="utf-8",errors="replace") as stream:
        for line in stream:
            try: event=json.loads(line)
            except ValueError: continue
            if event.get("type")=="thread.started": thread=event.get("thread_id")
            if event.get("type")=="item.completed" and event.get("item",{}).get("type")=="agent_message":
                try: answer=json.loads(event["item"]["text"])
                except ValueError: answer=None
            if event.get("type")=="turn.completed":
                ended=True
                usage=event.get("usage")
    if not ended or not isinstance(answer,dict): return None
    return thread,usage,answer


def completed_reply(attempt_dir):
    saved=transcript(attempt_dir)
    if saved:
        thread,usage,answer=saved
        return thread,turn_config(thread),usage,answer


def interrupted_plan_notes(attempt_dir):
    log = attempt_dir / "CLI.log"
    if not log.is_file():
        return []
    messages = []
    with log.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            item = event.get("item", {})
            if event.get("type") == "item.completed" and item.get("type") == "agent_message":
                message = item.get("text")
                if isinstance(message, str) and message.strip():
                    messages.append(message[-1600:])
    return messages[-3:]


def previous_lean_work(folder, key, statement):
    """Recover the Sailor's own checked sublemmas and most recent full candidate after a restart."""
    records=folder/"08_研究记录"/"模型调用"
    logs=sorted(records.glob(key+"*/尝试-*/CLI.log"), key=lambda p:p.stat().st_mtime_ns)
    latest=None
    full=None
    lemmas={}
    for log in logs[-12:]:
        spec=log.parent/"Lean工作台.yaml"
        if not spec.is_file() or load_record(spec).get("statement")!=statement: continue
        with log.open(encoding="utf-8",errors="replace") as stream:
            for line in stream:
                try: event=json.loads(line)
                except ValueError: continue
                item=event.get("item",{})
                tool=item.get("tool")
                if (event.get("type")!="item.completed" or item.get("server")!="psf_lean"
                        or tool not in ("check_proof","check_lemma")): continue
                try:
                    result=json.loads(item["result"]["content"][0]["text"])
                    args=item["arguments"]
                    if isinstance(args,str): args=json.loads(args)
                    proof=args["proof"]
                except (ValueError,KeyError,IndexError,TypeError): continue
                if not isinstance(proof,str) or not isinstance(result,dict): continue
                if tool=="check_lemma" and result.get("accepted") and isinstance(args.get("statement"),str):
                    lemmas[args["statement"]]=proof
                elif tool=="check_proof":
                    if result.get("accepted"): full=proof
                    else:
                        diagnostics=str(result.get("diagnostics",""))
                        if "internal panic: out of memory" not in diagnostics.lower():
                            latest={"candidate":proof[-12500:],"diagnostics":diagnostics[-2100:]}
    recovered={}
    if full: recovered["previously_kernel_checked_full_candidate"]=full
    elif latest: recovered["last_full_attempt"]=latest
    if lemmas:
        recovered["checked_scratch_lemmas"]=[{"statement":s,"proof":v} for s,v in list(lemmas.items())[-4:]
                                              if len(s)+len(v)<=15000]
    return recovered


def quota_reset(value):
    if isinstance(value,dict):
        for key,val in value.items():
            if key in {"resets_at","reset_at","rate_limit_reset_at"} and isinstance(val,(int,float)) and val>time.time():
                return val
            if key in {"retry_after_seconds","retry_after"} and isinstance(val,(int,float)) and val>0:
                return time.time()+val
            found=quota_reset(val)
            if found: return found
    if isinstance(value,list):
        for item in reversed(value):
            found=quota_reset(item)
            if found: return found
    return None


def turn_config(thread):
    if not re.fullmatch(r"[a-fA-F0-9-]{32,36}", thread or ""):
        return {}
    homes = dict.fromkeys((codex_home(), Path(os.environ.get("CODEX_HOME", Path.home()/".codex"))))
    # Thread UUIDs are globally unique. Only read configuration for this exact thread.
    from datetime import datetime, timedelta, timezone
    today = datetime.now(timezone.utc)
    for offset in (0, 1, -1):
        day = (today - timedelta(days=offset)).strftime("%Y/%m/%d")
        for path in (p for home in homes for p in (home/"sessions"/day).glob("*" + thread + ".jsonl")):
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    if '"turn_context"' not in line:
                        continue
                    event = json.loads(line)
                    if event.get("type") == "turn_context":
                        data = event["payload"]
                        return {**({"service_tier": data["service_tier"]} if "service_tier" in data else {}),
                                "model": data.get("model"), "effort": data.get("effort") or
                                (data.get("collaboration_mode") or {}).get("settings", {}).get("reasoning_effort"),
                                "source": "Codex turn_context"}
    return {}


def ask(folder, key, duty, instance, prompt, schema, notify, *, workshop=None, service_tier=None, original_prompt=None):
    role, model, effort = duty.role, duty.model, duty.effort
    assignment = {**duty.describe(), "instance": instance}
    if service_tier is not None:
        assignment["requested_service_tier"] = standard_service_tier(service_tier)
    def address(prompt_text, settings=assignment):
        signature = digest([settings, prompt_text, schema] + ([workshop] if workshop is not None else []))
        return signature, folder/"08_研究记录"/"模型调用"/(key+"-"+signature[:14])

    signature, target = address(prompt)
    if original_prompt is not None and not (target/"调用.yaml").exists():
        # A pause can occur after the answer is saved and before Lean admits it.
        # Recovery hints alone must not trigger a second generation of the same completed answer.
        old_signature, old_target = address(original_prompt)
        old_receipt = old_target/"调用.yaml"
        if old_receipt.is_file() and load_record(old_receipt).get("status") == "completed":
            signature, target, prompt = old_signature, old_target, original_prompt
    record = target/"调用.yaml"
    if not record.exists():
        # Only the processing speed changed. Reuse a finished answer for the
        # same prompt, schema, proof context, model and effort under its real receipt.
        for previous_tier in (None, "priority", "default"):
            old_settings = {**duty.describe(), "instance": instance}
            if previous_tier is not None:
                old_settings["requested_service_tier"] = previous_tier
            if old_settings == assignment:
                continue
            for previous_prompt in dict.fromkeys((prompt, original_prompt)):
                if previous_prompt is None:
                    continue
                old_signature, old_dir = address(previous_prompt, old_settings)
                old_record = old_dir/"调用.yaml"
                if not old_record.is_file() or not (old_dir/"回复.yaml").is_file():
                    continue
                old = load_record(old_record)
                runtime = old.get("runtime", {})
                if (old.get("status") == "completed" and old.get("signature") == old_signature
                        and all(old.get(k) == v for k,v in old_settings.items()) and old.get("thread")
                        and old.get("requested_model") == runtime.get("model") == model
                        and old.get("requested_effort") == runtime.get("effort") == effort):
                    answer = load_record(old_dir/"回复.yaml")
                    if isinstance(answer, dict) and set(answer) == set(schema["required"]):
                        notify(role,"复用已完成的"+duty.label,{**old_settings,"thread":old["thread"],
                               "receipt":str(old_record.relative_to(folder)),"call_state":"completed"})
                        return Reply(answer, old_record)
    event_data={**assignment,"receipt":str(record.relative_to(folder))}
    limit_seconds = 7200 if role == "Sailor" else 1800
    notes = []
    if record.exists():
        saved = load_record(record)
        if (saved.get("signature")!=signature or any(saved.get(k)!=v for k,v in assignment.items())
                or saved.get("requested_model")!=model or saved.get("requested_effort")!=effort):
            raise Hold("已保存的模型回执与当前任务不符。"+key)
        if saved.get("status") == "completed":
            runtime=saved.get("runtime",{})
            if runtime.get("model")!=model or runtime.get("effort")!=effort or not saved.get("thread"):
                raise Hold("已保存的模型回执与当前任务不符。"+key)
            notify(role,"复用已完成的"+duty.label,{**event_data,"thread":saved["thread"],"call_state":"completed"})
            return Reply(load_record(target/"回复.yaml"), record)
        previous=target/f"尝试-{saved['attempt']:02d}"
        restored=completed_reply(previous)
        if restored:
            thread,observed,usage,answer=restored
            if observed.get("model")==model and observed.get("effort")==effort and set(answer)==set(schema["required"]):
                yaml_file(target/"回复.yaml",answer)
                yaml_file(record,{**saved,"status":"completed","thread":thread,"runtime":observed,
                                  "usage":usage,"recovered":True,"ended":now()})
                notify(role,"从已完成的 Codex 会话恢复回复",{**event_data,"thread":thread,"call_state":"completed"})
                return Reply(answer, record)
        if role == "Pilot" and saved.get("status") == "interrupted":
            limit_seconds = min(7200, max(limit_seconds, int(saved.get("time_limit_seconds", limit_seconds))))
            old_timeout = re.fullmatch(rf"本次{re.escape(duty.label)}超过 \d+ 分钟，已保存尝试。", saved.get("error", ""))
            if saved.get("interruption_kind") == "deadline" or old_timeout:
                limit_seconds = min(7200, limit_seconds * 2)
                if duty in (Duty.PLAN, Duty.RESEARCH, Duty.COUNTEREXAMPLE):
                    notes = interrupted_plan_notes(previous)
                if previous.is_dir() and not (previous/"调用.yaml").exists():
                    yaml_file(previous/"调用.yaml", saved)
        notify(role,"上次调用缺少完整回执，重新执行该步骤",{**assignment,"attempt":saved["attempt"]})
    command = locate_codex()
    env = subscription(command)
    target.mkdir(parents=True, exist_ok=True)
    attempt = 1 + sum(1 for x in target.glob("尝试-*") if x.is_dir())
    attempt_dir = target/f"尝试-{attempt:02d}"
    attempt_dir.mkdir()
    write(target/"提示.txt", prompt)
    if notes:
        prompt += ("\n\nYour preceding attempt reached its time limit. The following are your own "
                   "unverified progress notes. Check them against the original task and return the requested response.\n"
                   + json.dumps(notes, ensure_ascii=False))
        write(attempt_dir/"提示.txt", prompt)
    started = now()
    follow_progress = is_priority_project(folder)
    base = dict(**assignment, requested_model=model, requested_effort=effort, signature=signature,
                started=started, attempt=attempt, authentication="ChatGPT", id=key, time_limit_seconds=limit_seconds,
                timeout_mode="inactivity" if follow_progress else "elapsed")
    yaml_file(record, {**base, "status":"running"})
    notify(role, "开始"+duty.label, {**event_data,"effort_requested":effort,"call":key,"call_state":"running"})
    with call_scratch() as root:
        schema_path = root/"schema.json"
        answer_path = root/"answer.json"
        schema_path.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
        # The CLI reserves the built-in provider ID. Use the same ChatGPT endpoint over HTTPS/SSE.
        extra = []
        if workshop is not None:
            spec = attempt_dir/"Lean工作台.yaml"
            prelude_path = os.environ.get("PSF_LEAN_PRELUDE")
            yaml_file(spec, {**workshop, "prelude_path": prelude_path} if prelude_path else workshop)
            server = Path(__file__).with_name("lean_tools.py")
            server_args = ["-I", "-B", str(server), str(spec)]
            extra = ["-c", "mcp_servers.psf_lean.command="+json.dumps(sys.executable,ensure_ascii=False),
                     "-c", "mcp_servers.psf_lean.args="+json.dumps(server_args,ensure_ascii=False),
                     "-c", "mcp_servers.psf_lean.required=true",
                     "-c", "mcp_servers.psf_lean.startup_timeout_sec=55",
                     "-c", "mcp_servers.psf_lean.tool_timeout_sec=380"]
            from .lean_tools import TOOLS
            names = [t["name"] for t in TOOLS]
            extra.extend(["-c", "mcp_servers.psf_lean.enabled_tools="+json.dumps(names)])
            for name in names:
                extra.extend(["-c",f'mcp_servers.psf_lean.tools.{name}.approval_mode="approve"'])
        # Ignoring user config and omitting the tier selects standard processing.
        cmd = [*command, "exec", "--ignore-user-config", "--skip-git-repo-check", "--sandbox", "read-only",
               "--disable", "shell_tool", "--disable", "shell_snapshot", "--disable", "multi_agent",
               "--disable", "apps", "--disable", "plugins", "-c",
               ('web_search="live"' if duty in (Duty.READING,Duty.RESEARCH,Duty.COUNTEREXAMPLE) else 'web_search="disabled"'),
               "-c", 'model_provider="psf_https"', "-c", 'model_providers.psf_https.name="OpenAI"',
               "-c", 'model_providers.psf_https.base_url="https://chatgpt.com/backend-api/codex"',
               "-c", 'model_providers.psf_https.requires_openai_auth=true',
               "-c", 'model_providers.psf_https.supports_websockets=false', "-c", 'forced_login_method="chatgpt"',
               "-c", f'model_reasoning_effort="{effort}"', "--model", model, "--color", "never", "--json",
               *extra, "--output-schema", str(schema_path), "-o", str(answer_path), "-C", str(root), "-"]
        yaml_file(attempt_dir/"命令.yaml", cmd)
        try:
            with (attempt_dir/"CLI.log").open("wb") as output, (attempt_dir/"stderr.log").open("wb") as errors:
                options = {"follow_progress":True} if follow_progress else {}
                result = call_process(cmd,prompt.encode(),output,errors,env,root,limit_seconds,**options)
            events = [json.loads(line) for line in (attempt_dir/"CLI.log").read_text(encoding="utf-8").splitlines() if line.strip()]
            thread = next((e.get("thread_id") for e in events if e.get("type")=="thread.started"), None)
            observed = turn_config(thread)
            usage = next((e.get("usage") for e in reversed(events) if e.get("type")=="turn.completed"), None)
            base.update(thread=thread, runtime=observed, usage=usage, returncode=result.returncode)
            if result.returncode or not answer_path.exists():
                detail = next((str(e.get("error") or e.get("message")) for e in reversed(events)
                               if e.get("type") in ("error","turn.failed")), "")
                tail = (attempt_dir/"stderr.log").read_text(encoding="utf-8", errors="replace")[-1200:]
                reason=detail or tail or str(result.returncode)
                reset=quota_reset(events) if re.search(r"quota|limit|429|额度",reason,re.I) else None
                if reset is None and re.search(r"at capacity|overloaded|temporar(?:y|ily) unavailable|"
                        r"request timed out|stream disconnected|\b(?:502|503|504)\b",reason,re.I):
                    reset=time.time()+min(900,45*2**min(attempt-1,5))
                raise Hold("模型调用中断：" + reason,reset)
            answer = json.loads(answer_path.read_bytes())
            yaml_file(attempt_dir/"回复.yaml", answer)
            if observed.get("model") != model or observed.get("effort") != effort:
                raise Hold(f"无法确认本次实际模型与档位。请求 {model}/{effort}，Codex 会话记录 {observed}。")
            if not isinstance(answer, dict) or set(answer) != set(schema["required"]):
                raise Hold("模型结构化回复缺少指定字段。")
            yaml_file(target/"回复.yaml", answer)
            yaml_file(record, {**base, "ended":now(), "status":"completed"})
        except (OSError, ValueError, subprocess.TimeoutExpired, Hold) as exc:
            if isinstance(exc,subprocess.TimeoutExpired):
                base["interruption_kind"] = "deadline"
                measure = "未见新进展已达" if follow_progress else "超过"
                msg = f"本次{duty.label}{measure} {limit_seconds//60} 分钟，已保存尝试。"
            else:
                msg = str(exc)
            yaml_file(record, {**base, "ended":now(), "status":"interrupted", "error":msg})
            notify(role, duty.label+"中断", {**event_data,"error":msg,"call_state":"interrupted"})
            if isinstance(exc,subprocess.TimeoutExpired): raise CallTimeout(msg) from exc
            if isinstance(exc,Hold): raise
            raise Hold(str(exc)) from exc
    notify(role, "完成"+duty.label, {**event_data,"thread":thread,"usage":usage,"call_state":"completed"})
    return Reply(answer, record)
