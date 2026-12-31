"""
Neefeel Core Domain Models & Schemas.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field, field_validator


class Department(str, Enum):
    CEO = "ceo"
    PRODUCT = "product"
    DESIGN = "design"
    ENGINEERING = "engineering"
    GROWTH = "growth"
    SALES = "sales"
    FINANCE = "finance"
    OPERATIONS = "operations"
    CUSTOMER_SUCCESS = "customer_success"
    LEGAL = "legal"
    PEOPLE = "people"

    # Charter-naming aliases: the charter document calls these offices
    # "Marketing" and "HR". Rather than rename the underlying values (which
    # would silently rename every existing Pinecone/in-memory namespace,
    # dashboard tab, and hard-coded Department.GROWTH/Department.PEOPLE
    # reference across the codebase), these are declared as true Python enum
    # aliases: Department.MARKETING IS Department.GROWTH (same member,
    # same "growth" value), Department.HR IS Department.PEOPLE. Existing
    # code keeps working unmodified; new code can use either name.
    # Note: because these share a value, `Department("marketing")` /
    # `Department("hr")` do NOT resolve on their own — any place parsing a
    # raw department string from the LLM (StructuredTask below) normalizes
    # those spellings first via `_normalize_department_alias`.
    MARKETING = "growth"
    HR = "people"


class TaskStatus(str, Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    BLOCKED_ON_HITL = "blocked_on_hitl"
    BLOCKED_ON_DEPENDENCY = "blocked_on_dependency"


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class TaskResult(BaseModel):
    task_id: str
    department: Department
    status: str
    output: str
    artifacts: List[str] = Field(default_factory=list)
    risks: List[str] = Field(default_factory=list)
    data: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("artifacts", "risks", mode="before")
    @classmethod
    def coerce_none_to_list(cls, value: Any) -> List[str]:
        if value is None:
            return []
        if isinstance(value, list):
            return [str(v) for v in value if v is not None]
        return [str(value)]

    @field_validator("data", mode="before")
    @classmethod
    def coerce_none_to_dict(cls, value: Any) -> Dict[str, Any]:
        if value is None or not isinstance(value, dict):
            return {}
        return value


_DEPARTMENT_ALIASES = {
    "marketing": "growth",
    "hr": "people",
    "human resources": "people",
    "human_resources": "people",
    "customer success": "customer_success",
    "customer-success": "customer_success",
    "customersuccess": "customer_success",
    "cs": "customer_success",
    "support": "customer_success",
    "chief of staff": "ceo",
    "strategy": "ceo",
    "executive": "ceo",
    "design/ux": "design",
    "ux": "design",
}


def _normalize_department_alias(value: Any) -> Any:
    """Maps charter-spelling synonyms ("marketing", "hr") onto their
    canonical enum values ("growth", "people") before Department coercion,
    so a decomposition LLM using either spelling always parses cleanly."""
    if isinstance(value, str):
        lowered = value.strip().lower().replace(" office", "")
        return _DEPARTMENT_ALIASES.get(lowered, lowered)
    return value


class StructuredTask(BaseModel):
    task_id: str
    department: Department
    title: str
    instruction: str
    depends_on: List[str] = Field(default_factory=list)
    requires_human_confirmation: bool = False
    risk_level: RiskLevel = RiskLevel.LOW
    # Engineering only: True -> run the code builder, False -> documents only,
    # None -> fall back to a whole-word heuristic on title/instruction.
    should_build: Optional[bool] = None
    status: TaskStatus = TaskStatus.PENDING

    @field_validator("department", mode="before")
    @classmethod
    def _coerce_department_alias(cls, value: Any) -> Any:
        return _normalize_department_alias(value)


class DecompositionPlan(BaseModel):
    founder_prompt: str
    summary: str
    tasks: List[StructuredTask] = Field(min_length=1)


class ConflictReport(BaseModel):
    task_ids: List[str] = Field(default_factory=list)
    departments: List[Department] = Field(default_factory=list)
    summary: str = Field(default="")
    resolution_proposal: str = Field(default="")


class ExecutiveBriefing(BaseModel):
    strategy_summary: str
    deliverables: List[str] = Field(default_factory=list)
    risks: List[str] = Field(default_factory=list)
    conflicts: List[str] = Field(default_factory=list)
    next_actions: List[str] = Field(default_factory=list)
    pending_confirmations: List[str] = Field(default_factory=list)
    goals: List[str] = Field(default_factory=list)
    preview_url: Optional[str] = None


class CofounderDialogueResponse(BaseModel):
    intent: Literal["conversational_inquiry", "ready_for_execution", "edit_website", "resume_work", "restart_session"] = Field(
        description="Select 'conversational_inquiry' when brainstorming. Select 'ready_for_execution' when prompt is specific enough to build a task DAG. "
                    "'resume_work' continues unfinished/failed tasks; 'restart_session' starts a fresh session."
    )
    work_relation: Literal["continues", "new", "none"] = Field(
        default="none",
        description="For 'ready_for_execution': 'continues' when the request builds on the current work, 'new' when it is entirely unrelated.",
    )
    status_line: str = Field(
        default="",
        description="One line the system adds under the reply saying whether work continues, is new, resumes, or restarts.",
    )
    reply: str = Field(
        description="Sharp, candid co-founder response."
    )
    missing_information: List[str] = Field(
        default_factory=list,
        description="Key unknowns."
    )
    recalled_facts: List[str] = Field(
        default_factory=list,
        description="Contextual facts or decisions recalled from previous conversation turns."
    )
    edit_request: str = Field(
        default="",
        description="When intent is 'edit_website': the exact change the founder wants to the existing website.",
    )
    execution_brief: str = Field(
        default="",
        description="Self-contained directive for the planning engine. Required when intent is 'ready_for_execution'.",
    )
    decisions: List[str] = Field(
        default_factory=list,
        description="Decisions the founder made in THIS message, to be remembered permanently.",
    )
    profile_updates: Dict[str, str] = Field(
        default_factory=dict,
        description="Company facts stated in THIS message, e.g. company_name, market, stage, stack.",
    )

    @field_validator("missing_information", "recalled_facts", "decisions", mode="before")
    @classmethod
    def _list_or_empty(cls, v: Any) -> Any:
        if v is None:
            return []
        return [v] if isinstance(v, str) else v

    @field_validator("profile_updates", mode="before")
    @classmethod
    def _dict_or_empty(cls, v: Any) -> Any:
        if not isinstance(v, dict):
            return {}
        return {str(k): str(val) for k, val in v.items() if val not in (None, "")}


class GeneratedFile(BaseModel):
    path: str = Field(description="Relative path of the file, e.g. 'index.html'.")
    content: str = Field(description="Source content for this file.")


class GeneratedProject(BaseModel):
    project_name: str = Field(description="Identifier or slug of the project directory.")
    summary: str = Field(default="Generated project prototype", description="Brief summary of what was generated.")
    files: List[GeneratedFile] = Field(default_factory=list, description="All files composing this generated project.")
    mode: str = Field(default="site", description="'site' (multi-page) or 'single_page' (fallback).")
    notes: List[str] = Field(default_factory=list, description="Build notes: pages that failed, links repaired, fallbacks used.")
