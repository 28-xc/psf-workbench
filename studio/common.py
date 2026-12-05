from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
PSF = HERE.parent
sys.path.insert(0, str(PSF))
from record_io import dumps_record, load_record

local_data = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / ".local" / "share"))
DATA = Path(os.environ.get("PSF_DATA") or (local_data / "PSF" / "data")).resolve()
MODEL = "gpt-6.2-astra"


def standard_service_tier(value):
    """Read older Fast settings while sending new calls at standard speed."""
    if value not in (None, "default", "standard", "priority", "fast", "ultrafast"):
        raise ValueError("未知的模型速度档位。")
    return "default"


def scratch_dir():
    directory = DATA / "临时"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def codex_home():
    override = os.environ.get("PSF_CODEX_HOME")
    if override:
        return Path(override).resolve()
    return Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def digest(value):
    if not isinstance(value, bytes):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    return hashlib.sha256(value).hexdigest()


def write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        tmp.write_bytes(text.encode("utf-8"))
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def yaml_file(path, value):
    write(path, dumps_record(value))


def fresh_id():
    return datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:10]


def slug(value):
    return re.sub(r"[^\w.-]", "_", value)[:120].strip(". ") or "reference"


def obj(**fields):
    def typ(t):
        if isinstance(t, list):
            return {"type": "array", "items": typ(t[0])}
        if isinstance(t, dict):
            return t
        if isinstance(t, tuple):
            return {"type": "string", "enum": list(t)}
        return {"type": t}
    return {"type": "object", "properties": {k: typ(v) for k, v in fields.items()},
            "required": list(fields), "additionalProperties": False}


class Hold(Exception):
    """A resumable issue. Keep completed calls and checked artifacts."""

    def __init__(self,message,retry_at=None):
        super().__init__(message)
        self.retry_at=retry_at


class CallTimeout(Hold):
    """One model call reached its deadline; other research routes may continue."""
