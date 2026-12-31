"""
Command-line entry point.

    export NEEFEEL_API_KEY=...              # gateway key (FIREWORKS_API_KEY also accepted)
    export NEEFEEL_FOUNDER_ID=ada           # optional; each ID has its own saved memory
    python -m neefeel.main "Build a client portal for African design agencies"

Re-running with the same founder ID remembers the profile, decisions, goals and any
approvals still pending from the last run.
"""

import asyncio
import os
import sys
import warnings

from dotenv import load_dotenv

load_dotenv()
warnings.filterwarnings("ignore", category=UserWarning, module="pydantic")

from .cofounder import AICofounder

DEFAULT_PROMPT = "Build a client portal for African design agencies with recurring Paystack retainers."


async def main(prompt: str) -> None:
    cofounder = AICofounder(
        founder_id=os.environ.get("NEEFEEL_FOUNDER_ID", "default"),
        data_dir=os.environ.get("NEEFEEL_DATA_DIR", "./neefeel_data"),
    )
    try:
        print(f"Founder: {cofounder.founder_id}")
        if cofounder.profile() or cofounder.decisions() or cofounder.goals():
            print("Remembered:", cofounder.profile(), [d["text"] for d in cofounder.decisions()],
                  [g["title"] for g in cofounder.goals()])

        brief = await cofounder.morning_brief(cofounder.mark_seen())
        if not brief.empty:
            print(f"\nToday: {brief.headline}")
            for title, rows in (("Needs you", [i.text for i in brief.items]),
                                ("Done since you were last here", [i.text for i in brief.completed]),
                                ("Risks", brief.risks), ("Opportunities", brief.opportunities),
                                ("Recommended next moves", brief.suggestions), ("Office updates", brief.departments)):
                if rows:
                    print(f"  {title}:")
                    for r in rows:
                        print(f"    - {r}")

        plan = cofounder.load_run()
        if plan is not None and cofounder.open_work():
            print("\nResuming the previous run; open work:", cofounder.open_work())
            await cofounder.resume()
        else:
            print(f"\nFounder prompt: {prompt}\nDecomposing...")
            plan = await cofounder.decompose(prompt)
            print(plan.model_dump_json(indent=2))
            await cofounder.execute(plan)

        pending = cofounder._active_graph.pending_hitl()
        if pending:
            print("\nAwaiting your approval:")
            for t in pending:
                print(f"  {t.task_id} [{t.department.value}] {t.title}")
            if input("Approve all? (y/n): ").strip().lower() == "y":
                await cofounder.approve_all([t.task_id for t in pending])
            else:
                print("Left pending; run again to resume.")

        briefing = await cofounder.synthesize(plan.founder_prompt, plan)
        print("\n" + "=" * 70 + "\nEXECUTIVE BRIEFING\n" + "=" * 70)
        print(briefing.model_dump_json(indent=2))
    finally:
        await cofounder.close()


if __name__ == "__main__":
    asyncio.run(main(" ".join(sys.argv[1:]) or DEFAULT_PROMPT))
