"""Own the process tree of a single subscription call, including on backend shutdown."""
from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
import json
import os
import subprocess
import time


def wait_for_reply(child, prompt, output, timeout, follow_progress):
    if not follow_progress:
        child.communicate(prompt, timeout=timeout)
        return
    deadline = time.monotonic() + timeout
    partial = b""
    with open(output.name, "rb") as events:
        while True:
            try:
                child.communicate(prompt, timeout=min(20, max(0, deadline-time.monotonic())))
                return
            except subprocess.TimeoutExpired:
                prompt = None
                lines = (partial + events.read()).split(b"\n")
                partial = lines.pop()
                for line in lines:
                    try:
                        event = json.loads(line)
                    except (ValueError, UnicodeDecodeError):
                        continue
                    if isinstance(event, dict) and event.get("type") in ("item.started", "item.completed"):
                        deadline = time.monotonic() + timeout
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(child.args, timeout) from None


def call_process(command,prompt,output,errors,env,cwd,timeout,*,follow_progress=False):
    if os.name!="nt" and not follow_progress:
        return subprocess.run(command,input=prompt,stdout=output,stderr=errors,env=env,cwd=cwd,timeout=timeout)
    if os.name!="nt":
        with subprocess.Popen(command,stdin=subprocess.PIPE,stdout=output,stderr=errors,env=env,cwd=cwd) as child:
            try:
                wait_for_reply(child,prompt,output,timeout,True)
            except BaseException:
                child.kill()
                child.wait()
                raise
            return subprocess.CompletedProcess(command,child.returncode)
    k=ct.WinDLL("kernel32",use_last_error=True)
    class Basic(ct.Structure):
        _fields_=[("process_time",ct.c_int64),("job_time",ct.c_int64),("flags",wt.DWORD),
                  ("min_ws",ct.c_size_t),("max_ws",ct.c_size_t),("processes",wt.DWORD),
                  ("affinity",ct.c_size_t),("priority",wt.DWORD),("scheduling",wt.DWORD)]
    class Extended(ct.Structure):
        _fields_=[("basic",Basic),("io",ct.c_uint64*6),("process_memory",ct.c_size_t),("job_memory",ct.c_size_t),
                  ("peak_process",ct.c_size_t),("peak_job",ct.c_size_t)]
    k.CreateJobObjectW.restype=wt.HANDLE
    job=k.CreateJobObjectW(None,None)
    if not job: raise ct.WinError(ct.get_last_error())
    child=None
    try:
        limits=Extended()
        limits.basic.flags=0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k.SetInformationJobObject(wt.HANDLE(job),9,ct.byref(limits),ct.sizeof(limits)):
            raise ct.WinError(ct.get_last_error())
        child=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=output,stderr=errors,env=env,cwd=cwd,
                               creationflags=subprocess.CREATE_NO_WINDOW)
        if not k.AssignProcessToJobObject(wt.HANDLE(job),wt.HANDLE(int(child._handle))):
            raise ct.WinError(ct.get_last_error())
        wait_for_reply(child,prompt,output,timeout,follow_progress)
        return subprocess.CompletedProcess(command,child.returncode)
    finally:
        k.CloseHandle(wt.HANDLE(job))
        if child and child.poll() is None:
            child.kill()
            child.wait(timeout=10)
