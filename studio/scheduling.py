from collections import deque
from contextlib import contextmanager
import errno
import json
import os
from pathlib import Path
from threading import Condition
import time


def is_priority_project(folder):
    return (folder / "08_研究记录" / "运行诊断" / "优先调度.txt").is_file()


def study_folder(source):
    for parent in Path(source).parents:
        if parent.parent.name == "课题":
            return parent
    return None


def is_priority_proof(source):
    folder = study_folder(source)
    return folder is not None and is_priority_project(folder)


@contextmanager
def verification_slot(source, max_wait=None):
    """Share the workbench's Lean budget across model workshops and controller processes."""
    folder = study_folder(source)
    if folder is None or os.name != "nt":
        yield
        return
    data = folder.parent.parent
    settings = data / "Lean调度.json"
    if not settings.is_file():
        yield
        return
    import msvcrt

    limits = json.loads(settings.read_bytes())
    eligible = [f"shared-{i}" for i in range(limits["shared_slots"])]
    if folder.name in limits["reserved_projects"]:
        eligible.insert(0, "reserved-" + folder.name)
    directory = data / "临时" / "Lean并发"
    directory.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max_wait if max_wait is not None else None
    while True:
        for name in eligible:
            handle = (directory / (name + ".lock")).open("a+b")
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                handle.close()
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                continue
            try:
                yield
            finally:
                handle.close()
            return
        # Previously loaded callers include this wait in their fixed subprocess timeout.
        # A bounded overflow preserves their existing validation and result semantics.
        if deadline is not None and time.monotonic() >= deadline:
            yield
            return
        time.sleep(.20 + (os.getpid() % 11) * .008)


class PrioritySlots:
    """Allocate free slots without interrupting a running call. Each queue is FIFO."""

    def __init__(self, capacity):
        self.free = capacity
        self.priority = deque()
        self.normal = deque()
        self.consecutive = 0
        self.condition = Condition()

    def next_queue(self):
        # Under sustained contention, still advance an ordinary request every fourth grant.
        if self.priority and (not self.normal or self.consecutive < 3):
            return self.priority
        return self.normal

    @contextmanager
    def take(self, priority):
        queue = self.priority if priority else self.normal
        ticket = object()
        with self.condition:
            queue.append(ticket)
            try:
                self.condition.wait_for(lambda: self.free > 0 and self.next_queue()[0] is ticket)
            except BaseException:
                queue.remove(ticket)
                self.condition.notify_all()
                raise
            queue.popleft()
            self.free -= 1
            self.consecutive = self.consecutive + 1 if priority and self.normal else 0
            self.condition.notify_all()
        try:
            yield
        finally:
            with self.condition:
                self.free += 1
                self.condition.notify_all()
