"""Link the independent mathematical review to the actual local Codex sessions."""
import json
from pathlib import Path

from .common import digest, load_record
from .crew import Duty
from .model import transcript


def task_input(receipt):
    prompt=(receipt.parent/"提示.txt").read_text(encoding="utf-8")
    return json.loads(prompt.rsplit("\n",1)[-1])


def session_evidence(folder, review_receipt, report_receipt, target, proof, semantic, report_hash, proof_receipt=None):
    folder = Path(folder).resolve()
    calls = folder/"08_研究记录"/"模型调用"
    reviewer_path = (folder/review_receipt).resolve()
    writer_path = (folder/report_receipt).resolve()
    proof_path = (folder/proof_receipt).resolve() if proof_receipt else None
    reviewer = None
    writer = None
    authors = []
    proof_sources = []
    for path in sorted(calls.glob("*/调用.yaml")):
        record = load_record(path)
        if record.get("status") != "completed":
            continue
        if record["id"] == "semantic-audit" and path != reviewer_path:
            continue
        reply = transcript(path.parent/f"尝试-{int(record['attempt']):02d}")
        runtime = record.get("runtime", {})
        duty = Duty.__members__.get(record.get("activity"))
        if duty is None or record.get("role") != duty.role:
            raise ValueError("研究回执的职责不符。"+path.parent.name)
        # Before per-duty model routing the entire research crew used this single model.
        expected_model = duty.model if "model" in record else "gpt-6-astra"
        if (not reply or not reply[0] or reply[0] != record.get("thread")
                or record.get("model",expected_model) != expected_model or record.get("requested_model") != expected_model
                or runtime.get("model") != expected_model or runtime.get("effort") != duty.effort
                or record.get("requested_effort") != duty.effort
                or reply[2] != load_record(path.parent/"回复.yaml")):
            raise ValueError("模型会话与调用回执不符。"+path.parent.name)
        thread, _, answer = reply
        session = {"role": record["role"], "thread": thread, "effort": runtime["effort"],
                   "receipt": path.relative_to(folder).as_posix()}
        if path == reviewer_path:
            request=task_input(path)
            if (record["id"] != "semantic-audit" or record.get("activity") != Duty.REVIEW.name
                    or session["role"] != Duty.REVIEW.role or session["effort"] != Duty.REVIEW.effort
                    or answer != semantic or request.get("compiled") != target or request.get("proof") != proof
                    or digest(request.get("full_written_argument_to_review")) != report_hash):
                raise ValueError("独立语义审查与回执不符。")
            reviewer = session
            continue
        authors.append(session)
        if path == writer_path and record.get("activity") in (Duty.REPORT.name, Duty.COMPLEX_REPORT.name):
            if record["role"] == "Pilot" and digest(answer) == report_hash and task_input(path).get("target")==target:
                writer = session["receipt"]
        if (record["role"] == "Sailor" and "argument" in answer and (proof_path is None or path==proof_path)
                and answer.get("proof","").strip()==proof.strip() and task_input(path).get("fixed_proposition")==target):
            proof_sources.append(session["receipt"])
    if not reviewer or not proof_sources or not writer:
        raise ValueError("审查、最终证明或书面论证缺少相符的会话回执。")
    if any(author["thread"] == reviewer["thread"] for author in authors):
        raise ValueError("审查与研究或写作复用了同一会话。")
    return {"reviewer": reviewer, "authors": authors, "report_receipt": writer, "proof_receipts": proof_sources}
