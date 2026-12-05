from enum import Enum
import re

from .common import MODEL


class Duty(Enum):
    """A task selects an existing model role and its reasoning effort."""

    SCOPE = ("Pilot", "max", "界定原题")
    PLAN = ("Pilot", "max", "统筹研究路线")
    RESEARCH = ("Pilot", "max", "数学攻坚")
    COUNTEREXAMPLE = ("Pilot", "max", "反例搜索")
    READING = ("Pilot", "xhigh", "文献研究")
    EXPERIMENT = ("Pilot", "xhigh", "设计精确实验")
    REPORT = ("Pilot", "xhigh", "整理论证")
    COMPLEX_REPORT = ("Pilot", "max", "整理复杂论证")
    REVIEW = ("Pilot", "max", "独立语义审查")
    FORMALIZE = ("Sailor", "max", "形式化目标")
    KEY_PROOF = ("Sailor", "max", "关键证明")
    PROOF = ("Sailor", "xhigh", "常规引理")
    REPAIR = ("Sailor", "max", "数学证明修复")
    SYNTAX = ("Sailor", "high", "纯语法修复")

    def __init__(self, role, effort, label):
        self.role = role
        self.effort = effort
        self.label = label
        self.model = MODEL

    def describe(self):
        return {"role": self.role, "model": self.model, "effort": self.effort,
                "activity": self.name, "task": self.label}


def repair_duty(log):
    diagnostics = re.findall(r"\berror:\s*([^\n]*)", log, re.I)
    if not diagnostics:
        diagnostics = [log.strip().split("\n", 1)[0]]
    parser_error = r"(?:unexpected (?:token|identifier|end of input|command)|expected (?:token|identifier|command|term|tactic)\b)"
    if all(re.match(parser_error, line, re.I) for line in diagnostics):
        return Duty.SYNTAX
    return Duty.REPAIR
