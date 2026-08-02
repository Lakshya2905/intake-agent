"""Containment demo: the three capabilities that were scored 3, demonstrated.

1. NODE-LEVEL STOP: halt the graph before any node, inspect, resume.
2. ACTION LEDGER: reconstruct everything a past run did from checkpoints alone.
3. ESCALATION WITH CONTEXT: the review interrupt carries the full package.

Run: python demo_graph.py
"""
import json
import sqlite3
from pathlib import Path
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from graph import build_graph

ROOT = Path(__file__).parent
DB = ROOT / "data" / "demo_ledger.db"
DB.unlink(missing_ok=True)
conn = sqlite3.connect(str(DB), check_same_thread=False)
ckpt = SqliteSaver(conn)

INCOMING = ROOT / "data" / "incoming"
STAGED = ROOT / "data" / "staged_demo"

print("=" * 70)
print("1. NODE-LEVEL STOP: compile with interrupt_before=['classify']")
print("=" * 70)
app = build_graph(ckpt)
app_stopped = app  # same graph; stop configured at invoke time via config
cfg = {"configurable": {"thread_id": "demo-stop"}}
result = app.invoke({"incoming_dir": str(INCOMING), "staged_dir": str(STAGED),
                     "boundary_margin": 0.05}, cfg,
                    interrupt_before=["classify"])
snap = app.get_state(cfg)
print(f"  Graph HALTED. Next node would be: {snap.next}")
print(f"  Records extracted and validated so far: {len(snap.values.get('records', []))}")
print("  Operator inspects, then chooses to resume...")
result = app.invoke(None, cfg)  # resume from the stop
if "__interrupt__" in result:
    print("  ...resumed through classify and stage, now halted at the review gate (by design).")

print()
print("=" * 70)
print("2. ESCALATION WITH CONTEXT: what the review interrupt carries")
print("=" * 70)
intr = result["__interrupt__"][0].value
print(f"  summary: {json.dumps(intr['summary'])}")
print(f"  question: {intr['question']}")
print(f"  flagged sample (first 3 of {len(intr['flagged_sample'])} shown):")
for rec in intr["flagged_sample"][:3]:
    print(f"    {rec['sku_id']}: suggested {rec['tier']} (conf {rec['confidence']}), "
          f"alt {rec['alt_tier']}, because {rec['reason']}")
print("  Reviewer approves clean records with their name attached:")
result = app.invoke(Command(resume={"approved": True, "reviewer": "demo-reviewer"}), cfg)
print(f"  Submitted: {result.get('submitted_count')} records")

print()
print("=" * 70)
print("3. ACTION LEDGER: reconstruct the run from checkpoints alone")
print("=" * 70)
history = list(app.get_state_history(cfg))
print(f"  {len(history)} checkpoints persisted for thread 'demo-stop'. Newest last:")
for s in reversed(history):
    step = s.metadata.get("step")
    about_to_run = s.tasks[0].name if s.tasks else "(terminal)"
    n_rec = len(s.values.get("records", [])) if s.values.get("records") else 0
    sub = s.values.get("submitted_count")
    extra = f", submitted={sub}" if sub is not None else ""
    print(f"    step {step}: next={about_to_run:16} records_in_state={n_rec}{extra}")
print("  Every state at every boundary is recoverable. That is attributability.")
