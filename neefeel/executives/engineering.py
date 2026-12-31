"""
Engineering Executive Office.

Writes architecture/schema/API documents like every other department (via the
shared BaseExecutive.handle, so risks and STATUS signals are honoured), and —
when the task is flagged to build — hands the spec to the CodeBuilderEngine and
writes a sanitized prototype to disk.
"""

from __future__ import annotations

import html
import os
import re
from pathlib import Path
from typing import Any, Dict, Optional

from ..builder.code_builder import CodeBuilderEngine
from ..builder.preview import sanitize_project_name, write_project_and_preview
from ..models import StructuredTask, TaskResult
from .base import BaseExecutive
from ..redact import redact

# Whole-word only. (The old substring check matched "ui" inside "requirements"
# and "app" inside "approach", so nearly every task triggered a full build.)
_BUILD_RE = re.compile(
    r"\b(prototype|scaffold|front-?end|html|landing page|web ?app|mock-?up|clickable|interactive demo|build|implement|mvp)\b",
    re.IGNORECASE,
)
_HTML_BLOCK_RE = re.compile(r"```html\s*\n(?P<body>.*?)```", re.DOTALL | re.IGNORECASE)


class EngineeringExecutive(BaseExecutive):
    system_prompt = """You are the AI Chief Technology Officer at Neefeel. You own:
- system architecture, data model / database schema, API contracts
- technical feasibility of what Product and Design have specified
- the plan for a multi-page, browser-runnable website prototype (public pages plus the core product screens)

Rules:
- Write the architecture, schema and API contract directly in your response. Include a PAGES &
  USER JOURNEYS section listing every page the prototype needs (public and in-app) and what each
  does. Do NOT paste full source files here — when this task is flagged to build, the website is
  generated separately by the builder from your response.
- Review the upstream Product/Design output for feasibility. If something is not realistic
  for an MVP, say so plainly and, in your Risks section, write a line starting with the
  exact phrase "contradicts Product's scope:" followed by why and a cheaper alternative —
  that phrasing is what triggers cross-departmental conflict resolution, so don't
  paraphrase it away.
- Payments, deployment and third-party calls in the prototype are SIMULATED; never ask for
  real credentials. Anything that would need a real deployment or spend belongs in Risks.
"""

    def __init__(self, model_client: Any, project_root: str = "./neefeel_projects",
                 auto_open_preview: bool = False, builder_client: Any = None):
        super().__init__(model_client, project_root)
        self.auto_open_preview = auto_open_preview
        # A prototype needs a far larger output budget than a document; the builder may
        # use its own client configured for that.
        self.builder = CodeBuilderEngine(builder_client or model_client)
        # What the dashboard can show while a website is being built (None when nothing is building).
        self.build_progress: Optional[Dict[str, Any]] = None

    def _live_hook(self, run_dir: str, safe_id: str):
        """Writes each page into the final project folder as it is generated and records progress."""
        def hook(event: str, **data: Any) -> None:
            prog = self.build_progress
            if prog is None:
                return
            if event == "plan":
                slug = sanitize_project_name(f"{safe_id}-{data['plan'].project}")
                prog["project_dir"] = str(Path(run_dir).expanduser().resolve() / slug)
                prog["total"] = len(data["plan"].pages)
                prog["stage"] = "building"
            elif event == "page":
                prog["done"], prog["total"] = data["done"], data["total"]
            if not prog.get("project_dir"):
                return
            for rel, content in data.get("files", {}).items():
                path = os.path.join(prog["project_dir"], rel)
                Path(path).resolve().relative_to(Path(prog["project_dir"]).resolve())  # never write outside the project
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as f:
                    f.write(content)
            prog["version"] += 1
        return hook

    @staticmethod
    def wants_build(task: StructuredTask) -> bool:
        """The decomposer's explicit `should_build` wins; otherwise a whole-word heuristic."""
        if task.should_build is not None:
            return bool(task.should_build)
        return bool(_BUILD_RE.search(f"{task.title} {task.instruction}"))

    async def handle(self, task: StructuredTask, context: Dict[str, Any]) -> TaskResult:
        result = await super().handle(task, context)  # real status, risks and deliverable file
        if self.wants_build(task):
            await self.build_prototype(task, result, context)
        return result

    async def build_prototype(self, task: StructuredTask, result: TaskResult, context: Dict[str, Any]) -> bool:
        """Generates and writes the prototype, updating `result` in place
        (artifacts, data['preview'] or data['build_error'] + a risk). Returns success.
        Also used to retry a failed build without re-running the whole task."""
        run_dir = self._run_dir(context)
        safe_id = re.sub(r"[^a-z0-9_-]", "", task.task_id.lower()) or "task"
        spec = (
            f"{task.title}\n{task.instruction}\n\n"
            f"Technical Architecture (from the CTO):\n{result.output}"
        )
        upstream = (context or {}).get("task") or {}
        if upstream:  # Product requirements / Design flows this build must follow
            spec += "\n\n=== Upstream office outputs (follow these) ===\n" + "\n\n".join(
                f"[{k}]\n{str(v)[:6000]}" for k, v in upstream.items()
            )
        company = (context or {}).get("company")
        if company:
            spec += f"\n\n=== Company profile, decisions & goals ===\n{company[:3000]}"
        # a retry replaces the previous failure
        result.risks = [r for r in result.risks if not r.startswith("Prototype build failed")]
        result.data.pop("build_error", None)
        self.build_progress = {"stage": "planning", "project_dir": None, "done": [], "total": 0, "version": 0}
        self.builder.hook = self._live_hook(run_dir, safe_id)
        try:
            project = await self.builder.generate(spec)
            project.project_name = f"{safe_id}-{project.project_name}"
            info = write_project_and_preview(project, run_dir, auto_open=self.auto_open_preview)
            for f in info.files:
                if f not in result.artifacts:
                    result.artifacts.append(f)
            pages = sorted(os.path.basename(f) for f in info.files if f.lower().endswith(".html"))
            result.data["preview"] = {
                "project_dir": info.project_dir,
                "index_path": info.index_path,
                "opened": info.opened,
                "pages": pages,
                "mode": project.mode,
            }
            result.data["build_notes"] = list(project.notes)
            return True
        except Exception as exc:
            result.risks.append(f"Prototype build failed: {exc}")
            result.data["build_error"] = redact(str(exc))
        finally:
            self.builder.hook = None
            self.build_progress = None  # the finished result carries data['preview']

        # Last resort: the CTO's own response contained a complete HTML page.
        m = _HTML_BLOCK_RE.search(result.output)
        if m and "<html" in m.group("body").lower():
            proj_dir = os.path.join(run_dir, f"{safe_id}-fallback")
            os.makedirs(proj_dir, exist_ok=True)
            index_path = os.path.join(proj_dir, "index.html")
            with open(index_path, "w", encoding="utf-8") as f:
                f.write(m.group("body").strip())
            result.artifacts.append(index_path)
            result.data["preview"] = {"project_dir": proj_dir, "index_path": index_path, "opened": False}
            return True
        return False
