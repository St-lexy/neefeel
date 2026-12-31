"""
Phase 5: Human-In-The-Loop Confirmation Gate.

Detects financial spend, live deployments, and legal liabilities and locks
the pipeline until the founder explicitly approves. Applied twice:
  1. At decomposition time (LLM tags `requires_human_confirmation`).
  2. At gate time (deterministic keyword scan — can't be skipped by a model
     that forgets to flag something).
"""

from __future__ import annotations

import re
from typing import List

from ..models import Department, StructuredTask, TaskStatus
from ..orchestration.task_graph import TaskGraph

# Two tiers. STRONG terms describe the irreversible act itself and always gate.
# WEAK terms are also ordinary nouns in drafting work ("write the billing
# policy", "design the checkout payment screen"), so they only gate when no
# drafting verb precedes them in the same clause. Legal tasks gate regardless.
STRONG_PHRASES = [
    "ad spend", "advertising budget", "buy ads", "paid campaign",
    "send email to customers", "email the list", "cancel subscription",
    "vendor migration", "migrate vendor", "switch vendor", "switch provider",
    "change provider", "message existing customers",
]
WEAK_PHRASES = [
    "legal contract", "paystack", "gateway integration",
    "term sheet", "contract term", "pilot contract", "pilot agreement",
    "discount structure", "custom discount", "partner commitment",
    "exclusivity clause", "retention email", "win-back campaign",
]
STRONG_WORDS = ["deploy", "publish", "delete", "terminate"]
WEAK_WORDS = ["production", "launch", "billing", "invoice", "charge", "payment", "pay", "spend", "sign"]

_DRAFTING_VERBS = (
    "draft", "write", "prepare", "outline", "design", "plan", "model", "analy[sz]e",
    "propose", "document", "describe", "specify", "sketch", "mock", "wireframe",
    "estimate", "forecast", "research", "evaluate", "compare", "review", "summari[sz]e",
    "create a (?:draft|spec|template|checklist|brief)", "checklist",
)
_DRAFT_RE = re.compile(r"\b(?:" + "|".join(_DRAFTING_VERBS) + r")")
_STRONG_WORD_RE = re.compile(r"\b(" + "|".join(STRONG_WORDS) + r")(?:s|ed|ing|ment)?\b")
_WEAK_WORD_RE = re.compile(r"\b(" + "|".join(WEAK_WORDS) + r")(?:s|ed|ing)?\b")
_CLAUSE_SPLIT = re.compile(r"[.;:\n]|\b(?:then|and then|after that|and)\b|,")


def _clause_before(lowered: str, index: int) -> str:
    head = lowered[:index]
    parts = _CLAUSE_SPLIT.split(head)
    return parts[-1] if parts else head


def keyword_flags_hitl(instruction: str) -> bool:
    """True when the text asks for an irreversible/external action (spend,
    publish, deploy, delete, sign, message real customers)."""
    lowered = instruction.lower()
    if any(p in lowered for p in STRONG_PHRASES) or _STRONG_WORD_RE.search(lowered):
        return True
    weak_hits = [(lowered.find(p), p) for p in WEAK_PHRASES if p in lowered]
    weak_hits += [(m.start(), m.group(0)) for m in _WEAK_WORD_RE.finditer(lowered)]
    for idx, _term in weak_hits:
        if not _DRAFT_RE.search(_clause_before(lowered, idx)):
            return True
    return False


class HITLGate:
    def __init__(self):
        self._approved: set[str] = set()

    def apply(self, graph: TaskGraph) -> None:
        for task in graph.tasks:
            # Unconditional legal gating — every Legal task requires
            # sign-off regardless of wording, independent of the keyword
            # scan below.
            if task.department == Department.LEGAL:
                task.requires_human_confirmation = True
            # Was a narrow inline list of just ("deploy", "billing",
            # "paystack", "spend") — the word-boundary-safe scanner above
            # (with its much broader coverage: ad spend, invoicing,
            # charges, deletion, publishing, contract signing, emailing an
            # existing customer list, etc.) was defined in this same file
            # but never actually called. Wired it in here.
            elif keyword_flags_hitl(f"{task.title} {task.instruction}"):
                task.requires_human_confirmation = True

    def should_gate_now(self, task: StructuredTask) -> bool:
        return task.requires_human_confirmation and task.task_id not in self._approved

    def approve(self, task_id: str) -> None:
        self._approved.add(task_id)

    def is_approved(self, task_id: str) -> bool:
        return task_id in self._approved

    def pending_confirmations(self, graph: TaskGraph) -> List[str]:
        """Was missing entirely — cofounder.synthesize() and main.py both
        call this on every normal run, so its absence meant the pipeline
        raised AttributeError on every single successful execution, not
        just on Reject/Modify edge cases."""
        if graph is None:
            return []
        return [t.title for t in graph.pending_hitl()]
