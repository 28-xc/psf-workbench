"""Launch Lean with a low-integrity Windows token and a two-process job."""
import ctypes as ct
from ctypes import wintypes as wt
from contextlib import nullcontext
import os
from pathlib import Path
import subprocess
import sys


def restrict():
    if os.name != "nt":
        raise RuntimeError("此验证工作器需要 Windows 完整性级别。")
    k = ct.WinDLL("kernel32", use_last_error=True)
    a = ct.WinDLL("advapi32", use_last_error=True)
    ptr = ct.c_void_p
    class Limits(ct.Structure):
        _fields_ = [("process_time",ct.c_int64),("job_time",ct.c_int64),("flags",wt.DWORD),
                    ("min_ws",ct.c_size_t),("max_ws",ct.c_size_t),("processes",wt.DWORD),
                    ("affinity",ct.c_size_t),("priority",wt.DWORD),("scheduling",wt.DWORD)]
    class Extended(ct.Structure):
        _fields_ = [("basic",Limits),("io",ct.c_uint64*6),("process_memory",ct.c_size_t),
                    ("job_memory",ct.c_size_t),("peak_process",ct.c_size_t),("peak_job",ct.c_size_t)]
    class Label(ct.Structure):
        _fields_=[("sid",ptr),("attributes",wt.DWORD)]
    def ok(result):
        if not result: raise ct.WinError(ct.get_last_error())
        return result
    k.GetCurrentProcess.restype=wt.HANDLE
    proc=k.GetCurrentProcess()
    k.CreateJobObjectW.restype=wt.HANDLE
    job=ok(k.CreateJobObjectW(None,None))
    limit=Extended()
    limit.basic.flags=0x0008|0x0100|0x2000  # active processes, process memory, kill on close
    limit.basic.processes=2
    limit.process_memory=4*1024**3
    ok(k.SetInformationJobObject(wt.HANDLE(job),9,ct.byref(limit),ct.sizeof(limit)))
    ok(k.AssignProcessToJobObject(wt.HANDLE(job),wt.HANDLE(proc)))
    token=wt.HANDLE()
    ok(a.OpenProcessToken(wt.HANDLE(proc),0x0080|0x0008,ct.byref(token)))
    sid=ptr()
    ok(a.ConvertStringSidToSidW("S-1-16-4096",ct.byref(sid)))
    label=Label(sid,0x20)
    ok(a.SetTokenInformation(token,25,ct.byref(label),ct.sizeof(label)+a.GetLengthSid(sid)))
    k.LocalFree(sid)
    k.CloseHandle(token)


if __name__=="__main__":
    # The isolated launcher (-I) excludes this trusted module directory from sys.path.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from scheduling import is_priority_proof, verification_slot
    source = sys.argv[-1]
    priority = is_priority_proof(source)
    slot = (nullcontext() if os.environ.get("PSF_LEAN_ADMISSION_PATH") == source
            else verification_slot(source, 30 if priority else 60))
    with slot:
        restrict()
        with subprocess.Popen(sys.argv[1:]) as child:
            if priority:
                ct.windll.kernel32.SetPriorityClass(wt.HANDLE(int(child._handle)), subprocess.ABOVE_NORMAL_PRIORITY_CLASS)
            sys.exit(child.wait())
